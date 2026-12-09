"""T08 com tabelas temporárias; sem alterar medições permanentes."""

from pathlib import Path
import tempfile
from unittest.mock import patch

from app.connectors.inmet import InmetConnector
from app.connectors.pipeline import ExternalPipeline
from app.repository.inmet_repository import InmetSqlStore, SourceRevisionRequired, RevisionPersistenceError
from app.transformer.inmet import normalize_inmet
from tests.integration.gate import integration_test
from tests.integration.temporary_database import TemporaryDatabaseTestCase
from tests.unit.test_inmet import FIXTURE, make_archive


@integration_test
class TestInmetSQL(TemporaryDatabaseTestCase):
    def setUp(self):
        super().setUp()
        with self.database.connect().cursor() as cursor:
            for filename, delimiter in [("006_external_connectors.sql", "-- Access policy:"),
                                        ("007_inmet_revisions.sql", "REVOKE ALL")]:
                ddl = Path("app/sql/migrations", filename).read_text(encoding="utf-8").split(delimiter)[0]
                ddl = ddl.replace("CREATE TABLE IF NOT EXISTS etl_private.", "CREATE TEMP TABLE ")
                cursor.execute(ddl.replace("etl_private.", "pg_temp."))
        self.database.commit()
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = InmetSqlStore(self.database, batch_size=2)
        self.pipeline = ExternalPipeline(self.store, page_size=2)
        self.initial = self.connector("initial.zip", FIXTURE.read_text(encoding="utf-8"))
        self.changed = self.connector("changed.zip", FIXTURE.read_text(encoding="utf-8").replace("20,8", "21,8"))

    def connector(self, name, content):
        artifact = make_archive(Path(self.directory.name) / name, content)
        return InmetConnector(artifact, ["A001"], "2025-01-01", "2025-01-31")

    def state(self):
        with self.database.connect().cursor() as cursor:
            cursor.execute("SELECT value FROM external_observations")
            values = [r[0] for r in cursor.fetchall()]
            cursor.execute("SELECT count(*) FROM external_observation_revisions")
            revisions = cursor.fetchone()[0]
        self.database.rollback()
        return values, revisions

    def test_repeat_and_forced_replay_keep_one_observation(self):
        self.pipeline.run(self.initial, normalize_inmet)
        self.pipeline.run(self.initial, normalize_inmet)
        with self.database.connect().cursor() as cursor:
            cursor.execute("DELETE FROM external_checkpoints")
        self.database.commit()
        self.pipeline.run(self.initial, normalize_inmet)
        self.assertEqual(self.state(), ([20.8], 0))

    def test_changed_archive_refused_then_explicitly_audited(self):
        self.pipeline.run(self.initial, normalize_inmet)
        checkpoint = self.store.checkpoint(self.initial.metadata)
        with self.assertRaises(SourceRevisionRequired):
            self.pipeline.run(self.changed, normalize_inmet)
        self.assertEqual(self.state(), ([20.8], 0))
        self.assertEqual(self.store.checkpoint(self.initial.metadata), checkpoint)
        self.store.allow_revision = True
        self.pipeline.run(self.changed, normalize_inmet)
        self.assertEqual(self.state(), ([21.8], 1))
        with self.database.connect().cursor() as cursor:
            cursor.execute("SELECT before_row->>'value',after_row->>'value' FROM external_observation_revisions")
            self.assertEqual(cursor.fetchone(), ("20.8", "21.8"))
        self.database.rollback()

    def test_same_hash_mismatch_refused_even_with_authorization(self):
        self.pipeline.run(self.initial, normalize_inmet)
        self.store.allow_revision = True
        with self.database.connect().cursor() as cursor:
            cursor.execute("DELETE FROM external_checkpoints")
        self.database.commit()
        from dataclasses import replace

        def wrong_transform(raw):
            for obs in normalize_inmet(raw):
                yield replace(obs, value=99)

        with self.assertRaises(SourceRevisionRequired):
            self.pipeline.run(self.initial, wrong_transform)
        self.assertEqual(self.state(), ([20.8], 0))

    def test_audit_constraint_failure_rolls_back_page(self):
        self.pipeline.run(self.initial, normalize_inmet)
        self.store.allow_revision = True
        with self.database.connect().cursor() as cursor:
            cursor.execute("ALTER TABLE external_observation_revisions ADD CHECK (reason='never')")
        self.database.commit()
        with self.assertRaises(RevisionPersistenceError):
            self.pipeline.run(self.changed, normalize_inmet)
        self.assertEqual(self.state(), ([20.8], 0))

    def test_checkpoint_failure_rolls_back_revision_and_audit(self):
        self.pipeline.run(self.initial, normalize_inmet)
        self.store.allow_revision = True
        with patch.object(self.store, "_write_checkpoint", side_effect=RuntimeError("controlled")):
            with self.assertRaises(RuntimeError):
                self.pipeline.run(self.changed, normalize_inmet)
        self.assertEqual(self.state(), ([20.8], 0))
