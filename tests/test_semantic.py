import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from src.config import DatasetConfig
from src.gui import build_display_hits, format_hits, serialize_hits
from src.search import search_dataset
from src.semantic import chunks, semantic_search, sync_index


class TestEncoder:
    def token_count(self, text):
        return len(text) + 2

    def encode(self, texts):
        result = []
        for text in texts:
            # Deterministic test double for index mechanics only.
            vector = np.array([1, 0] if any(word in text for word in ("走", "駆")) else [0, 1], dtype="float32")
            result.append(vector)
        return np.array(result)


class SemanticTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.ocr = root / "ocr" / "ndlkotenocr-lite"
        self.ocr.mkdir(parents=True)
        self.dataset = DatasetConfig("test", root, root / "sources", root / "images",
                                     self.ocr, root / "results")
        self.encoder = TestEncoder()
        self.a = self.ocr / "a" / "page-001.txt"
        self.b = self.ocr / "b" / "page-002.txt"
        for path, text in [(self.a, "人が駆ける"), (self.b, "山の風景")]:
            path.parent.mkdir()
            path.write_text(text, encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_sync_update_delete_and_ranking(self):
        self.assertEqual(sync_index(self.dataset, self.encoder)["updated"], 2)
        self.assertEqual(sync_index(self.dataset, self.encoder)["updated"], 0)
        hits = semantic_search(self.dataset, "走る", 2, self.encoder)
        self.assertEqual([h.txt_path for h in hits], [self.a, self.b])
        self.assertEqual(hits[0].score, 1.0)
        self.a.write_text("山の風景", encoding="utf-8")
        self.b.unlink()
        stats = sync_index(self.dataset, self.encoder)
        self.assertEqual((stats["updated"], stats["removed"], stats["pages"]), (1, 1, 1))
        self.assertEqual(semantic_search(self.dataset, "走る", 2, self.encoder)[0].score, 0)

    def test_chunk_bounds_and_query_validation(self):
        parts = list(chunks("あ" * 1200, self.encoder))
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(self.encoder.token_count("passage: " + p) <= 480 for p in parts))
        with self.assertRaises(ValueError):
            semantic_search(self.dataset, "あ" * 600, encoder=self.encoder)

    def test_keyword_and_exports(self):
        hits = search_dataset(self.dataset, ["駆ける"])
        self.assertEqual(len(hits), 1)
        self.assertIsNone(hits[0].score)
        display = build_display_hits(self.dataset, ["駆ける"], False, 40)
        self.assertEqual(len(serialize_hits(display)), 1)
        self.assertNotIn("score", json.loads(format_hits(self.dataset, display, "json"))[0])

    def test_failed_update_rolls_back(self):
        sync_index(self.dataset, self.encoder)
        self.a.write_text("変更", encoding="utf-8")
        class BrokenEncoder(TestEncoder):
            def encode(self, texts):
                raise RuntimeError("failure")
        with self.assertRaises(RuntimeError):
            sync_index(self.dataset, BrokenEncoder())
        self.a.write_text("人が駆ける", encoding="utf-8")
        self.assertEqual(sync_index(self.dataset, self.encoder)["updated"], 0)


if __name__ == "__main__":
    unittest.main()
