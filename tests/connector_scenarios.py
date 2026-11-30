"""Mesmo contrato exercitado em memória e em SQL TEMP real."""

from dataclasses import replace
from unittest.mock import patch

from app.connectors.contracts import ContractError, RawPage, RawRecord
from app.connectors.example import fixtures
from app.connectors.offline import OfflineConnector
from app.connectors.pipeline import ExternalPipeline
from app.transformer.external import normalize_external


class ExternalScenarios:
    def pipeline(self):
        return ExternalPipeline(self.store, page_size=2)

    def test_two_sources_with_same_observation_key_do_not_collide(self):
        first, second = fixtures()
        self.pipeline().run(first, normalize_external)
        self.pipeline().run(second, normalize_external)
        matching = [row for row in self.observations()
                    if row["original_id"] == "123" and row["point_kind"] == "station"]
        self.assertEqual(len(matching), 2)
        self.assertEqual(len({row["observation_key"] for row in matching}), 1)
        self.assertEqual({row["source_key"] for row in matching},
                         {"example.source-a", "example.source-b"})
        self.assertEqual({row["value"] for row in matching}, {23.5, 24.5})
        self.assertEqual(self.counts()["observations"], 4)
        self.assertEqual(self.counts()["rejections"], 1)

    def test_one_native_record_can_have_multiple_variables_without_collision(self):
        from app.connectors.observations import observation_key
        first, _ = fixtures()
        connector = OfflineConnector(first.metadata, first.records[:1])

        def transform(raw):
            original = next(normalize_external(raw))
            yield original
            yield replace(
                original, variable="umidade", unit="percent", value=80,
                observation_key=observation_key(
                    raw.record_key, original.point, "umidade", original.observed_start,
                    original.observed_end, original.time_reference, original.reference_time,
                ),
            )

        run_id = self.pipeline().run(connector, transform)
        self.assertEqual(self.run_state(run_id)["records_seen"], 1)
        self.assertEqual(self.run_state(run_id)["inserted"], 2)
        self.assertEqual(self.counts()["observations"], 2)
        self.assertEqual({row["original_id"] for row in self.observations()}, {"123"})

    def test_absent_native_observation_id_is_not_replaced_by_firebase_id(self):
        first, _ = fixtures()
        raw = RawRecord("station:001:temperature:2026-01-01T00:00Z", None, first.records[0].payload)
        connector = OfflineConnector(first.metadata, [raw])
        self.pipeline().run(connector, normalize_external)
        self.assertEqual(self.counts()["observations"], 1)
        self.assertIsNone(self.observations()[0]["original_id"])

    def test_raw_proof_is_preserved_even_if_transformer_mutates_its_copy(self):
        first, _ = fixtures()
        connector = OfflineConnector(first.metadata, first.records[:1])

        def transform(raw):
            observations = list(normalize_external(raw))
            raw.payload["value"] = "modified"
            return observations

        self.pipeline().run(connector, transform)
        self.assertEqual(self.observations()[0]["raw_payload"]["value"], 23.5)
        self.assertEqual(first.records[0].payload["value"], 23.5)

    def test_empty_page_can_confirm_a_new_provider_cursor_without_fake_observations(self):
        first, _ = fixtures()

        class Empty:
            metadata = first.metadata

            def pages(self, **kwargs):
                yield RawPage((), {"token": "empty-provider-page"})

        run_id = self.pipeline().run(Empty(), normalize_external)
        self.assertEqual(self.run_state(run_id)["records_seen"], 0)
        self.assertEqual(self.counts()["observations"], 0)
        self.assertEqual(self.store.checkpoint(first.metadata), {"token": "empty-provider-page"})

    def test_replay_and_connector_upgrade_preserve_first_value(self):
        first, _ = fixtures()
        self.pipeline().run(first, normalize_external)
        raw = first.records[0]
        payload = dict(raw.payload, value=99, unit="different-unit")
        replay = OfflineConnector(
            replace(first.metadata, stream_key="replay", connector_version="offline-v2"),
            [RawRecord(raw.record_key, raw.original_id, payload)],
        )
        run_id = self.pipeline().run(replay, normalize_external)
        self.assertEqual(self.run_state(run_id)["inserted"], 0)
        self.assertEqual(self.run_state(run_id)["existing"], 1)
        row = next(row for row in self.observations() if row["original_id"] == "123")
        self.assertEqual(row["value"], 23.5)
        self.assertEqual(row["unit"], "degC")
        self.assertEqual(row["connector_version"], "offline-v1")
        self.assertEqual(self.run_state(run_id)["connector_version"], "offline-v2")

    def test_resume_at_end_does_not_reprocess_rejections(self):
        first, _ = fixtures()
        self.pipeline().run(first, normalize_external)
        run_id = self.pipeline().run(first, normalize_external)
        self.assertEqual(self.store.checkpoint(first.metadata), {"offset": 3})
        self.assertEqual(self.run_state(run_id)["records_seen"], 0)
        self.assertEqual(self.run_state(run_id)["status"], "succeeded")
        self.assertEqual(self.counts()["observations"], 2)
        self.assertEqual(self.counts()["rejections"], 1)

    def test_station_and_grid_original_ids_and_quality_are_preserved(self):
        first, second = fixtures()
        self.pipeline().run(first, normalize_external)
        self.pipeline().run(second, normalize_external)
        rows = self.observations()
        self.assertEqual({row["point_original_id"] for row in rows}, {"001"})
        self.assertEqual({row["point_kind"] for row in rows}, {"station", "grid_cell"})
        grid = next(row for row in rows if row["point_kind"] == "grid_cell")
        self.assertEqual(grid["unit"], "K")
        self.assertEqual(grid["quality"], {"source_code": "demo"})
        station = next(row for row in rows if row["point_kind"] == "station")
        self.assertEqual(station["quality"], {"status": "unknown"})

    def test_non_object_payloads_remain_durable_rejections(self):
        first, _ = fixtures()
        payloads = (None, True, [], "not-an-object")
        connector = OfflineConnector(first.metadata, [
            RawRecord(str(index), str(index), payload) for index, payload in enumerate(payloads)
        ])
        run_id = self.pipeline().run(connector, normalize_external)
        self.assertEqual(self.run_state(run_id)["rejected"], 4)
        self.assertEqual(self.counts()["observations"], 0)
        rows = {row["record_key"]: row["payload"] for row in self.rejections()}
        self.assertEqual(rows, {str(index): value for index, value in enumerate(payloads)})
        self.assertEqual(self.store.checkpoint(first.metadata), {"offset": 4})

    def test_acquisition_failure_keeps_previous_page_and_restart_finishes(self):
        first, _ = fixtures()

        class Interrupted:
            metadata = first.metadata

            def pages(self, **kwargs):
                yield next(first.pages(**kwargs))
                raise RuntimeError("controlled acquisition failure")

        with self.assertRaises(RuntimeError):
            self.pipeline().run(Interrupted(), normalize_external)
        self.assertEqual(self.store.checkpoint(first.metadata), {"offset": 2})
        self.assertEqual(self.counts()["observations"], 1)
        run_id = self.pipeline().run(first, normalize_external)
        self.assertEqual(self.run_state(run_id)["inserted"], 1)
        self.assertEqual(self.counts()["observations"], 2)
        self.assertEqual(self.counts()["rejections"], 1)

    def test_repeated_cursor_stops_instead_of_looping(self):
        first, _ = fixtures()

        class Repeated:
            metadata = first.metadata

            def pages(self, **kwargs):
                page = next(first.pages(**kwargs))
                yield page
                yield page

        with self.assertRaises(ContractError):
            self.pipeline().run(Repeated(), normalize_external)
        self.assertEqual(self.store.checkpoint(first.metadata), {"offset": 2})
        self.assertEqual(self.counts()["observations"], 1)

    def test_transform_programming_error_is_not_disguised_as_bad_data(self):
        first, _ = fixtures()
        with self.assertRaises(RuntimeError):
            self.pipeline().run(first, lambda raw: (_ for _ in ()).throw(RuntimeError("bug")))
        self.assertIsNone(self.store.checkpoint(first.metadata))
        self.assertEqual(self.counts()["observations"], 0)
        self.assertEqual(self.counts()["rejections"], 0)

    def test_failed_page_save_never_advances_then_retry_is_safe(self):
        first, _ = fixtures()
        with patch.object(self.store, "save_page", side_effect=RuntimeError("controlled failure")):
            with self.assertRaises(RuntimeError):
                self.pipeline().run(first, normalize_external)
        self.assertIsNone(self.store.checkpoint(first.metadata))
        self.assertEqual(self.counts()["observations"], 0)
        self.pipeline().run(first, normalize_external)
        self.assertEqual(self.counts()["observations"], 2)

    def test_duplicate_record_keys_in_page_do_not_silently_overwrite(self):
        first, _ = fixtures()
        duplicate = OfflineConnector(first.metadata, [first.records[0], first.records[0]])
        with self.assertRaises(ContractError):
            self.pipeline().run(duplicate, normalize_external)
        self.assertEqual(self.counts()["observations"], 0)
        self.assertIsNone(self.store.checkpoint(first.metadata))
