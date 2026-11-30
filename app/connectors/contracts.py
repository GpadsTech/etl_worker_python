"""Aquisição entrega JSON bruto e cursores opacos, sem gravar no banco."""

from dataclasses import dataclass, field
import json
import math
import re
from typing import Any, Iterator, Protocol, runtime_checkable


class ContractError(RuntimeError):
    """Conector incompatível: interromper sem avançar a página."""


class InvalidRecord(ValueError):
    """Dado inválido; código sem valores privados para registrar a rejeição."""

    def __init__(self, code):
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,79}", code):
            raise ValueError("Código de rejeição inválido.")
        self.code = code
        super().__init__(code)


def text(value, field_name):
    if not isinstance(value, str) or not value.strip():
        raise InvalidRecord("invalid_" + field_name)
    return value


def json_value(value):
    """Sem NaN, objetos Python ou conversão silenciosa de chaves."""
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float) and math.isfinite(value):
        return
    if isinstance(value, list):
        for item in value:
            json_value(item)
        return
    if isinstance(value, dict) and all(isinstance(key, str) for key in value):
        for item in value.values():
            json_value(item)
        return
    raise ContractError("Esperado conteúdo JSON válido.")


def cursor_token(cursor):
    if not isinstance(cursor, dict):
        raise ContractError("Cursor deve ser objeto JSON; não é um firebase_id.")
    json_value(cursor)
    return json.dumps(cursor, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def page_limit(value):
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 10000:
        raise ContractError("Tamanho de página deve estar entre 1 e 10000.")
    return value


@dataclass(frozen=True, slots=True)
class SourceMetadata:
    source_key: str
    name: str
    connector_version: str
    stream_key: str = "default"
    details: dict = field(default_factory=dict)

    def __post_init__(self):
        if not isinstance(self.source_key, str) or not re.fullmatch(r"[a-z][a-z0-9_.:-]{0,127}", self.source_key):
            raise ContractError("Namespace da fonte inválido.")
        for name in ("name", "connector_version", "stream_key"):
            text(getattr(self, name), name)
        if len(self.stream_key.encode()) > 512:
            raise ContractError("stream_key deve ter até 512 bytes.")
        if not isinstance(self.details, dict):
            raise ContractError("Metadados da fonte devem ser objeto JSON.")
        json_value(self.details)


@dataclass(frozen=True, slots=True)
class RawRecord:
    record_key: str
    original_id: str | None
    payload: Any

    def __post_init__(self):
        text(self.record_key, "record_key")
        if len(self.record_key.encode()) > 512:
            raise ContractError("record_key deve ter até 512 bytes; preservar o ID original separadamente.")
        if self.original_id is not None:
            text(self.original_id, "original_id")
        json_value(self.payload)


@dataclass(frozen=True, slots=True)
class RawPage:
    records: tuple[RawRecord, ...]
    cursor_after: dict

    def __post_init__(self):
        cursor_token(self.cursor_after)
        if not isinstance(self.records, tuple) or not all(isinstance(row, RawRecord) for row in self.records):
            raise ContractError("Página deve conter uma tupla de RawRecord.")


@runtime_checkable
class Connector(Protocol):
    metadata: SourceMetadata

    def pages(self, *, cursor: dict | None, page_size: int) -> Iterator[RawPage]:
        """Aquisição apenas; cursor_after permanece válido inclusive no fim."""
        ...
