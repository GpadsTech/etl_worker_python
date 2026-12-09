"""Permissões reais: executar SOMENTE em banco/cluster descartável dedicado.

Exige RUN_INTEGRATION=1, RUN_PERMISSION_INTEGRATION=1 e
PERMISSION_TEST_DATABASE igual ao POSTGRES_DB configurado.
Cria roles e tabelas permanentes exclusivamente nesse ambiente autorizado.
"""

import os
import json
from pathlib import Path
import subprocess
import sys
import unittest

import psycopg2

from app.config.config import config
from app.database.connection import DatabaseConnection
from app.models.sensor import Sensor
from app.models.rejection import Rejection
from app.repository.sensor_repository import SensorRepository
from app.repository.checkpoint_repository import CheckpointRepository
from app.repository.rejection_repository import RejectionRepository
from datetime import datetime
from tests.integration.gate import integration_test


@integration_test
@unittest.skipUnless(
    os.environ.get("RUN_PERMISSION_INTEGRATION") == "1",
    "Permissões exigem cluster descartável e RUN_PERMISSION_INTEGRATION=1.",
)
class TestPrivateAccess(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not os.environ.get("PERMISSION_TEST_DATABASE"):
            raise RuntimeError("Defina PERMISSION_TEST_DATABASE para autorizar o banco descartável.")
        if config.POSTGRES_DB != os.environ["PERMISSION_TEST_DATABASE"]:
            raise RuntimeError("O banco configurado não corresponde a PERMISSION_TEST_DATABASE.")
        cls.database = DatabaseConnection()
        cls.addClassCleanup(cls.database.close)
        cls.connection = cls.database.connect()
        root = Path(__file__).resolve().parents[2] / "app/sql/migrations"
        cls.migration = (root / "003_private_access.sql").read_text(encoding="utf-8")
        with cls.connection.cursor() as cursor:
            cursor.execute("SELECT to_regclass('etl_private.sensor_data'), to_regclass('public.sensor_data')")
            if any(cursor.fetchone()):
                raise RuntimeError("O banco de permissões deve começar vazio.")
            cursor.execute("SET search_path TO public, pg_catalog")
        cls.connection.commit()
        for path in sorted(root.glob("00[0-2]_*.sql")):
            with cls.connection.cursor() as cursor:
                cursor.execute(path.read_text(encoding="utf-8"))
            cls.connection.commit()
        with cls.connection.cursor() as cursor:
            # Simula grants automáticos da Data API em tabelas originalmente públicas.
            for role in ("anon", "authenticated", "service_role"):
                cursor.execute(f"CREATE ROLE {role} NOLOGIN")
                cursor.execute(f"GRANT ALL ON ALL TABLES IN SCHEMA public TO {role}")
            cursor.execute("""
                INSERT INTO public.sensor_data (sensor_id, firebase_id, timestamp)
                VALUES ('EST', 'preserved', '2026-08-20');
                INSERT INTO public.buoy_data (buoy_id, firebase_id, timestamp)
                VALUES ('BOIA', 'preserved', '2026-08-20');
            """)
        cls.connection.commit()
        with cls.connection.cursor() as cursor:
            cursor.execute(cls.migration)
            cursor.execute((root / "004_measurement_timestamptz.sql").read_text(encoding="utf-8"))
            cursor.execute((root / "005_historical_corrections.sql").read_text(encoding="utf-8"))
            cursor.execute((root / "006_external_connectors.sql").read_text(encoding="utf-8"))
            cursor.execute((root / "007_inmet_revisions.sql").read_text(encoding="utf-8"))
        cls.connection.commit()

    def setUp(self):
        with self.connection.cursor() as cursor:
            cursor.execute("RESET ROLE")
            cursor.execute("SET search_path TO etl_private, pg_catalog")
        self.connection.commit()

    def tearDown(self):
        self.connection.rollback()
        with self.connection.cursor() as cursor:
            cursor.execute("RESET ROLE")
        self.connection.commit()

    def as_role(self, role):
        with self.connection.cursor() as cursor:
            cursor.execute(f"SET ROLE {role}")
        self.connection.commit()

    def denied(self, sql):
        with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
            with self.connection.cursor() as cursor:
                cursor.execute(sql)
        self.connection.rollback()

    def test_roles_have_no_login_or_elevated_attributes(self):
        with self.connection.cursor() as cursor:
            cursor.execute("""
                SELECT rolname, rolcanlogin, rolsuper, rolcreatedb, rolcreaterole,
                       rolreplication, rolbypassrls
                FROM pg_roles WHERE rolname IN ('etl_writer', 'ai_reader')
                ORDER BY rolname
            """)
            self.assertEqual(cursor.fetchall(), [
                ("ai_reader", False, False, False, False, False, False),
                ("etl_writer", False, False, False, False, False, False),
            ])

    def test_inmet_revision_audit_remains_admin_only_and_repeatable(self):
        with self.connection.cursor() as cursor:
            cursor.execute(Path("app/sql/migrations/007_inmet_revisions.sql").read_text(encoding="utf-8"))
        self.connection.commit()
        for role in ("etl_writer", "ai_reader", "anon", "authenticated", "service_role"):
            self.as_role(role)
            self.denied("SELECT * FROM etl_private.external_observation_revisions")
            self.denied("INSERT INTO etl_private.external_observation_revisions DEFAULT VALUES")
            with self.connection.cursor() as cursor:
                cursor.execute("RESET ROLE")
            self.connection.commit()

    def test_inmet_first_load_and_replay_use_restricted_writer(self):
        import tempfile
        from app.connectors.inmet import InmetConnector
        from app.connectors.pipeline import ExternalPipeline
        from app.repository.inmet_repository import InmetSqlStore
        from app.transformer.inmet import normalize_inmet
        from tests.unit.test_inmet import make_archive
        self.as_role("etl_writer")
        with tempfile.TemporaryDirectory() as folder:
            connector = InmetConnector(make_archive(Path(folder) / "a.zip"),
                                       ["A001"], "2025-01-01", "2025-01-31")
            pipeline = ExternalPipeline(InmetSqlStore(self.database))
            pipeline.run(connector, normalize_inmet)
            from dataclasses import replace
            from app.connectors.offline import OfflineConnector
            replay = OfflineConnector(replace(connector.metadata, stream_key="restricted-replay"),
                                      next(connector.pages(cursor=None)).records)
            pipeline.run(replay, normalize_inmet)
            with self.connection.cursor() as cursor:
                cursor.execute("SELECT count(*) FROM external_observations WHERE source_key=%s",
                               (connector.metadata.source_key,))
                self.assertEqual(cursor.fetchone()[0], 1)
            self.connection.commit()

    def test_correction_audit_is_admin_only_and_migration_is_repeatable(self):
        with self.connection.cursor() as cursor:
            cursor.execute(Path("app/sql/migrations/005_historical_corrections.sql").read_text(encoding="utf-8"))
        self.connection.commit()
        for role in ("etl_writer", "ai_reader", "anon", "authenticated", "service_role"):
            self.as_role(role)
            for statement in (
                "SELECT * FROM etl_private.etl_corrections",
                "DELETE FROM etl_private.etl_corrections",
            ):
                self.denied(statement)
            with self.connection.cursor() as cursor:
                cursor.execute("RESET ROLE")
            self.connection.commit()

    def test_external_writer_and_reader_permissions_and_identity(self):
        from app.connectors.example import fixtures
        from app.connectors.pipeline import ExternalPipeline
        from app.repository.external_repository import SqlExternalStore
        from app.transformer.external import normalize_external

        self.as_role("etl_writer")
        store = SqlExternalStore(self.database, batch_size=2)
        for connector in fixtures():
            ExternalPipeline(store, page_size=2).run(connector, normalize_external)
        with self.connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM external_observations")
            self.assertEqual(cursor.fetchone()[0], 4)
            cursor.execute(
                "SELECT count(DISTINCT source_key), count(DISTINCT observation_key) "
                "FROM external_observations WHERE original_id='123' AND unit='degC'"
            )
            self.assertEqual(cursor.fetchone(), (2, 1))
        self.connection.commit()
        for statement in (
            "UPDATE external_observations SET value=0",
            "DELETE FROM external_sources", "DELETE FROM external_rejections",
            "TRUNCATE external_checkpoints",
            "ALTER TABLE external_points ADD COLUMN forbidden INTEGER",
        ):
            self.denied(statement)
        self.as_role("ai_reader")
        for table in ("external_sources", "external_points", "external_observations",
                      "external_runs", "external_checkpoints", "external_rejections"):
            self.denied(f"SELECT * FROM {table}")

    def test_external_migration_is_repeatable_without_changing_existing_rows(self):
        with self.connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM external_observations")
            before = cursor.fetchone()[0]
            cursor.execute(Path("app/sql/migrations/006_external_connectors.sql").read_text(encoding="utf-8"))
            cursor.execute("SELECT count(*) FROM external_observations")
            self.assertEqual(cursor.fetchone()[0], before)
        self.connection.commit()

    def test_abrupt_process_exit_after_commits_then_new_process_resumes(self):
        """Somente o cluster autorizado: os._exit não executa finally/close."""
        code = """
import json
import os
from unittest.mock import Mock
from app.worker.etl_worker import ETLWorker
from app.operations.rehearse import SnapshotSource
worker = ETLWorker()
worker.logger = Mock()
worker.page_size = 2
worker.firebase = SnapshotSource({
    'sensores': {'T05_CRASH': {
        '-' + f'{n:019d}': None if n == 2 else {
            'hora': '2026-08-20 17:29:06', 'temperatura': n,
        } for n in range(1, 5)
    }}, 'boias': {},
})
if os.environ.get('T05_CRASH') == '1':
    worker.checkpoints.set = lambda *args: os._exit(77)
print(json.dumps(worker.process_sensors()))
worker.database.close()
"""
        environment = dict(os.environ, T05_CRASH="1")
        result = subprocess.run([sys.executable, "-c", code], env=environment,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 77, result.stderr)
        with self.connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM sensor_data WHERE sensor_id='T05_CRASH'")
            self.assertEqual(cursor.fetchone()[0], 1)
            cursor.execute("SELECT count(*) FROM etl_rejections WHERE device_id='T05_CRASH'")
            self.assertEqual(cursor.fetchone()[0], 1)
            cursor.execute("SELECT last_key FROM etl_checkpoint WHERE device_id='T05_CRASH'")
            self.assertIsNone(cursor.fetchone())
        self.connection.commit()
        environment["T05_CRASH"] = "0"
        result = subprocess.run([sys.executable, "-c", code], env=environment,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [4, 2, 1, 1])
        with self.connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM sensor_data WHERE sensor_id='T05_CRASH'")
            self.assertEqual(cursor.fetchone()[0], 3)
            cursor.execute("SELECT count(*) FROM etl_rejections WHERE device_id='T05_CRASH'")
            self.assertEqual(cursor.fetchone()[0], 1)
            cursor.execute("SELECT last_key FROM etl_checkpoint WHERE device_id='T05_CRASH'")
            self.assertEqual(cursor.fetchone()[0], "-" + f"{4:019d}")
        self.connection.commit()

    def test_moving_tables_preserves_data_indexes_and_removes_public_objects(self):
        with self.connection.cursor() as cursor:
            for table in ("sensor_data", "buoy_data", "etl_checkpoint", "etl_rejections",
                          "external_sources", "external_points", "external_observations",
                          "external_runs", "external_checkpoints", "external_rejections"):
                cursor.execute("SELECT to_regclass(%s)", (f"public.{table}",))
                self.assertIsNone(cursor.fetchone()[0])
                cursor.execute("SELECT to_regclass(%s)", (f"etl_private.{table}",))
                self.assertIsNotNone(cursor.fetchone()[0])
            for table in ("sensor_data", "buoy_data"):
                cursor.execute(f"SELECT count(*) FROM etl_private.{table} WHERE firebase_id = 'preserved'")
                self.assertEqual(cursor.fetchone()[0], 1)
            for index in ("idx_sensor_sensor_time", "idx_buoy_time"):
                cursor.execute("SELECT to_regclass(%s)", (f"etl_private.{index}",))
                self.assertIsNotNone(cursor.fetchone()[0])

    def test_etl_runs_real_repositories_but_cannot_delete_or_change_structure(self):
        self.as_role("etl_writer")
        sensor = Sensor("writer-test", "EST", datetime(2026, 8, 20))
        repository = SensorRepository(self.database)
        self.assertTrue(repository.insert(sensor))
        self.assertFalse(repository.insert(sensor))
        checkpoint = CheckpointRepository(self.database)
        checkpoint.set("sensores", "EST", "one")
        checkpoint.set("sensores", "EST", "two")
        self.assertEqual(checkpoint.get("sensores", "EST"), "two")
        rejections = RejectionRepository(self.database)
        rejection = Rejection("sensores", "EST", "rejected-test", {}, "invalid")
        rejections.save_many([rejection])
        rejections.save_many([rejection])
        self.assertIn(rejection, rejections.pending())
        rejections.mark_resolved(rejection)
        with self.database.exclusive():
            pass
        for sql in (
            "UPDATE sensor_data SET temperatura = 1",
            "DELETE FROM sensor_data", "TRUNCATE buoy_data",
            "DELETE FROM etl_checkpoint", "DELETE FROM etl_rejections",
            "DROP TABLE sensor_data",
            "ALTER TABLE sensor_data ADD COLUMN forbidden integer",
            "CREATE TABLE etl_private.forbidden (id integer)",
        ):
            with self.subTest(sql=sql):
                self.denied(sql)

    def test_ai_reads_only_measurements(self):
        self.as_role("ai_reader")
        with self.connection.cursor() as cursor:
            cursor.execute("SELECT * FROM sensor_data")
            cursor.execute("SELECT * FROM buoy_data")
        self.connection.commit()
        for sql in (
            "SELECT * FROM etl_checkpoint", "SELECT * FROM etl_rejections",
            "INSERT INTO sensor_data (sensor_id, firebase_id, timestamp) VALUES ('X', 'X', now())",
            "UPDATE buoy_data SET ph = 7", "DELETE FROM sensor_data",
            "TRUNCATE buoy_data", "DROP TABLE sensor_data",
            "CREATE TABLE etl_private.forbidden (id integer)",
        ):
            with self.subTest(sql=sql):
                self.denied(sql)

    def test_data_api_roles_have_no_schema_or_table_access(self):
        for role in ("anon", "authenticated", "service_role"):
            self.as_role(role)
            for table in ("sensor_data", "buoy_data", "etl_checkpoint", "etl_rejections",
                          "external_sources", "external_points", "external_observations",
                          "external_runs", "external_checkpoints", "external_rejections"):
                with self.subTest(role=role, table=table):
                    self.denied(f"SELECT * FROM etl_private.{table}")
            with self.connection.cursor() as cursor:
                cursor.execute("RESET ROLE")
            self.connection.commit()

    def test_reapplying_migration_does_not_duplicate_or_lose_tables(self):
        with self.connection.cursor() as cursor:
            cursor.execute(self.migration)
            cursor.execute("SELECT count(*) FROM etl_private.sensor_data WHERE firebase_id = 'preserved'")
            self.assertEqual(cursor.fetchone()[0], 1)
        self.connection.commit()

    def test_conflicting_public_copy_aborts_without_deleting_data(self):
        with self.connection.cursor() as cursor:
            cursor.execute("CREATE TABLE public.sensor_data (marker text)")
            cursor.execute("INSERT INTO public.sensor_data VALUES ('keep')")
        self.connection.commit()
        try:
            with self.assertRaisesRegex(psycopg2.Error, "existe em public e etl_private"):
                with self.connection.cursor() as cursor:
                    cursor.execute(self.migration)
            self.connection.rollback()
            with self.connection.cursor() as cursor:
                cursor.execute("SELECT marker FROM public.sensor_data")
                self.assertEqual(cursor.fetchall(), [("keep",)])
                cursor.execute("SELECT count(*) FROM etl_private.sensor_data WHERE firebase_id = 'preserved'")
                self.assertEqual(cursor.fetchone()[0], 1)
        finally:
            # Limpa apenas a tabela criada por este teste no cluster descartável.
            self.connection.rollback()
            with self.connection.cursor() as cursor:
                cursor.execute("DROP TABLE public.sensor_data")
            self.connection.commit()

    def test_existing_login_role_is_not_silently_reused(self):
        with self.connection.cursor() as cursor:
            cursor.execute("ALTER ROLE ai_reader LOGIN")
        try:
            with self.assertRaisesRegex(psycopg2.Error, "atributos ou heranças incompatíveis"):
                with self.connection.cursor() as cursor:
                    cursor.execute(self.migration)
        finally:
            self.connection.rollback()
        with self.connection.cursor() as cursor:
            cursor.execute("SELECT rolcanlogin FROM pg_roles WHERE rolname = 'ai_reader'")
            self.assertFalse(cursor.fetchone()[0])
