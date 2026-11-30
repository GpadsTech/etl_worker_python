"""Conector de exemplo: dados fictícios em memória, sem conhecer o banco."""

from copy import deepcopy

from app.connectors.contracts import ContractError, RawPage, page_limit


class OfflineConnector:
    def __init__(self, metadata, records):
        self.metadata = metadata
        self.records = tuple(records)

    def pages(self, *, cursor=None, page_size=500):
        offset = 0
        if cursor is not None:
            if (not isinstance(cursor, dict) or set(cursor) != {"offset"}
                    or isinstance(cursor["offset"], bool) or not isinstance(cursor["offset"], int)
                    or not 0 <= cursor["offset"] <= len(self.records)):
                raise ContractError("Cursor offline inválido.")
            offset = cursor["offset"]
        page_limit(page_size)
        while offset < len(self.records):
            rows = deepcopy(self.records[offset:offset + page_size])
            offset += len(rows)
            yield RawPage(rows, {"offset": offset})
