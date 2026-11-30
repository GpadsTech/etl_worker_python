"""Recorte limitado dos CSVs anuais INMET, sem extrair caminhos do ZIP."""

import csv
from datetime import date, datetime
import hashlib
import io
import json
import re
import zipfile

from app.connectors.contracts import ContractError, RawPage, RawRecord, SourceMetadata, page_limit


TEMPERATURE = "TEMPERATURA DO AR - BULBO SECO, HORARIA (°C)"
VERSION = "inmet-hourly-v1"
MAX_MEMBER = 8 * 1024 * 1024
META_KEYS = (
    "REGIAO:", "UF:", "ESTACAO:", "CODIGO (WMO):", "LATITUDE:",
    "LONGITUDE:", "ALTITUDE:", "DATA DE FUNDACAO:",
)


def read_station(archive, station):
    """Layout comprovado no pacote 2025; divergências exigem revisão explícita."""
    with zipfile.ZipFile(archive) as zipped:
        members = [entry for entry in zipped.infolist()
                   if f"_{station}_" in entry.filename.upper()
                   and entry.filename.upper().endswith(".CSV")]
        if len(members) != 1:
            raise ContractError("Esperado exatamente um CSV por estação no pacote.")
        member = members[0]
        if (member.flag_bits & 1 or member.file_size > MAX_MEMBER
                or member.compress_size == 0
                or member.file_size / member.compress_size > 300):
            raise ContractError("CSV comprimido fora dos limites de segurança.")
        with zipped.open(member) as source:
            content = source.read(MAX_MEMBER + 1)
        if len(content) > MAX_MEMBER:
            raise ContractError("CSV ultrapassa limite.")
        # A leitura até EOF verifica também o CRC do membro.
    if any(128 <= value < 160 for value in content):
        raise ContractError("Codificação ambígua: rever caracteres de controle do CSV.")
    rows = list(csv.reader(io.StringIO(content.decode("latin-1")), delimiter=";"))
    if len(rows) < 10 or len(rows) > 9000:
        raise ContractError("Quantidade de linhas inesperada para CSV anual horário.")
    metadata = {}
    for key, row in zip(META_KEYS, rows[:8]):
        if len(row) != 2 or row[0] != key:
            raise ContractError("Cabeçalho de metadados INMET desconhecido.")
        metadata[key] = row[1]
    header = rows[8]
    if (header[:2] != ["Data", "Hora UTC"] or header.count(TEMPERATURE) != 1
            or metadata["CODIGO (WMO):"] != station):
        raise ContractError("Identificação, unidade ou referência temporal desconhecida.")
    metadata.update({
        "member": member.filename, "member_sha256": hashlib.sha256(content).hexdigest(),
        "encoding": "latin-1", "separator": ";", "decimal": ",",
        "header": header, "rows": len(rows) - 9,
    })
    return metadata, rows[9:]


class InmetConnector:
    def __init__(self, artifact, stations, start, end):
        self.start, self.end = date.fromisoformat(start), date.fromisoformat(end)
        self.stations = tuple(sorted(stations))
        if (not 1 <= len(self.stations) <= 3 or len(set(self.stations)) != len(self.stations)
                or any(not re.fullmatch(r"A[0-9]{3}", s) for s in self.stations)):
            raise ValueError("Escolha de uma a três estações automáticas distintas.")
        if (not 30 <= (self.end - self.start).days <= 90
                or self.start.year != artifact.manifest["year"]
                or self.end <= self.start
                or self.end > date(self.start.year + 1, 1, 1)):
            raise ValueError("Recorte deve conter 30–90 dias do ano do pacote; fim exclusivo.")
        self.artifact = artifact
        scope = {"stations": list(self.stations), "start": start, "end_exclusive": end,
                 "variables": ["air_temperature"], "identity": "inmet-scope-v1"}
        scope_hash = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
        self.metadata = SourceMetadata(
            "br.inmet.automatic.hourly", "INMET — estações automáticas horárias",
            VERSION, "scope:" + scope_hash, details=scope,
        )

    def pages(self, *, cursor=None, page_size=500):
        page_limit(page_size)
        offset = 0
        if cursor is not None:
            if (not isinstance(cursor, dict)
                    or set(cursor) != {"archive_sha256", "version", "offset", "complete"}
                    or not isinstance(cursor["archive_sha256"], str)
                    or not re.fullmatch(r"[0-9a-f]{64}", cursor["archive_sha256"])
                    or type(cursor["offset"]) is not int or cursor["offset"] < 0
                    or type(cursor["complete"]) is not bool):
                raise ContractError("Cursor INMET inválido.")
            if cursor["version"] != VERSION:
                raise ContractError("Mudança do transformador exige revisão explícita do checkpoint.")
            if cursor["archive_sha256"] == self.artifact.sha256:
                if cursor["complete"]:
                    return
                offset = cursor["offset"]
            # Nova publicação: reler recorte, mantendo identidades das observações.
        records = []
        for station in self.stations:
            meta, rows = read_station(self.artifact.path, station)
            column = meta["header"].index(TEMPERATURE)
            seen = set()
            for number, row in enumerate(rows, 10):
                if not row:
                    continue
                try:
                    day = datetime.strptime(row[0], "%Y/%m/%d").date()
                except (ValueError, IndexError):
                    raise ContractError("Data inválida impede delimitar o recorte com segurança.") from None
                if not self.start <= day < self.end:
                    continue
                hour = row[1] if len(row) > 1 else ""
                identity = f"{station}:{row[0]}:{hour}:air_temperature"
                if identity in seen:
                    raise ContractError("Horário repetido no CSV da estação.")
                seen.add(identity)
                payload = {
                    "station": meta, "date": row[0], "hour": hour,
                    "reading": row[column] if len(row) == len(meta["header"]) else None,
                    "row": row, "line": number, "variable": "air_temperature",
                    "unit": "degC", "source_header": TEMPERATURE,
                    "provenance": {**self.artifact.provenance(),
                                   "member": meta["member"],
                                   "member_sha256": meta["member_sha256"]},
                }
                records.append(RawRecord(identity, None, payload))
            if not seen:
                raise ContractError("Estação sem linhas no recorte escolhido.")
        if offset > len(records):
            raise ContractError("Cursor ultrapassa o recorte.")
        while offset < len(records):
            chunk = tuple(records[offset:offset + page_size])
            offset += len(chunk)
            yield RawPage(chunk, {
                "archive_sha256": self.artifact.sha256, "version": VERSION,
                "offset": offset, "complete": offset == len(records),
            })
