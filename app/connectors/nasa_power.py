"""Leitura do JSON diário por ponto da NASA POWER já salvo em disco (ETL-M2).

Não consulta a API: lê a resposta guardada na ETL-M1 e entrega um registro
bruto por dia e por variável. Formato desconhecido interrompe, como no INMET.
"""

from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import re

from app.connectors.contracts import ContractError, RawPage, RawRecord, SourceMetadata, page_limit


SOURCE_KEY = "gov.nasa.power.daily"
VERSION = "nasa-power-daily-file-v1"
MAX_FILE = 2 * 1024 * 1024
MAX_DAYS = 366

# Parâmetro da API -> (variável do projeto, unidade declarada pela API).
# A unidade precisa coincidir; outra unidade exige revisão explícita.
PARAMETERS = {
    "T2M": ("air_temperature_2m_daily_mean", "C"),
    "PRECTOTCORR": ("precipitation_corrected", "mm/day"),
}


def _number(value):
    return (not isinstance(value, bool) and isinstance(value, (int, float))
            and math.isfinite(value))


def _day(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{8}", value):
        raise ContractError("Data NASA POWER deve usar AAAAMMDD.")
    try:
        return datetime.strptime(value, "%Y%m%d").date()
    except ValueError:
        raise ContractError("Data NASA POWER inexistente.") from None


def _refuse_constant(name):
    raise ContractError(f"JSON com constante não numérica: {name}.")


def read_response(path):
    """Valida a estrutura comprovada na ETL-M1 e devolve (resposta, sha256)."""
    path = Path(path)
    with path.open("rb") as source:
        content = source.read(MAX_FILE + 1)
    if len(content) > MAX_FILE:
        raise ContractError("Arquivo NASA POWER acima do limite.")
    try:
        response = json.loads(content.decode("utf-8"), parse_constant=_refuse_constant)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ContractError("Arquivo NASA POWER não é JSON UTF-8 válido.") from None
    if not isinstance(response, dict) or response.get("type") != "Feature":
        raise ContractError("Resposta NASA POWER deve ser um GeoJSON Feature.")

    geometry = response.get("geometry")
    if not isinstance(geometry, dict):
        raise ContractError("Ponto NASA POWER ausente.")
    coordinates = geometry.get("coordinates")
    # Ordem GeoJSON: [longitude, latitude, altitude].
    if (geometry.get("type") != "Point" or not isinstance(coordinates, list)
            or len(coordinates) not in (2, 3) or not all(_number(c) for c in coordinates)
            or not -180 <= coordinates[0] <= 180 or not -90 <= coordinates[1] <= 90):
        raise ContractError("Ponto NASA POWER inválido.")

    header = response.get("header")
    if not isinstance(header, dict):
        raise ContractError("Cabeçalho NASA POWER ausente.")
    # O dia precisa começar à 00:00 UTC; LST (hora solar local) não é aceito.
    if header.get("time_standard") != "UTC":
        raise ContractError("Resposta deve usar time-standard=UTC.")
    if not _number(header.get("fill_value")):
        raise ContractError("fill_value ausente: não há como reconhecer valor faltante.")
    first, last = _day(header.get("start")), _day(header.get("end"))
    if last < first or (last - first).days + 1 > MAX_DAYS:
        raise ContractError("Período NASA POWER inválido.")
    if not isinstance(response.get("messages"), list):
        raise ContractError("Campo messages ausente.")

    declared = response.get("parameters")
    values = (response.get("properties") or {}).get("parameter")
    if not isinstance(declared, dict) or not isinstance(values, dict) or not values:
        raise ContractError("Parâmetros NASA POWER ausentes.")
    if set(declared) != set(values):
        raise ContractError("Parâmetros declarados e valores não coincidem.")
    expected_days = {(first.toordinal() + offset) for offset in range((last - first).days + 1)}
    for name, series in values.items():
        if name not in PARAMETERS:
            raise ContractError("Parâmetro NASA POWER desconhecido; exige revisão.")
        if not isinstance(declared[name], dict) or declared[name].get("units") != PARAMETERS[name][1]:
            raise ContractError("Unidade NASA POWER desconhecida; exige revisão.")
        if not isinstance(series, dict) or {_day(day).toordinal() for day in series} != expected_days:
            raise ContractError("Série NASA POWER sem exatamente um valor por dia do período.")
    return response, hashlib.sha256(content).hexdigest()


class NasaPowerFileConnector:
    """Um registro bruto por (dia, parâmetro), em ordem de data e parâmetro."""

    def __init__(self, path):
        self.path = Path(path)
        self.response, self.sha256 = read_response(self.path)
        longitude, latitude = self.response["geometry"]["coordinates"][:2]
        self.latitude, self.longitude = latitude, longitude
        header = self.response["header"]
        scope = {
            "latitude": latitude, "longitude": longitude,
            "parameters": sorted(self.response["properties"]["parameter"]),
            "start": header["start"], "end": header["end"], "time_standard": "UTC",
        }
        self.metadata = SourceMetadata(
            SOURCE_KEY, "NASA POWER — dados diários por ponto", VERSION,
            f"point:{latitude:.3f},{longitude:.3f}", details=scope,
        )

    def records(self):
        header = self.response["header"]
        coordinates = self.response["geometry"]["coordinates"]
        provenance = {
            "file_name": self.path.name, "file_sha256": self.sha256,
            "api": header.get("api"), "title": header.get("title"),
            "sources": header.get("sources"), "time_standard": header["time_standard"],
            "start": header["start"], "end": header["end"],
            "messages": self.response["messages"],
        }
        point = {
            "latitude": self.latitude, "longitude": self.longitude,
            "elevation_m": coordinates[2] if len(coordinates) == 3 else None,
        }
        values = self.response["properties"]["parameter"]
        rows = []
        for day in sorted({day for series in values.values() for day in series}):
            for name in sorted(values):
                payload = {
                    "parameter": name, "date": day, "value": values[name][day],
                    "fill_value": header["fill_value"],
                    "units": self.response["parameters"][name]["units"],
                    "longname": self.response["parameters"][name].get("longname"),
                    "point": point, "provenance": provenance,
                }
                key = f"{self.latitude:.3f},{self.longitude:.3f}:{day}:{name}"
                rows.append(RawRecord(key, None, payload))
        return rows

    def pages(self, *, cursor=None, page_size=500):
        page_limit(page_size)
        offset = 0
        if cursor is not None:
            if (not isinstance(cursor, dict)
                    or set(cursor) != {"file_sha256", "version", "offset", "complete"}
                    or type(cursor["offset"]) is not int or cursor["offset"] < 0
                    or type(cursor["complete"]) is not bool):
                raise ContractError("Cursor NASA POWER inválido.")
            if cursor["version"] != VERSION:
                raise ContractError("Mudança do leitor exige revisão explícita do checkpoint.")
            if cursor["file_sha256"] == self.sha256:
                if cursor["complete"]:
                    return
                offset = cursor["offset"]
            # Outro arquivo (nova captura): reler tudo; identidades são estáveis.
        records = self.records()
        if offset > len(records):
            raise ContractError("Cursor ultrapassa o arquivo.")
        while offset < len(records):
            chunk = tuple(records[offset:offset + page_size])
            offset += len(chunk)
            yield RawPage(chunk, {
                "file_sha256": self.sha256, "version": VERSION,
                "offset": offset, "complete": offset == len(records),
            })
