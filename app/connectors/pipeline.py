"""Transformação fora da rede/SQL; página confirmada por um store separado."""

from copy import deepcopy
from dataclasses import dataclass
from itertools import islice
from typing import Callable

from app.connectors.contracts import (
    Connector, ContractError, InvalidRecord, RawPage, RawRecord, SourceMetadata, cursor_token,
)
from app.connectors.observations import ExternalObservation


@dataclass(frozen=True, slots=True)
class PreparedRecord:
    raw: RawRecord
    observations: tuple[ExternalObservation, ...] = ()
    reason_code: str | None = None


@dataclass(frozen=True, slots=True)
class PageCounts:
    records_seen: int = 0
    inserted: int = 0
    existing: int = 0
    rejected: int = 0


def transform_page(page, transform: Callable):
    prepared = []
    total = 0
    for raw in page.records:
        try:
            # Transformador não pode modificar a prova original guardada.
            observations = tuple(islice(iter(transform(deepcopy(raw))), 1001))
            if not observations:
                raise InvalidRecord("no_observations")
            if len(observations) > 1000:
                raise InvalidRecord("too_many_observations")
            if not all(isinstance(row, ExternalObservation) for row in observations):
                raise ContractError("Transformador deve retornar ExternalObservation.")
            if any(row.original_id != raw.original_id for row in observations):
                raise ContractError("Transformador deve preservar original_id.")
            total += len(observations)
            if total > 10000:
                raise ContractError("Mais de 10000 observações na página; reduzir a aquisição.")
            prepared.append(PreparedRecord(raw, observations))
        except InvalidRecord as error:
            prepared.append(PreparedRecord(raw, reason_code=error.code))
    return tuple(prepared)


class ExternalPipeline:
    def __init__(self, store, *, page_size=500):
        if isinstance(page_size, bool) or not isinstance(page_size, int) or not 1 <= page_size <= 10000:
            raise ValueError("Página deve estar entre 1 e 10000.")
        self.store = store
        self.page_size = page_size

    def run(self, connector: Connector, transform: Callable):
        metadata = connector.metadata
        if not isinstance(metadata, SourceMetadata):
            raise ContractError("Metadados da fonte ausentes.")
        with self.store.exclusive():
            run_id = self.store.start(metadata)
            try:
                cursor = self.store.checkpoint(metadata)
                seen = {cursor_token(cursor)} if cursor is not None else set()
                for page in connector.pages(cursor=deepcopy(cursor), page_size=self.page_size):
                    if not isinstance(page, RawPage) or len(page.records) > self.page_size:
                        raise ContractError("Página incompatível ou acima do limite.")
                    keys = [raw.record_key for raw in page.records]
                    if len(keys) != len(set(keys)):
                        raise ContractError("record_key repetido na mesma página.")
                    token = cursor_token(page.cursor_after)
                    if token in seen:
                        raise ContractError("Cursor repetido; não avançar.")
                    prepared = transform_page(page, transform)
                    self.store.save_page(metadata, run_id, page, prepared)
                    cursor = deepcopy(page.cursor_after)
                    seen.add(token)
                self.store.finish(metadata, run_id, "succeeded")
            except BaseException as error:
                self.store.finish(metadata, run_id, "failed", type(error).__name__)
                raise
            return run_id
