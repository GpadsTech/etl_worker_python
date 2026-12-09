from datetime import datetime, timezone
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
import urllib.error
import zipfile

from app.connectors.contracts import ContractError, RawRecord
from app.connectors.inmet import InmetConnector, read_station
from app.connectors.inmet_download import (
    InmetArtifact, InmetDownloadCache, exclusive_file_lock, file_hash, official_url,
)
from app.connectors.memory import MemoryExternalStore
from app.connectors.pipeline import ExternalPipeline
from app.transformer.inmet import normalize_inmet


FIXTURE = Path("tests/fixtures/inmet_a001_reduced.csv")
MEMBER = "2025/INMET_CO_DF_A001_BRASILIA_01-01-2025_A_31-12-2025.CSV"


def make_archive(path, fixture=None):
    content = FIXTURE.read_text(encoding="utf-8") if fixture is None else fixture
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zipped:
        zipped.writestr(MEMBER, content.encode("latin-1"))
    return InmetArtifact(path, {
        "year": 2025, "sha256": file_hash(path), "url": official_url(2025),
        "downloaded_at": "2026-11-30T00:00:00+00:00", "bytes": path.stat().st_size,
    }, "fixture")


class TestInmet(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.artifact = make_archive(Path(self.directory.name) / "test.zip")
        self.connector = InmetConnector(self.artifact, ["A001"], "2025-01-01", "2025-01-31")

    def test_real_layout_and_reduced_valid_missing_malformed(self):
        meta, _ = read_station(self.artifact.path, "A001")
        self.assertEqual(meta["encoding"], "latin-1")
        store = MemoryExternalStore()
        run = ExternalPipeline(store).run(self.connector, normalize_inmet)
        self.assertEqual(store.runs[run]["inserted"], 1)
        self.assertEqual(store.runs[run]["rejected"], 2)
        row = next(iter(store.observations.values()))
        self.assertEqual(row["observation"].value, 20.8)
        self.assertEqual(row["observation"].unit, "degC")
        self.assertEqual(row["observation"].reference_time,
                         datetime(2025, 1, 1, tzinfo=timezone.utc))
        self.assertEqual(row["raw_payload"]["provenance"]["archive_sha256"], self.artifact.sha256)
        self.assertEqual({r["reason_code"] for r in store.rejections.values()},
                         {"missing_inmet_reading", "malformed_inmet_reading"})

    def test_repeat_skips_csv_and_replay_does_not_duplicate(self):
        store = MemoryExternalStore()
        pipeline = ExternalPipeline(store, page_size=2)
        pipeline.run(self.connector, normalize_inmet)
        from unittest.mock import patch
        with patch("app.connectors.inmet.read_station", side_effect=AssertionError("reprocessed")):
            run = pipeline.run(self.connector, normalize_inmet)
        self.assertEqual(store.runs[run]["records_seen"], 0)
        store.checkpoints.clear()
        run = pipeline.run(self.connector, normalize_inmet)
        self.assertEqual(store.runs[run]["existing"], 1)
        self.assertEqual(len(store.observations), 1)

    def test_resume_new_archive_and_stable_identity(self):
        first = list(self.connector.pages(cursor=None, page_size=2))
        self.assertEqual(len(list(self.connector.pages(cursor=first[0].cursor_after, page_size=2))), 1)
        artifact = make_archive(Path(self.directory.name) / "new.zip",
                                FIXTURE.read_text(encoding="utf-8").replace("20,8", "21,8"))
        other = InmetConnector(artifact, ["A001"], "2025-01-01", "2025-01-31")
        new = list(other.pages(cursor=first[-1].cursor_after, page_size=2))
        old_obs = next(normalize_inmet(first[0].records[0]))
        new_obs = next(normalize_inmet(new[0].records[0]))
        self.assertEqual(old_obs.observation_key, new_obs.observation_key)
        self.assertNotEqual(old_obs.value, new_obs.value)

    def test_scope_station_and_window_limits(self):
        for stations, start, end in [
            ([], "2025-01-01", "2025-01-31"),
            (["A001"] * 2, "2025-01-01", "2025-01-31"),
            (["A001", "A002", "A003", "A004"], "2025-01-01", "2025-01-31"),
            (["A001"], "2025-01-01", "2025-01-30"),
            (["A001"], "2025-01-01", "2025-04-02"),
        ]:
            with self.assertRaises(ValueError):
                InmetConnector(self.artifact, stations, start, end)
        other = InmetConnector(self.artifact, ["A001"], "2025-01-02", "2025-02-01")
        self.assertNotEqual(self.connector.metadata.stream_key, other.metadata.stream_key)

    def test_unknown_unit_time_header_and_missing_station_refused(self):
        artifact = make_archive(Path(self.directory.name) / "unknown.zip",
                                FIXTURE.read_text(encoding="utf-8").replace("(°C)", "(K)"))
        with self.assertRaises(ContractError):
            read_station(artifact.path, "A001")
        with self.assertRaises(ContractError):
            read_station(self.artifact.path, "A002")

    def test_bad_hour_row_and_cursor(self):
        raw = next(self.connector.pages(cursor=None)).records[0]
        for field, value, code in [("hour", "2400 UTC", "malformed_inmet_hour"),
                                   ("reading", None, "malformed_inmet_row")]:
            with self.assertRaisesRegex(ValueError, code):
                list(normalize_inmet(RawRecord(raw.record_key, None, dict(raw.payload, **{field: value}))))
        with self.assertRaises(ContractError):
            list(self.connector.pages(cursor={"offset": -1}))

    def test_outside_window_duplicate_and_invalid_dates(self):
        content = FIXTURE.read_text(encoding="utf-8") + "2025/02/01;0000 UTC;22;\n"
        artifact = make_archive(Path(self.directory.name) / "outside.zip", content)
        connector = InmetConnector(artifact, ["A001"], "2025-01-01", "2025-01-31")
        self.assertEqual(sum(len(p.records) for p in connector.pages(cursor=None)), 3)
        for changed in [
            FIXTURE.read_text(encoding="utf-8") + "2025/01/01;0000 UTC;22;\n",
            FIXTURE.read_text(encoding="utf-8").replace("2025/01/01", "data-invalida", 1),
        ]:
            artifact = make_archive(Path(self.directory.name) / "bad.zip", changed)
            with self.assertRaises(ContractError):
                list(InmetConnector(artifact, ["A001"], "2025-01-01", "2025-01-31").pages(cursor=None))

    def test_oversized_or_ambiguous_members_refused(self):
        from unittest.mock import patch
        with patch("app.connectors.inmet.MAX_MEMBER", 10):
            with self.assertRaises(ContractError):
                read_station(self.artifact.path, "A001")
        with zipfile.ZipFile(self.artifact.path, "a") as zipped:
            zipped.writestr("other_A001_duplicate.CSV", FIXTURE.read_text(encoding="utf-8").encode("latin-1"))
        with self.assertRaises(ContractError):
            read_station(self.artifact.path, "A001")


class Response(io.BytesIO):
    status = 200

    def __init__(self, data, **headers):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data)), "ETag": '"fixture"', **headers}

    def geturl(self):
        return official_url(2025)


