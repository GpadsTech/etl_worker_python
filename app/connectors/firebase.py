"""Adapter do Firebase para o contrato; persistência legada permanece separada."""

from app.connectors.contracts import ContractError, RawPage, RawRecord, SourceMetadata, page_limit
from app.firebase.pagination import iter_pages, last_key


class FirebaseConnector:
    def __init__(self, reference, source, device_id, *, horizon=None, page_reader=iter_pages):
        if source not in ("sensores", "boias"):
            raise ContractError("Coleção Firebase não suportada.")
        self.reference = reference
        self.horizon = horizon
        self.page_reader = page_reader
        self.metadata = SourceMetadata(
            source_key="firebase." + source, name="Firebase " + source,
            connector_version="firebase-key-v1", stream_key=device_id,
            details={"backend": "firebase", "collection": source},
        )

    def pages(self, *, cursor=None, page_size=500):
        page_limit(page_size)
        if cursor is not None and (
            not isinstance(cursor, dict) or set(cursor) != {"last_key"}
            or not isinstance(cursor["last_key"], str)
        ):
            raise ContractError("Cursor Firebase deve conter somente last_key.")
        after = cursor["last_key"] if cursor is not None else None
        horizon = self.horizon if self.horizon is not None else last_key(self.reference)
        if horizon is None:
            return
        for records in self.page_reader(self.reference, page_size, after=after, end=horizon):
            yield RawPage(
                tuple(RawRecord(key, key, payload) for key, payload in records.items()),
                {"last_key": max(records)},
            )
