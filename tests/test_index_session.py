import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.config import DatasetConfig
from src.index_session import IndexSession, index_session
from src.semantic import semantic_search, sync_index
from test_semantic import TestEncoder


class IndexSessionTests(unittest.TestCase):
    def test_search_reuses_index_until_ocr_invalidates_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            ocr = root / "ocr" / "ndlkotenocr-lite"
            ocr.mkdir(parents=True)
            page = ocr / "page-001.txt"
            page.write_text("人が駆ける", encoding="utf8")
            ds = DatasetConfig("test", root, root/"sources", root/"images", ocr, root/"results")
            encoder = TestEncoder()
            with patch("src.semantic.sync_index", wraps=sync_index) as sync:
                semantic_search(ds, "走る", encoder=encoder)
                semantic_search(ds, "走る", encoder=encoder)
                self.assertEqual(sync.call_count, 1)
                page.write_text("山の風景", encoding="utf8")
                index_session.invalidate(ocr)
                hits = semantic_search(ds, "走る", encoder=encoder)
                self.assertEqual(sync.call_count, 2)
                self.assertEqual(hits[0].excerpt, "山の風景")
                semantic_search(ds, "走る", encoder=encoder)
                self.assertEqual(sync.call_count, 2)

    def test_invalidation_during_scan_prevents_caching(self):
        session = IndexSession()
        generation = session.generation("ocr")
        session.invalidate("ocr")
        session.remember("ocr", "index", generation, {"pages": 1})
        self.assertIsNone(session.verified("ocr", "index", session.generation("ocr")))


if __name__ == "__main__":
    unittest.main()