class TestInmetDownload(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        path = Path(self.directory.name)
        self.artifact = make_archive(path / "source.zip")
        self.data = self.artifact.path.read_bytes()
        self.opener = Mock()
        self.opener.open.side_effect = lambda *a, **kw: Response(self.data)
        self.cache = InmetDownloadCache(path / "cache", opener=self.opener, attempts=1)

    def test_download_cache_refresh_304_and_same_content(self):
        first = self.cache.obtain(2025)
        self.assertEqual(first.cache_status, "downloaded_new")
        self.assertEqual(self.cache.obtain(2025).cache_status, "cache_hit_unchecked")
        self.assertEqual(self.opener.open.call_count, 1)
        self.assertEqual(self.cache.obtain(2025, refresh=True).cache_status, "downloaded_same")
        self.opener.open.side_effect = urllib.error.HTTPError(official_url(2025), 304, "", {}, None)
        refreshed = self.cache.obtain(2025, refresh=True)
        self.assertEqual(refreshed.cache_status, "not_modified")
        self.assertEqual(refreshed.manifest["downloaded_at"], first.manifest["downloaded_at"])
        request = self.opener.open.call_args[0][0]
        self.assertEqual(request.get_header("If-none-match"), '"fixture"')

    def test_corrupt_cache_refused_without_network(self):
        artifact = self.cache.obtain(2025)
        artifact.path.write_bytes(b"corrupt")
        with self.assertRaises(ValueError):
            self.cache.obtain(2025)
        self.assertEqual(self.opener.open.call_count, 1)

    def test_limit_bad_zip_partial_and_failure_preserve_old_cache(self):
        first = self.cache.obtain(2025)
        for response in [Response(b"not zip"), Response(self.data, **{"Content-Length": "1"}),
                         Response(self.data, **{"Content-Length": str(10**9)})]:
            self.opener.open.side_effect = None
            self.opener.open.return_value = response
            with self.assertRaises(ValueError):
                self.cache.obtain(2025, refresh=True)
            self.assertEqual(self.cache.obtain(2025).sha256, first.sha256)
        self.opener.open.side_effect = TimeoutError()
        with self.assertRaises(ConnectionError):
            self.cache.obtain(2025, refresh=True)
        self.assertFalse(list(first.path.parent.glob("*.part")))

    def test_redirect_and_year_constraints(self):
        from app.connectors.inmet_download import OfficialRedirect
        for url in ["http://portal.inmet.gov.br/file.zip", "https://evil.example/file.zip"]:
            with self.assertRaises(ValueError):
                OfficialRedirect().redirect_request(None, None, 302, "", {}, url)
        for year in [True, 1999, 9999, "2025"]:
            with self.assertRaises(ValueError):
                official_url(year)

    def test_new_version_preserves_old_object_and_concurrent_lock_refused(self):
        first = self.cache.obtain(2025)
        changed = make_archive(Path(self.directory.name) / "changed.zip",
                               FIXTURE.read_text(encoding="utf-8").replace("20,8", "21,8"))
        self.opener.open.side_effect = lambda *a, **kw: Response(changed.path.read_bytes())
        new = self.cache.obtain(2025, refresh=True)
        self.assertNotEqual(first.sha256, new.sha256)
        self.assertTrue(first.path.exists())
        self.assertEqual(file_hash(first.path), first.sha256)
        with exclusive_file_lock(self.cache.directory / ".2025.lock"):
            with self.assertRaises(RuntimeError):
                self.cache.obtain(2025)
