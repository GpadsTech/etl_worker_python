"""Carga externa: observações, rejeições, contadores e cursor no mesmo commit."""

from dataclasses import asdict
import uuid

from psycopg2 import DataError, IntegrityError
from psycopg2.extras import Json, execute_values

from app.connectors.contracts import ContractError
from app.connectors.pipeline import PageCounts
from app.repository.base import configured_batch_size


class SqlExternalStore:
    def __init__(self, database, batch_size=None):
        self.database = database
        self.batch_size = configured_batch_size(batch_size)

    def exclusive(self):
        return self.database.exclusive()

    def start(self, metadata):
        run_id = str(uuid.uuid4())
        try:
            with self.database.connect().cursor() as cursor:
                cursor.execute(
                    "INSERT INTO external_sources (source_key,name,metadata) VALUES (%s,%s,%s) "
                    "ON CONFLICT (source_key) DO NOTHING",
                    (metadata.source_key, metadata.name, Json(metadata.details)),
                )
                cursor.execute(
                    "INSERT INTO external_runs (run_id,source_key,stream_key,connector_version,status) "
                    "VALUES (%s,%s,%s,%s,'running')",
                    (run_id, metadata.source_key, metadata.stream_key, metadata.connector_version),
                )
            self.database.commit()
            return run_id
        except BaseException:
            self.database.rollback()
            raise

    def checkpoint(self, metadata):
        try:
            with self.database.connect().cursor() as cursor:
                cursor.execute(
                    "SELECT cursor FROM external_checkpoints WHERE source_key=%s AND stream_key=%s",
                    (metadata.source_key, metadata.stream_key),
                )
                row = cursor.fetchone()
            return row[0] if row else None
        finally:
            # Nenhuma transação aberta durante a próxima aquisição na rede.
            self.database.rollback()

    def _bulk(self, cursor, query, rows):
        inserted = 0
        for start in range(0, len(rows), self.batch_size):
            chunk = rows[start:start + self.batch_size]
            execute_values(cursor, query, chunk, page_size=len(chunk))
            inserted += cursor.rowcount
        return inserted

    def _insert_records(self, cursor, metadata, run_id, prepared):
        points, rows = {}, []
        for record in prepared:
            for observation in record.observations:
                point = observation.point
                points.setdefault(point.point_key, (
                    metadata.source_key, point.point_key, point.kind, point.original_id,
                    point.name, point.latitude, point.longitude, point.grid_id, point.cell_id,
                ))
                rows.append((
                    metadata.source_key, observation.observation_key, record.raw.record_key,
                    observation.original_id, point.point_key, observation.variable, observation.unit,
                    observation.observed_start, observation.observed_end, observation.time_reference,
                    observation.reference_time, observation.value, Json(observation.quality),
                    metadata.connector_version, metadata.stream_key, run_id, Json(record.raw.payload),
                ))
        self._bulk(cursor, """
            INSERT INTO external_points
            (source_key,point_key,kind,original_id,name,latitude,longitude,grid_id,cell_id)
            VALUES %s ON CONFLICT (source_key,point_key) DO NOTHING
        """, list(points.values()))
        return self._bulk(cursor, """
            INSERT INTO external_observations (
                source_key,observation_key,record_key,original_id,point_key,variable,unit,
                observed_start,observed_end,time_reference,reference_time,value,quality,
                connector_version,stream_key,run_id,raw_payload
            ) VALUES %s ON CONFLICT (source_key,observation_key) DO NOTHING
        """, rows)

    def _write_checkpoint(self, cursor, metadata, run_id, page):
        cursor.execute(
            "INSERT INTO external_checkpoints (source_key,stream_key,cursor,run_id) "
            "VALUES (%s,%s,%s,%s) ON CONFLICT (source_key,stream_key) DO UPDATE "
            "SET cursor=EXCLUDED.cursor, run_id=EXCLUDED.run_id, updated_at=now()",
            (metadata.source_key, metadata.stream_key, Json(page.cursor_after), run_id),
        )

    def save_page(self, metadata, run_id, page, prepared):
        valid = [record for record in prepared if record.reason_code is None]
        rejected = [(record.raw, record.reason_code) for record in prepared if record.reason_code]
        inserted = 0
        try:
            with self.database.connect().cursor() as cursor:
                cursor.execute(
                    "SELECT status FROM external_runs WHERE source_key=%s AND stream_key=%s "
                    "AND run_id=%s FOR UPDATE", (metadata.source_key, metadata.stream_key, run_id),
                )
                row = cursor.fetchone()
                if row is None or row[0] != "running":
                    raise ContractError("Execução externa não está ativa.")
                cursor.execute("SAVEPOINT external_bulk")
                try:
                    inserted = self._insert_records(cursor, metadata, run_id, valid)
                except (DataError, IntegrityError):
                    cursor.execute("ROLLBACK TO SAVEPOINT external_bulk")
                    # Isolar registros SQL inválidos, sem perder os demais.
                    for record in valid:
                        cursor.execute("SAVEPOINT external_record")
                        try:
                            inserted += self._insert_records(cursor, metadata, run_id, [record])
                        except (DataError, IntegrityError) as error:
                            cursor.execute("ROLLBACK TO SAVEPOINT external_record")
                            rejected.append((record.raw, "sql_" + type(error).__name__))
                        except BaseException:
                            cursor.execute("ROLLBACK TO SAVEPOINT external_record")
                            raise
                        finally:
                            cursor.execute("RELEASE SAVEPOINT external_record")
                except BaseException:
                    cursor.execute("ROLLBACK TO SAVEPOINT external_bulk")
                    raise
                finally:
                    cursor.execute("RELEASE SAVEPOINT external_bulk")
                self._bulk(cursor, """
                    INSERT INTO external_rejections (
                        source_key,stream_key,record_key,original_id,payload,reason_code,
                        connector_version,run_id
                    ) VALUES %s ON CONFLICT (source_key,stream_key,record_key) DO NOTHING
                """, [
                    (metadata.source_key, metadata.stream_key, raw.record_key, raw.original_id,
                     Json(raw.payload), reason, metadata.connector_version, run_id)
                    for raw, reason in rejected
                ])
                sql_bad_keys = {raw.record_key for raw, _ in rejected}
                attempted = sum(len(record.observations) for record in valid
                                if record.raw.record_key not in sql_bad_keys)
                counts = PageCounts(len(prepared), inserted, attempted - inserted, len(rejected))
                self._write_checkpoint(cursor, metadata, run_id, page)
                cursor.execute(
                    "UPDATE external_runs SET records_seen=records_seen+%s, inserted=inserted+%s, "
                    "existing=existing+%s, rejected=rejected+%s, pages_committed=pages_committed+1 "
                    "WHERE run_id=%s AND source_key=%s AND stream_key=%s",
                    (*asdict(counts).values(), run_id, metadata.source_key, metadata.stream_key),
                )
            self.database.commit()
            return counts
        except BaseException:
            self.database.rollback()
            raise

    def finish(self, metadata, run_id, status, error_type=None):
        try:
            with self.database.connect().cursor() as cursor:
                cursor.execute(
                    "UPDATE external_runs SET status=%s, finished_at=now(), error_type=%s "
                    "WHERE run_id=%s AND source_key=%s AND stream_key=%s AND status='running'",
                    (status, error_type, run_id, metadata.source_key, metadata.stream_key),
                )
                if cursor.rowcount != 1:
                    raise ContractError("Execução externa não encontrada/encerrada.")
            self.database.commit()
        except BaseException:
            self.database.rollback()
            raise
