"""NASA POWER no SQL com tabelas temporárias; nada permanente é gravado."""

from contextlib import redirect_stderr
import io
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

from app.connectors.nasa_power_download import NasaPowerUnavailable
from app.operations.nasa_power import load, main, read_stored
from tests.integration.gate import integration_test
from tests.integration.temporary_database import TemporaryDatabaseTestCase
from tests.unit.test_nasa_power import FIXTURE, MISSING_FIXTURE


@integration_test
class TestNasaPowerSQL(TemporaryDatabaseTestCase):
    def setUp(self):
        super().setUp()
        ddl = Path("app/sql/migrations/006_external_connectors.sql").read_text(
            encoding="utf-8").split("-- Access policy:")[0]
        ddl = ddl.replace("CREATE TABLE IF NOT EXISTS etl_private.", "CREATE TEMP TABLE ")
        with self.database.connect().cursor() as cursor:
            cursor.execute(ddl.replace("etl_private.", "pg_temp."))
        self.database.commit()
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

    def new_capture(self):
        """Mesmo ponto e datas, outro arquivo (outro hash), como uma consulta nova à API."""
        response = json.loads(FIXTURE.read_text(encoding="utf-8"))
        response["times"] = {"data": 0.5, "process": 0.02}
        path = Path(self.directory.name) / "new_capture.json"
        path.write_text(json.dumps(response), encoding="utf-8")
        return path

    def test_first_load_then_repeats_keep_the_same_rows(self):
        first = load(FIXTURE, self.database)
        self.assertEqual((first["status"], first["records_seen"], first["inserted"],
                          first["existing"], first["rejected"]), ("succeeded", 14, 14, 0, 0))
        self.assertEqual(first["totals"], {"observations": 14, "rejections": 0})

        # Mesmo arquivo: o checkpoint já o marca como concluído; nada é relido.
        same = load(FIXTURE, self.database)
        self.assertEqual((same["records_seen"], same["inserted"]), (0, 0))
        self.assertEqual(same["totals"]["observations"], 14)

        # Nova captura do mesmo ponto e datas: relê tudo, a chave única impede cópias.
        again = load(self.new_capture(), self.database)
        self.assertNotEqual(again["file_sha256"], first["file_sha256"])
        self.assertEqual((again["records_seen"], again["inserted"], again["existing"]),
                         (14, 0, 14))
        self.assertEqual(again["totals"]["observations"], 14)

    def test_reading_follows_date_order(self):
        load(FIXTURE, self.database)
        rows = read_stored(self.database, "-8.059,-34.951")
        self.assertEqual(len(rows), 14)
        self.assertEqual([row["data"] for row in rows],
                         sorted(row["data"] for row in rows))
        self.assertEqual(rows[0]["data"], "2026-11-01")
        self.assertEqual(rows[-1]["data"], "2026-11-07")
        first = {row["variavel"]: row["valor"] for row in rows if row["data"] == "2026-11-01"}
        self.assertEqual(first["air_temperature_2m_daily_mean"], 27.9)
        rain = [row["valor"] for row in rows
                if row["data"] == "2026-11-03" and row["variavel"] == "precipitation_corrected"]
        self.assertEqual(rain, [1.9])
        self.assertEqual(read_stored(self.database, "0.000,0.000"), [])

    def test_failed_nasa_query_keeps_saved_rows_readable(self):
        load(FIXTURE, self.database)
        failing = NasaPowerUnavailable("NASA POWER indisponível agora (HTTP 503, 3 tentativa(s)).")
        with patch("app.operations.nasa_power.NasaPowerDownloader") as downloader, \
                patch.object(sys, "argv", ["nasa_power", "--fetch", "--latitude", "-8.059",
                                           "--longitude", "-34.951", "--start", "20261101",
                                           "--end", "20261107", "--load"]), \
                redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
            downloader.return_value.fetch.side_effect = failing
            main()
        self.assertIn("NASA POWER indisponível agora", err.getvalue())
        rows = read_stored(self.database, "-8.059,-34.951")
        self.assertEqual(len(rows), 14)
        self.assertEqual((rows[0]["data"], rows[-1]["data"]), ("2026-11-01", "2026-11-07"))

    def test_missing_days_go_to_rejections_once(self):
        result = load(MISSING_FIXTURE, self.database)
        self.assertEqual((result["inserted"], result["rejected"]), (10, 4))
        with self.database.connect().cursor() as cursor:
            cursor.execute("DELETE FROM external_checkpoints")
        self.database.commit()
        load(MISSING_FIXTURE, self.database)
        self.assertEqual(result["totals"], {"observations": 10, "rejections": 4})
        with self.database.connect().cursor() as cursor:
            cursor.execute("SELECT count(*) FROM external_rejections")
            self.assertEqual(cursor.fetchone()[0], 4)
            cursor.execute("SELECT count(*) FROM external_observations")
            self.assertEqual(cursor.fetchone()[0], 10)
        self.database.rollback()
