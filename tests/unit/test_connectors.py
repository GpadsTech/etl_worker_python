"""Contrato T07 e exemplo offline, sem banco ou Firebase."""

from copy import deepcopy
import json
import os
import subprocess
import sys
import unittest

from app.connectors.contracts import Connector, ContractError, InvalidRecord, RawPage, RawRecord, cursor_token
from app.connectors.example import demonstrate, fixtures
from app.connectors.firebase import FirebaseConnector
from app.connectors.memory import MemoryExternalStore
from app.connectors.offline import OfflineConnector
from app.operations.rehearse import Query
from app.transformer.external import normalize_external
from tests.connector_scenarios import ExternalScenarios
from tests.unit.test_pagination import key


class TestExternalMemory(ExternalScenarios, unittest.TestCase):
    def setUp(self):
        self.store = MemoryExternalStore()

    def counts(self):
        return {name: len(getattr(self.store, name)) for name in
                ("sources", "points", "observations", "runs", "checkpoints", "rejections")}

    def run_state(self, run_id):
        return self.store.runs[run_id]

    def observations(self):
        result = []
        for row in self.store.observations.values():
            observation = row["observation"]
            result.append({
                "source_key": row["source_key"], "observation_key": observation.observation_key,
                "original_id": observation.original_id, "value": observation.value,
                "unit": observation.unit, "quality": observation.quality,
                "point_kind": observation.point.kind,
                "point_original_id": observation.point.original_id,
                "connector_version": row["connector_version"],
                "raw_payload": row["raw_payload"],
            })
        return result

    def rejections(self):
        return [{"record_key": row["raw"].record_key, "payload": row["raw"].payload}
                for row in self.store.rejections.values()]


class TestConnectorContract(unittest.TestCase):
    def test_offline_example_has_two_sources_and_no_firebase_id(self):
        summary, store = demonstrate()
        self.assertEqual(summary["sources"], 2)
        self.assertEqual(summary["points"], 3)
        self.assertEqual(summary["observations"], 4)
        self.assertEqual(summary["rejections"], 1)
        self.assertEqual(summary["same_original_id_across_sources"], 2)
        self.assertEqual(summary["replay_inserted"], 0)
        self.assertEqual(summary["replay_existing"], 1)
        self.assertFalse(summary["firebase_id_required"])
        self.assertTrue(all(not hasattr(row["observation"], "firebase_id")
                            for row in store.observations.values()))

    def test_example_does_not_even_load_environment_configuration(self):
        environment = dict(os.environ, ETL_ENV_FILE="/nonexistent/t07-offline.env")
        result = subprocess.run([sys.executable, "-m", "app.connectors.example"],
                                env=environment, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["observations"], 4)

    def test_firebase_and_offline_implement_same_acquisition_protocol(self):
        first, _ = fixtures()
        self.assertIsInstance(first, Connector)
        reference = Query({key(n): {"n": n} for n in range(1, 6)})
        connector = FirebaseConnector(reference, "sensores", "EST")
        self.assertIsInstance(connector, Connector)
        pages = list(connector.pages(cursor=None, page_size=2))
        self.assertEqual([len(page.records) for page in pages], [2, 2, 1])
        self.assertEqual(pages[-1].cursor_after, {"last_key": key(5)})
        self.assertEqual(pages[0].records[0].original_id, key(1))
        resumed = list(connector.pages(cursor=pages[0].cursor_after, page_size=2))
        self.assertEqual([raw.original_id for page in resumed for raw in page.records],
                         [key(n) for n in range(3, 6)])

    def test_bad_cursors_and_non_json_are_refused(self):
        for value in (None, [], {"token": float("nan")}, {1: "not a string key"}):
            with self.assertRaises(ContractError):
                cursor_token(value)
        first, _ = fixtures()
        for cursor in ({"offset": -1}, {"offset": True}, {"offset": 999}, {"last_key": "firebase"}):
            with self.assertRaises(ContractError):
                list(first.pages(cursor=cursor, page_size=2))

    def test_required_units_and_explicit_timezones_without_silent_assumptions(self):
        first, _ = fixtures()
        raw = first.records[0]
        for field, value in (("unit", None), ("observed_start", "2026-01-01T00:00:00"),
                             ("value", True), ("value", "NaN"), ("value", 10 ** 400),
                             ("time_reference", "unknown")):
            payload = dict(raw.payload)
            payload[field] = value
            with self.subTest(field=field), self.assertRaises(InvalidRecord):
                list(normalize_external(RawRecord(raw.record_key, raw.original_id, payload)))

    def test_same_instant_different_timezone_has_same_identity(self):
        first, _ = fixtures()
        raw = first.records[0]
        original = next(normalize_external(raw))
        shifted = dict(raw.payload, observed_start="2025-12-31T21:00:00-03:00",
                       observed_end="2025-12-31T21:00:00-03:00",
                       reference_time="2025-12-31T21:00:00-03:00")
        other = next(normalize_external(RawRecord(raw.record_key, raw.original_id, shifted)))
        self.assertEqual(original.observation_key, other.observation_key)

    def test_variable_reference_and_dimensions_participate_in_identity(self):
        first, _ = fixtures()
        raw = first.records[0]
        original = next(normalize_external(raw)).observation_key
        for changes in ({"variable": "outra"}, {"dimensions": {"height": 10}},
                        {"time_reference": "issue_time", "reference_time": "2025-12-31T00:00:00Z"}):
            changed = next(normalize_external(RawRecord(raw.record_key, raw.original_id,
                                                        dict(raw.payload, **changes))))
            self.assertNotEqual(changed.observation_key, original)

    def test_point_kind_and_grid_cell_cannot_be_confused_with_station(self):
        from app.connectors.observations import ObservationPoint
        station = ObservationPoint("station", "001")
        grid = ObservationPoint("grid_cell", "001", grid_id="grid", cell_id="0001")
        self.assertNotEqual(station.point_key, grid.point_key)
        with self.assertRaises(InvalidRecord):
            ObservationPoint("grid_cell", "001")
        with self.assertRaises(InvalidRecord):
            ObservationPoint("station", "001", grid_id="invented")

    def test_transformer_does_not_mutate_source_payload(self):
        first, _ = fixtures()
        raw = first.records[0]
        before = deepcopy(raw.payload)
        list(normalize_external(raw))
        self.assertEqual(raw.payload, before)

    def test_native_quality_flag_is_preserved_without_inventing_classification(self):
        first, _ = fixtures()
        raw = first.records[0]
        for flag in ("F", 0, ["A", "B"]):
            observation = next(normalize_external(
                RawRecord(raw.record_key, raw.original_id, dict(raw.payload, quality=flag)),
            ))
            self.assertEqual(observation.quality, {"source_code": flag})
