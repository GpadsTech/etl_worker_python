"""INMET: primeira versão imutável; nova publicação só muda com autorização explícita."""

import re
import uuid

from psycopg2.extras import Json

from app.connectors.contracts import ContractError
from app.repository.external_repository import SqlExternalStore


class SourceRevisionRequired(ContractError):
    pass


class RevisionPersistenceError(RuntimeError):
    pass


class InmetSqlStore(SqlExternalStore):
    def __init__(self, database, *, allow_revision=False, batch_size=None):
        super().__init__(database, batch_size)
        self.allow_revision = allow_revision

    def _insert_records(self, cursor, metadata, run_id, prepared):
        if metadata.source_key != "br.inmet.automatic.hourly":
            raise ContractError("Store de revisão reservado ao INMET.")
        observations = [
            (record, observation) for record in prepared for observation in record.observations
        ]
        if not observations:
            return 0
        # O writer restrito não tem UPDATE, nem para SELECT FOR UPDATE.
        # A trava global do store já serializa cargas; lock de linha é administrativo.
        row_lock = " FOR UPDATE" if self.allow_revision else ""
        cursor.execute("""
            SELECT observation_key, value, unit, variable, point_key, observed_start, observed_end,
                   time_reference, reference_time, quality, raw_payload, to_jsonb(o)
            FROM external_observations o
            WHERE source_key=%s AND observation_key=ANY(%s)
        """ + row_lock, (metadata.source_key, [observation.observation_key for _, observation in observations]))
        existing = {row[0]: row for row in cursor.fetchall()}
        changes = []
        for record, observation in observations:
            row = existing.get(observation.observation_key)
            if row is None:
                continue
            desired = (
                observation.value, observation.unit, observation.variable, observation.point.point_key,
                observation.observed_start, observation.observed_end, observation.time_reference,
                observation.reference_time, observation.quality,
            )
            if tuple(row[1:10]) == desired:
                continue
            old_hash = row[10].get("provenance", {}).get("archive_sha256")
            new_hash = record.raw.payload.get("provenance", {}).get("archive_sha256")
            if not all(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value)
                       for value in (old_hash, new_hash)):
                raise SourceRevisionRequired("Revisão exige procedência anterior e nova verificáveis.")
            if old_hash == new_hash:
                raise SourceRevisionRequired("Mesmo arquivo produziu valores diferentes; revisão da transformação necessária.")
            if not self.allow_revision:
                raise SourceRevisionRequired("Nova publicação altera observações; repetir com aprovação administrativa explícita.")
            changes.append((record, observation, row[11], old_hash, new_hash))
        inserted = super()._insert_records(cursor, metadata, run_id, prepared)
        for record, observation, before, old_hash, new_hash in changes:
            try:
                self._revise(cursor, metadata, run_id, record, observation, before, old_hash, new_hash)
            except Exception as error:
                # Nem a alteração nem sua auditoria podem virar rejeição comum.
                raise RevisionPersistenceError("Falha ao guardar revisão; desfazer a página.") from error
        return inserted

    def _revise(self, cursor, metadata, run_id, record, observation, before, old_hash, new_hash):
        cursor.execute("""
            UPDATE external_observations SET
                value=%s, unit=%s, variable=%s, point_key=%s, observed_start=%s, observed_end=%s,
                time_reference=%s, reference_time=%s, quality=%s, raw_payload=%s,
                connector_version=%s, stream_key=%s, run_id=%s, ingested_at=now()
            WHERE source_key=%s AND observation_key=%s RETURNING to_jsonb(external_observations)
        """, (
            observation.value, observation.unit, observation.variable, observation.point.point_key,
            observation.observed_start, observation.observed_end, observation.time_reference,
            observation.reference_time, Json(observation.quality), Json(record.raw.payload),
            metadata.connector_version, metadata.stream_key, run_id,
            metadata.source_key, observation.observation_key,
        ))
        after = cursor.fetchone()[0]
        cursor.execute("""
            INSERT INTO external_observation_revisions (
                revision_id,source_key,observation_key,stream_key,run_id,
                old_artifact_sha256,new_artifact_sha256,before_row,after_row
            ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """, (
            str(uuid.uuid4()), metadata.source_key, observation.observation_key,
            metadata.stream_key, run_id, old_hash, new_hash, Json(before), Json(after),
        ))
