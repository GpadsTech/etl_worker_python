"""Cache controlado dos ZIPs anuais oficiais: HTTPS, limites e objetos por hash."""

from contextlib import contextmanager
from dataclasses import dataclass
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
import zipfile

if os.name == "nt":
    import msvcrt
else:
    import fcntl


class LockBusyError(RuntimeError):
    """Outro processo já possui a trava do arquivo."""


@contextmanager
def exclusive_file_lock(path):
    """Trava exclusiva e não bloqueante, liberada ao sair (POSIX e Windows)."""
    with Path(path).open("a") as lock:
        os.chmod(lock.name, 0o600)
        try:
            if os.name == "nt":
                # Trava o primeiro byte; o Windows permite travar além do fim.
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError):
            # flock ocupado: BlockingIOError; msvcrt ocupado: PermissionError (EACCES).
            raise LockBusyError(path) from None
        try:
            yield lock
        finally:
            if os.name == "nt":
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock, fcntl.LOCK_UN)


OFFICIAL_LISTING = "https://portal.inmet.gov.br/dadoshistoricos"
HOST = "portal.inmet.gov.br"
USER_AGENT = "MoRHInGA-ETL/1.0 (historical research)"


def now_text():
    return datetime.now(timezone.utc).isoformat()


def file_hash(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def private_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name("." + path.name + "." + uuid.uuid4().hex + ".part")
    try:
        with temporary.open("x", encoding="utf-8") as output:
            temporary.chmod(0o600)
            json.dump(value, output, ensure_ascii=False, indent=2, allow_nan=False)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def official_url(year):
    if isinstance(year, bool) or not isinstance(year, int) or not 2000 <= year <= datetime.now(timezone.utc).year:
        raise ValueError("Ano deve estar entre 2000 e o ano atual.")
    return f"https://{HOST}/uploads/dadoshistoricos/{year}.zip"


class OfficialRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, newurl):
        parsed = urllib.parse.urlparse(newurl)
        if parsed.scheme != "https" or parsed.hostname != HOST or parsed.port not in (None, 443):
            raise ValueError("Redirecionamento fora da origem oficial recusado.")
        return super().redirect_request(request, fp, code, message, headers, newurl)


@dataclass(frozen=True, slots=True)
class InmetArtifact:
    path: Path
    manifest: dict
    cache_status: str

    @property
    def sha256(self):
        return self.manifest["sha256"]

    def provenance(self):
        return {
            "provider": "INMET", "url": self.manifest["url"],
            "official_listing": OFFICIAL_LISTING, "year": self.manifest["year"],
            "archive_sha256": self.sha256, "downloaded_at": self.manifest["downloaded_at"],
            "archive_bytes": self.manifest["bytes"],
        }


