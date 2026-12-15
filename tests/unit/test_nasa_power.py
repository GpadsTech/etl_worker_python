"""NASA POWER: leitura do JSON salvo e opções do comando, sem rede nem banco."""

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from app.connectors.contracts import ContractError, RawRecord
from app.connectors.memory import MemoryExternalStore
from app.connectors.nasa_power import NasaPowerFileConnector
from app.connectors.pipeline import ExternalPipeline
from app.operations.nasa_power import READ_QUERY, main, preview
from app.transformer.nasa_power import normalize_nasa_power


FIXTURE = Path("tests/fixtures/nasa_power_recife_20261101_20261107_utc.json")
# Resposta real (14/12/2026): 13 e 14/12 ainda não processados pela NASA, vêm como -999.
MISSING_FIXTURE = Path("tests/fixtures/nasa_power_recife_20261208_20261214_utc_missing.json")


class TestNasaPower(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

    def changed(self, edit, name="changed.json"):
        """Copia o arquivo da ETL-M1 com uma alteração, para simular outros casos."""
        response = json.loads(FIXTURE.read_text(encoding="utf-8"))
        edit(response)
        path = Path(self.directory.name) / name
        path.write_text(json.dumps(response), encoding="utf-8")
        return path

    def run_pipeline(self, path, store=None):
        store = store or MemoryExternalStore()
        run = ExternalPipeline(store).run(NasaPowerFileConnector(path), normalize_nasa_power)
        return store, store.runs[run]

    def observations(self, store):
        return {
            (row["observation"].observed_start.date().isoformat(), row["observation"].variable):
                row["observation"]
            for row in store.observations.values()
        }

    def test_one_row_per_day_and_variable_from_saved_file(self):
        store, run = self.run_pipeline(FIXTURE)
        self.assertEqual((run["records_seen"], run["inserted"], run["rejected"]), (14, 14, 0))
        rows = self.observations(store)
        self.assertEqual(len(rows), 14)
        temperature = rows[("2026-11-01", "air_temperature_2m_daily_mean")]
        self.assertEqual(temperature.value, 27.9)
        self.assertEqual(temperature.unit, "degC")
        self.assertEqual(temperature.time_reference, "interval_end")
        self.assertEqual(temperature.observed_start, datetime(2026, 11, 1, tzinfo=timezone.utc))
        self.assertEqual(temperature.observed_end, datetime(2026, 11, 2, tzinfo=timezone.utc))
        self.assertEqual(temperature.reference_time, temperature.observed_end)
        self.assertEqual(temperature.point.kind, "grid_cell")
        self.assertEqual((temperature.point.latitude, temperature.point.longitude),
                         (-8.059, -34.951))
        rain = rows[("2026-11-03", "precipitation_corrected")]
        self.assertEqual((rain.value, rain.unit), (1.9, "mm/day"))
        self.assertEqual(temperature.quality["sources"], ["MERRA2", "GEOSIT"])
        self.assertEqual(next(iter(store.sources)), "gov.nasa.power.daily")

    def test_raw_payload_keeps_provenance_of_the_file(self):
        store, _ = self.run_pipeline(FIXTURE)
        payload = next(iter(store.observations.values()))["raw_payload"]
        self.assertEqual(payload["provenance"]["time_standard"], "UTC")
        self.assertEqual(payload["provenance"]["api"]["version"], "v2.10.5")
        self.assertEqual(payload["point"]["elevation_m"], 67.48)
        self.assertEqual(len(payload["provenance"]["file_sha256"]), 64)

    def test_fill_value_is_rejected_never_stored_as_value(self):
        path = self.changed(lambda r: r["properties"]["parameter"]["T2M"].update({"20261103": -999.0}))
        store, run = self.run_pipeline(path)
        self.assertEqual((run["inserted"], run["rejected"]), (13, 1))
        rejection = next(iter(store.rejections.values()))
        self.assertEqual(rejection["reason_code"], "missing_nasa_power_value")
        self.assertEqual(rejection["raw"].record_key, "-8.059,-34.951:20261103:T2M")
        self.assertNotIn(-999.0, [row["observation"].value for row in store.observations.values()])

    def test_real_response_with_missing_days(self):
        store, run = self.run_pipeline(MISSING_FIXTURE)
        self.assertEqual((run["records_seen"], run["inserted"], run["rejected"]), (14, 10, 4))
        self.assertEqual(
            sorted(row["raw"].record_key for row in store.rejections.values()),
            [f"-8.059,-34.951:{day}:{name}"
             for day in ("20261213", "20261214") for name in ("PRECTOTCORR", "T2M")],
        )
        self.assertEqual({row["reason_code"] for row in store.rejections.values()},
                         {"missing_nasa_power_value"})
        rows = self.observations(store)
        self.assertEqual(rows[("2026-12-10", "precipitation_corrected")].value, 16.35)
        self.assertNotIn(-999.0, [obs.value for obs in rows.values()])
        # A prova bruta do dia ausente continua guardada na rejeição.
        rejection = next(iter(store.rejections.values()))
        self.assertEqual(rejection["raw"].payload["value"], -999.0)

    def test_zero_rain_is_a_valid_observation(self):
        def zero(response):
            response["properties"]["parameter"]["PRECTOTCORR"].update(
                {"20261102": 0.0, "20261104": 0})
        store, run = self.run_pipeline(self.changed(zero))
        self.assertEqual((run["inserted"], run["rejected"]), (14, 0))
        rows = self.observations(store)
        self.assertEqual(rows[("2026-11-02", "precipitation_corrected")].value, 0.0)
        self.assertEqual(rows[("2026-11-04", "precipitation_corrected")].value, 0.0)

    def test_invalid_values_are_rejected_with_reason(self):
        def edit(response):
            response["properties"]["parameter"]["PRECTOTCORR"].update(
                {"20261101": "0,5", "20261102": -1.0, "20261103": True})
        store, run = self.run_pipeline(self.changed(edit))
        self.assertEqual(run["rejected"], 3)
        self.assertEqual(
            sorted(row["reason_code"] for row in store.rejections.values()),
            ["malformed_nasa_power_value", "malformed_nasa_power_value",
             "negative_nasa_power_precipitation"],
        )

    def test_lst_unknown_unit_or_parameter_and_gaps_stop_the_reading(self):
        cases = [
            lambda r: r["header"].update(time_standard="LST"),
            lambda r: r["header"].pop("fill_value"),
            lambda r: r["parameters"]["T2M"].update(units="K"),
            lambda r: (r["parameters"].update(RH2M={"units": "%"}),
                       r["properties"]["parameter"].update(
                           RH2M=dict(r["properties"]["parameter"]["T2M"]))),
            lambda r: r["properties"]["parameter"]["T2M"].pop("20261105"),
            lambda r: r["properties"]["parameter"]["T2M"].update({"20261108": 27.0}),
            lambda r: r["geometry"].update(coordinates=[-34.951]),
        ]
        for number, edit in enumerate(cases):
            with self.subTest(case=number):
                with self.assertRaises(ContractError):
                    NasaPowerFileConnector(self.changed(edit, f"case{number}.json"))

    def test_nan_in_file_is_refused(self):
        path = Path(self.directory.name) / "nan.json"
        path.write_text(FIXTURE.read_text(encoding="utf-8").replace("27.9", "NaN"),
                        encoding="utf-8")
        with self.assertRaises(ContractError):
            NasaPowerFileConnector(path)

    def test_replay_does_not_duplicate_and_new_value_keeps_identity(self):
        store, _ = self.run_pipeline(FIXTURE)
        store.checkpoints.clear()
        _, run = self.run_pipeline(FIXTURE, store)
        self.assertEqual((run["inserted"], run["existing"]), (0, 14))
        self.assertEqual(len(store.observations), 14)
        revised = self.changed(lambda r: r["properties"]["parameter"]["T2M"].update({"20261101": 28.0}))
        key = "-8.059,-34.951:20261101:T2M"
        old = next(r for r in NasaPowerFileConnector(FIXTURE).records() if r.record_key == key)
        new = next(r for r in NasaPowerFileConnector(revised).records() if r.record_key == key)
        old_obs, new_obs = next(normalize_nasa_power(old)), next(normalize_nasa_power(new))
        self.assertEqual(old_obs.observation_key, new_obs.observation_key)
        self.assertNotEqual(old_obs.value, new_obs.value)

    def test_cursor_resumes_and_completed_file_is_skipped(self):
        connector = NasaPowerFileConnector(FIXTURE)
        pages = list(connector.pages(page_size=5))
        self.assertEqual([len(page.records) for page in pages], [5, 5, 4])
        rest = list(connector.pages(cursor=pages[0].cursor_after, page_size=5))
        self.assertEqual(sum(len(page.records) for page in rest), 9)
        self.assertEqual(list(connector.pages(cursor=pages[-1].cursor_after)), [])
        for cursor in ({"offset": 1}, dict(pages[0].cursor_after, version="other")):
            with self.assertRaises(ContractError):
                list(connector.pages(cursor=cursor))

    def test_unknown_unit_inside_record_is_rejected(self):
        raw = next(NasaPowerFileConnector(FIXTURE).pages()).records[0]
        with self.assertRaisesRegex(ValueError, "unknown_nasa_power_unit"):
            list(normalize_nasa_power(RawRecord(raw.record_key, None, dict(raw.payload, units="K"))))

    def test_preview_lists_rows_in_project_format(self):
        rows, rejections, summary = preview(FIXTURE)
        self.assertEqual(summary, {"records_seen": 14, "inserted": 14, "rejected": 0})
        self.assertEqual(rejections, [])
        self.assertEqual(rows[0], {
            "fonte": "NASA POWER", "source_key": "gov.nasa.power.daily",
            "ponto": "-8.059,-34.951", "data": "2026-11-01",
            "variavel": "air_temperature_2m_daily_mean", "unidade": "degC", "valor": 27.9,
        })
        self.assertEqual({row["data"] for row in rows},
                         {f"2026-11-0{day}" for day in range(1, 8)})

    def run_main(self, *argv):
        output = io.StringIO()
        with patch.object(sys, "argv", ["nasa_power", *argv]), redirect_stdout(output):
            main()
        return output.getvalue()

    def test_preview_never_opens_the_database(self):
        with patch("app.database.connection.DatabaseConnection") as database:
            text = self.run_main("--file", str(FIXTURE))
        database.assert_not_called()
        self.assertIn("nada gravado", text)

    def test_load_and_read_use_the_database_and_close_it(self):
        result = {"run_id": "r", "status": "succeeded", "file_sha256": "x", "records_seen": 14,
                  "inserted": 14, "existing": 0, "rejected": 0,
                  "totals": {"observations": 14, "rejections": 0}}
        with patch("app.database.connection.DatabaseConnection") as database, \
                patch("app.operations.nasa_power.load", return_value=result) as load:
            text = self.run_main("--file", str(FIXTURE), "--load")
        load.assert_called_once_with(str(FIXTURE), database.return_value)
        database.return_value.close.assert_called_once()
        self.assertIn("inseridos: 14", text)
        self.assertIn("Total NASA POWER no banco: 14", text)
        with patch("app.database.connection.DatabaseConnection") as database, \
                patch("app.operations.nasa_power.read_stored", return_value=[]) as read:
            self.run_main("--read", "--point", "-8.059,-34.951")
        read.assert_called_once_with(database.return_value, "-8.059,-34.951")
        database.return_value.close.assert_called_once()

    def test_invalid_option_combinations_are_refused(self):
        for argv in ([], ["--load"], ["--read", "--file", str(FIXTURE)],
                     ["--read", "--load"], ["--file", str(FIXTURE), "--point", "1,2"]):
            with self.subTest(argv=argv):
                with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                    self.run_main(*argv)

    def test_read_query_orders_by_date(self):
        query = " ".join(READ_QUERY.split())
        self.assertIn("ORDER BY o.observed_start, o.variable", query)
        self.assertIn("p.cell_id = %(point)s", query)


if __name__ == "__main__":
    unittest.main()
