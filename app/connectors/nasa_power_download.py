"""Consulta pequena direto na API diária por ponto da NASA POWER.

Baixa só T2M e PRECTOTCORR em UTC, com tempo limite e poucas tentativas.
O arquivo é validado pelo mesmo leitor da ETL-M2 antes de ser publicado em
disco; uma falha nunca deixa arquivo parcial nem altera os já salvos.
"""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from app.connectors.contracts import ContractError
from app.connectors.nasa_power import MAX_FILE, PARAMETERS, read_response

HOST = "power.larc.nasa.gov"
API = f"https://{HOST}/api/temporal/daily/point"
USER_AGENT = "MoRHInGA-ETL/1.0 (research)"
MAX_FETCH_DAYS = 31
TEMPORARY_HTTP = (429, 500, 502, 503, 504)


class NasaPowerUnavailable(ConnectionError):
    """A NASA POWER não respondeu com dados utilizáveis agora; tentar depois."""


class NasaPowerRequestRefused(ValueError):
    """A NASA POWER recusou a consulta (erro definitivo, não adianta repetir)."""


def _day(text, name):
    try:
        if len(text) != 8 or not text.isdigit():
            raise ValueError
        return datetime.strptime(text, "%Y%m%d").date()
    except (TypeError, ValueError):
        raise ValueError(f"{name} deve ser uma data AAAAMMDD válida.") from None


def query_url(latitude, longitude, start, end, *, today=None):
    """Monta a URL oficial; recusa ponto, período ou datas fora dos limites."""
    for value, bound, name in ((latitude, 90, "latitude"), (longitude, 180, "longitude")):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not -bound <= value <= bound:
            raise ValueError(f"{name} deve estar entre -{bound} e {bound}.")
    first, last = _day(start, "start"), _day(end, "end")
    today = today or datetime.now(timezone.utc).date()
    if last < first:
        raise ValueError("end deve ser igual ou posterior a start.")
    if (last - first).days + 1 > MAX_FETCH_DAYS:
        raise ValueError(f"Consulta direta limitada a {MAX_FETCH_DAYS} dias.")
    if last > today:
        raise ValueError("end não pode estar no futuro.")
    query = urllib.parse.urlencode({
        "parameters": ",".join(sorted(PARAMETERS)), "community": "AG",
        "latitude": f"{latitude:.4f}", "longitude": f"{longitude:.4f}",
        "start": start, "end": end, "format": "JSON", "time-standard": "UTC",
    })
    return f"{API}?{query}"


class OfficialRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, newurl):
        parsed = urllib.parse.urlparse(newurl)
        if parsed.scheme != "https" or parsed.hostname != HOST or parsed.port not in (None, 443):
            raise NasaPowerUnavailable("Redirecionamento para fora da NASA POWER recusado.")
        return super().redirect_request(request, fp, code, message, headers, newurl)


def _nasa_messages(error):
    """Mensagens que a própria NASA devolve no corpo do erro (ex.: HTTP 422)."""
    try:
        body = json.loads(error.read(64 * 1024).decode("utf-8"))
    except Exception:
        return ""
    messages = body.get("messages") or body.get("errors") or body.get("detail") or []
    if isinstance(messages, str):
        messages = [messages]
    return "; ".join(str(item) for item in messages if item)[:300] if isinstance(messages, list) else ""


class NasaPowerDownloader:
    def __init__(self, directory="data-private/nasa_power", *, timeout=30, deadline=120,
                 attempts=3, opener=None, sleep=time.sleep):
        if timeout <= 0 or deadline <= 0 or not 1 <= attempts <= 5:
            raise ValueError("Limites de consulta inválidos.")
        self.directory = Path(directory)
        self.timeout, self.deadline, self.attempts = timeout, deadline, attempts
        self.opener = opener or urllib.request.build_opener(OfficialRedirect())
        self.sleep = sleep

    def _download(self, url, expires):
        request = urllib.request.Request(
            url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        timeout = min(self.timeout, max(.1, expires - time.monotonic()))
        with self.opener.open(request, timeout=timeout) as response:
            if response.status != 200:
                raise NasaPowerUnavailable(f"HTTP {response.status} em vez de 200")
            parsed = urllib.parse.urlparse(response.geturl())
            if parsed.scheme != "https" or parsed.hostname != HOST:
                raise NasaPowerUnavailable("Resposta não veio da NASA POWER oficial.")
            content = response.read(MAX_FILE + 1)
        if len(content) > MAX_FILE:
            raise NasaPowerUnavailable("Resposta acima do limite de tamanho.")
        return content

    def _publish(self, content, latitude, longitude, start, end):
        """Valida num arquivo temporário e só então publica com nome definitivo."""
        self.directory.mkdir(parents=True, exist_ok=True)
        temporary = self.directory / ("." + uuid.uuid4().hex + ".part")
        try:
            with temporary.open("xb") as output:
                output.write(content)
                output.flush()
                os.fsync(output.fileno())
            try:
                response, _ = read_response(temporary)
            except ContractError as error:
                raise NasaPowerUnavailable(
                    f"a NASA respondeu, mas sem os dados esperados ({error})") from None
            header = response["header"]
            if (header["start"], header["end"]) != (start, end):
                raise NasaPowerUnavailable(
                    "a NASA respondeu com um período diferente do pedido")
            sha = hashlib.sha256(content).hexdigest()
            path = self.directory / (
                f"nasa_power_{latitude:.3f}_{longitude:.3f}_{start}_{end}_utc_{sha[:12]}.json")
            os.replace(temporary, path)
            return path
        finally:
            temporary.unlink(missing_ok=True)

    def fetch(self, latitude, longitude, start, end):
        """Baixa e salva a resposta; devolve o caminho do arquivo publicado."""
        url = query_url(latitude, longitude, start, end)
        expires = time.monotonic() + self.deadline
        reason = "sem resposta"
        for attempt in range(1, self.attempts + 1):
            try:
                content = self._download(url, expires)
                return self._publish(content, latitude, longitude, start, end)
            except urllib.error.HTTPError as error:
                if error.code not in TEMPORARY_HTTP:
                    detail = _nasa_messages(error)
                    error.close()
                    raise NasaPowerRequestRefused(
                        f"A NASA POWER recusou a consulta (HTTP {error.code})"
                        + (f": {detail}" if detail else ".")) from None
                error.close()
                reason = f"HTTP {error.code}"
            except NasaPowerUnavailable as error:
                # Conteúdo inesperado não melhora repetindo.
                raise NasaPowerUnavailable(
                    f"NASA POWER indisponível agora: {error}.") from None
            except (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionError) as error:
                reason = ("tempo esgotado" if isinstance(error, (TimeoutError, socket.timeout))
                          or isinstance(getattr(error, "reason", None), (TimeoutError, socket.timeout))
                          else "sem conexão com o servidor")
            if attempt == self.attempts or time.monotonic() >= expires:
                break
            self.sleep(min(2 ** (attempt - 1), max(0, expires - time.monotonic())))
        raise NasaPowerUnavailable(
            f"NASA POWER indisponível agora ({reason}, {attempt} tentativa(s)).")