class InmetDownloadCache:
    def __init__(self, directory, *, max_bytes=256 * 1024 * 1024,
                 timeout=30, deadline=300, attempts=3, opener=None):
        if max_bytes < 1 or timeout <= 0 or deadline <= 0 or not 1 <= attempts <= 5:
            raise ValueError("Limites de download inválidos.")
        self.directory = Path(directory)
        self.max_bytes, self.timeout, self.deadline, self.attempts = max_bytes, timeout, deadline, attempts
        self.opener = opener or urllib.request.build_opener(OfficialRedirect())

    def _current(self, folder, year, url):
        pointer = folder / "manifest.json"
        if not pointer.exists():
            return None
        manifest = json.loads(pointer.read_text(encoding="utf-8"))
        sha = manifest.get("sha256", "")
        if (len(sha) != 64 or any(char not in "0123456789abcdef" for char in sha)
                or manifest.get("url") != url or manifest.get("year") != year):
            raise ValueError("Manifesto local incompatível; não usar cache sem procedência.")
        path = folder / (sha + ".zip")
        if (not path.is_file() or path.is_symlink() or path.stat().st_size > self.max_bytes
                or path.stat().st_size != manifest.get("bytes") or file_hash(path) != sha):
            raise ValueError("Cache alterado/incompleto; preservar para inspeção.")
        if not zipfile.is_zipfile(path):
            raise ValueError("Cache não contém ZIP válido.")
        return InmetArtifact(path, manifest, "cache_hit_unchecked")

    def _fetch(self, folder, year, url, current, expires):
        headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity"}
        if current:
            if current.manifest.get("etag"):
                headers["If-None-Match"] = current.manifest["etag"]
            if current.manifest.get("last_modified"):
                headers["If-Modified-Since"] = current.manifest["last_modified"]
        request = urllib.request.Request(url, headers=headers)
        temporary = folder / ("." + uuid.uuid4().hex + ".download.part")
        try:
            try:
                response = self.opener.open(request, timeout=min(self.timeout, max(.1, expires - time.monotonic())))
            except urllib.error.HTTPError as error:
                if error.code != 304 or current is None:
                    raise
                error.close()
                response = None
            if response is None:
                manifest = dict(current.manifest, last_checked_at=now_text())
                private_json(folder / "manifest.json", manifest)
                return InmetArtifact(current.path, manifest, "not_modified")
            with response:
                if response.status != 200:
                    raise ValueError("Esperada resposta completa HTTP 200.")
                parsed = urllib.parse.urlparse(response.geturl())
                if parsed.scheme != "https" or parsed.hostname != HOST:
                    raise ValueError("Resposta não pertence ao INMET oficial.")
                length = response.headers.get("Content-Length")
                expected = int(length) if length is not None else None
                if expected is not None and (expected < 0 or expected > self.max_bytes):
                    raise ValueError("Pacote ultrapassa o limite de tamanho.")
                count, digest = 0, hashlib.sha256()
                with temporary.open("xb") as output:
                    temporary.chmod(0o600)
                    while True:
                        if time.monotonic() > expires:
                            raise TimeoutError("Prazo total de download excedido.")
                        chunk = response.read(64 * 1024)
                        if not chunk:
                            break
                        count += len(chunk)
                        if count > self.max_bytes:
                            raise ValueError("Pacote ultrapassa o limite de tamanho.")
                        digest.update(chunk)
                        output.write(chunk)
                    output.flush()
                    os.fsync(output.fileno())
                if expected is not None and count != expected:
                    raise ValueError("Transferência incompleta; não publicar cache.")
                if not zipfile.is_zipfile(temporary):
                    raise ValueError("A origem não entregou um ZIP válido.")
                sha = digest.hexdigest()
                manifest = {
                    "year": year, "url": url, "official_listing": OFFICIAL_LISTING,
                    "sha256": sha, "bytes": count, "downloaded_at": now_text(),
                    "last_checked_at": now_text(),
                    "etag": response.headers.get("ETag"),
                    "last_modified": response.headers.get("Last-Modified"),
                }
            if current and sha == current.sha256:
                manifest["downloaded_at"] = current.manifest["downloaded_at"]
                status = "downloaded_same"
            else:
                status = "downloaded_new"
            path = folder / (sha + ".zip")
            if path.exists():
                if file_hash(path) != sha:
                    raise ValueError("Objeto por hash já existe com conteúdo divergente.")
            else:
                os.replace(temporary, path)
            object_manifest = folder / (sha + ".json")
            if not object_manifest.exists():
                private_json(object_manifest, manifest)
            private_json(folder / "manifest.json", manifest)
            return InmetArtifact(path, manifest, status)
        finally:
            temporary.unlink(missing_ok=True)

    def obtain(self, year, *, refresh=False):
        official_url(year)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            with exclusive_file_lock(self.directory / f".{year}.lock"):
                return self._obtain_locked(year, refresh=refresh)
        except LockBusyError:
            raise RuntimeError("Outro download já usa este ano no cache; tentar depois.") from None

    def _obtain_locked(self, year, *, refresh=False):
        url = official_url(year)
        folder = self.directory / str(year)
        if folder.is_symlink():
            raise ValueError("Diretório de cache não pode ser link simbólico.")
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        folder.chmod(0o700)
        current = self._current(folder, year, url)
        if current and not refresh:
            return current
        expires = time.monotonic() + self.deadline
        for attempt in range(self.attempts):
            try:
                return self._fetch(folder, year, url, current, expires)
            except urllib.error.HTTPError as error:
                if error.code not in (429, 500, 502, 503, 504):
                    raise
            except (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionError):
                pass
            if attempt + 1 == self.attempts or time.monotonic() >= expires:
                break
            time.sleep(min(2 ** attempt, max(0, expires - time.monotonic())))
        raise ConnectionError("Download oficial falhou após tentativas limitadas; cache anterior preservado.")
