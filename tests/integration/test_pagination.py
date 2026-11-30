"""Falhas controladas; commits/checkpoints reais, apenas tabelas TEMP."""

from unittest.mock import Mock, patch

from app.worker.etl_worker import ETLWorker
from tests.pagination_scenarios import PaginationScenarios
from tests.integration.temporary_database import TemporaryDatabaseTestCase
from tests.integration.gate import integration_test


@integration_test
class TestSQLPagination(PaginationScenarios, TemporaryDatabaseTestCase):
    def new_worker(self):
        with patch("app.worker.etl_worker.DatabaseConnection", return_value=self.database), \
                patch("app.worker.etl_worker.FirebaseClient"):
            worker = ETLWorker()
        worker.logger = Mock()
        return worker

    def count(self):
        with self.database.connect().cursor() as cursor:
            cursor.execute("SELECT count(*) FROM pg_temp.sensor_data")
            return cursor.fetchone()[0]

    def test_invalid_sql_record_in_middle_group_preserves_the_rest(self):
        from tests.unit.test_pagination import key
        worker = self.prepare_source()
        worker.page_size = 5
        worker.db_batch_size = 2
        worker.sensor_repository.batch_size = 2
        with self.database.connect().cursor() as cursor:
            cursor.execute("ALTER TABLE pg_temp.sensor_data ADD CHECK (temperatura <> 3)")
        self.database.commit()
        self.assertEqual(worker.process_sensors(), (5, 4, 0, 1))
        self.assertEqual(self.count(), 4)
        rejected = worker.rejections.pending()
        self.assertEqual([row.firebase_id for row in rejected], [key(3)])
        self.assertEqual(worker.checkpoints.get("sensores", "EST"), key(5))
