"""Cálculos e segurança do benchmark, sem criar objetos SQL."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock

from app.operations.benchmark import dataset, guard, reference_types, summary


class TestBenchmark(unittest.TestCase):
    def snapshot(self):
        return {
            "sensores": {"EST": {"-" + "0" * 19: {
                "hora": "2026-08-20 17:29:06", "temperatura": "25",
            }}},
            "boias": {"BOIA": {"-" + "1" * 19: {
                "hora": "2026-08-20 17:29:06", "ph": "7",
            }}},
        }

    def test_nearest_rank_p95_and_median_are_explicit(self):
        result = summary(list(range(20, 0, -1)))
        self.assertEqual(result["p95"], 19)
        self.assertEqual(result["median"], 10.5)
        with self.assertRaises(ValueError):
            summary([])

    def test_real_dataset_is_not_silently_truncated_or_expanded(self):
        objects, description = dataset(self.snapshot())
        self.assertEqual(description["real_records"], 2)
        self.assertEqual(description["synthetic_records"], 0)
        self.assertEqual(sum(map(len, objects.values())), 2)
        with self.assertRaises(ValueError):
            dataset(self.snapshot(), 1)

    def test_expansion_is_labelled_and_uses_unique_ids(self):
        objects, description = dataset(self.snapshot(), 10000)
        self.assertEqual(description["synthetic_records"], 9998)
        self.assertEqual(description["total_records"], 10000)
        for rows in objects.values():
            self.assertEqual(len(rows), len({obj.firebase_id for obj in rows}))
            self.assertTrue(all(len(obj.firebase_id) == 20 for obj in rows))

    def test_reference_hash_is_verified_before_loading_code(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "reference.py"
            path.write_text("raise RuntimeError('must not run')\n")
            with self.assertRaisesRegex(ValueError, "hash"):
                reference_types(path, "incorrect")

    def test_guard_refuses_application_schema(self):
        database = MagicMock()
        cursor = database.connect.return_value.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = ("etl_private",)
        with self.assertRaises(RuntimeError):
            guard(database, "etl_private")
