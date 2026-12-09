"""T07 em SQL real, exclusivamente em tabelas TEMP da sessão."""

from pathlib import Path
from unittest.mock import patch

from psycopg2.extras import RealDictCursor
from psycopg2.errors import ForeignKeyViolation

from app.connectors.contracts import RawRecord
from app.connectors.example import fixtures
from app.connectors.offline import OfflineConnector
from app.connectors.pipeline import ExternalPipeline
from app.repository.external_repository import SqlExternalStore
from app.transformer.external import normalize_external
from tests.connector_scenarios import ExternalScenarios
from tests.integration.gate import integration_test
from tests.integration.temporary_database import TemporaryDatabaseTestCase


@integration_test
class TestExternalSQL(ExternalScenarios, TemporaryDatabaseTestCase):
    def setUp(self):
        super().setUp()
        ddl = Path("app/sql/migrations/006_external_connectors.sql").read_text(encoding="utf-8")
        ddl = ddl.split("-- Access policy:")[0]
        ddl = ddl.replace("CREATE TABLE IF NOT EXISTS etl_private.", "CREATE TEMP TABLE ")
        ddl = ddl.replace("etl_private.", "pg_temp.")
        with self.database.connect().cursor() as cursor:
            cursor.execute(ddl)
        self.database.commit()
        self.store = SqlExternalStore(self.database, batch_size=2)

    def counts(self):
        result = {}
        with self.database.connect().cursor() as cursor:
            for name in ("sources", "points", "observations", "runs", "checkpoints", "rejections"):
                cursor.execute(f"SELECT count(*) FROM pg_temp.external_{name}")
                result[name] = cursor.fetchone()[0]
        return result

    def run_state(self, run_id):
        with self.database.connect().cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute("SELECT * FROM pg_temp.external_runs WHERE run_id=%s", (run_id,))
            return dict(cursor.fetchone())

    def observations(self):
        with self.database.connect().cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute("""
                SELECT o.*, p.kind AS point_kind, p.original_id AS point_original_id
                FROM pg_temp.external_observations o JOIN pg_temp.external_points p
                USING (source_key,point_key)
            """)
            return [dict(row) for row in cursor.fetchall()]

    def rejections(self):
        with self.database.connect().cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute("SELECT * FROM pg_temp.external_rejections")
            return [dict(row) for row in cursor.fetchall()]

    def test_failure_between_rows_and_checkpoint_rolls_back_the_whole_page(self):
        first, _ = fixtures()
        with patch.object(self.store, "_write_checkpoint", side_effect=RuntimeError("controlled")):
            with self.assertRaises(RuntimeError):
                self.pipeline().run(first, normalize_external)
        self.assertEqual(self.counts()["observations"], 0)
        self.assertEqual(self.counts()["rejections"], 0)
        self.assertIsNone(self.store.checkpoint(first.metadata))
        self.pipeline().run(first, normalize_external)
        self.assertEqual(self.counts()["observations"], 2)
        self.assertEqual(self.counts()["rejections"], 1)

    def test_sql_invalid_record_does_not_discard_valid_records(self):
        first, _ = fixtures()
        raw = first.records[0]
        bad = RawRecord("sql-bad", "sql-bad", dict(raw.payload, value=999))
        connector = OfflineConnector(first.metadata, [raw, bad, first.records[-1]])
        with self.database.connect().cursor() as cursor:
            cursor.execute("ALTER TABLE pg_temp.external_observations ADD CHECK (value <> 999)")
        self.database.commit()
        run_id = ExternalPipeline(self.store, page_size=3).run(connector, normalize_external)
        self.assertEqual(self.counts()["observations"], 2)
        self.assertEqual(self.counts()["rejections"], 1)
        self.assertEqual(self.run_state(run_id)["inserted"], 2)
        self.assertEqual(self.run_state(run_id)["rejected"], 1)
        self.assertEqual(self.rejections()[0]["reason_code"], "sql_CheckViolation")
        self.assertEqual(self.store.checkpoint(first.metadata), {"offset": 3})

    def test_checkpoint_cannot_reference_execution_from_another_source(self):
        first, second = fixtures()
        first_id = self.pipeline().run(first, normalize_external)
        self.pipeline().run(second, normalize_external)
        with self.assertRaises(ForeignKeyViolation):
            with self.database.connect().cursor() as cursor:
                cursor.execute(
                    "UPDATE pg_temp.external_checkpoints SET run_id=%s WHERE source_key=%s",
                    (first_id, second.metadata.source_key),
                )
        self.database.rollback()
        self.assertEqual(self.store.checkpoint(second.metadata), {"offset": 2})
