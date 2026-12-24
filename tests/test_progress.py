import tempfile
import unittest
import json
import threading
import urllib.request
from urllib.parse import urlencode
from unittest.mock import patch
from pathlib import Path

from src.config import DatasetConfig
from src.index_progress import IndexProgress
from src.gui import make_handler, ReusableThreadingHTTPServer
from src.semantic import semantic_search, sync_index
from test_semantic import TestEncoder


class ProgressTests(unittest.TestCase):
    def test_registry_isolated_and_bounded(self):
        registry = IndexProgress()
        registry.update("request-1", "indexing", 3, 10)
        self.assertEqual(registry.snapshot("request-1")["completed"], 3)
        registry.update("request-1", "model", device="mps:0")
        registry.update("request-1", "indexing", 3, 10)
        self.assertEqual(registry.snapshot("request-1")["device"], "mps:0")
        self.assertEqual(registry.snapshot("request-2")["phase"], "waiting")
        for i in range(130):
            registry.update(str(i), "waiting")
        self.assertEqual(registry.snapshot("request-1")["phase"], "waiting")
        registry.update("../invalid", "done")
        self.assertEqual(registry.snapshot("../invalid")["phase"], "waiting")

    def test_http_progress_endpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            ocr = root / "ocr" / "ndlkotenocr-lite"
            ocr.mkdir(parents=True)
            (ocr / "page-001.txt").write_text("文章。", encoding="utf8")
            ds = DatasetConfig("test", root, root/"sources", root/"images", ocr, root/"results")
            with patch("src.semantic.get_encoder", return_value=TestEncoder()):
                server = ReusableThreadingHTTPServer(("127.0.0.1", 0), make_handler(ds))
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    base = f"http://127.0.0.1:{server.server_port}"
                    query = urlencode({"mode": "semantic", "keywords": "文章", "progress_id": "test-123"})
                    with urllib.request.urlopen(base + "/api/search?" + query) as response:
                        self.assertEqual(json.load(response)["shown_hits"], 1)
                    with urllib.request.urlopen(base + "/api/semantic/status?id=test-123") as response:
                        self.assertEqual(json.load(response)["phase"], "done")
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join()

    def test_search_reports_completed_pages_on_first_and_repeat(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            ocr = root / "ocr" / "ndlkotenocr-lite"
            ocr.mkdir(parents=True)
            for i in range(3):
                (ocr / f"page-{i:03d}.txt").write_text("文章。", encoding="utf8")
            ds = DatasetConfig("test", root, root/"sources", root/"images", ocr, root/"results")
            events = []
            for attempt in range(2):
                events.clear()
                semantic_search(ds, "文章", encoder=TestEncoder(),
                                progress=lambda *event: events.append(event))
                self.assertIn(("model", 0, 0), events)
                if attempt == 0:
                    self.assertIn(("scanning", 0, 0), events)
                    self.assertEqual([e[1] for e in events if e[0] == "indexing"], [0, 1, 2, 3])
                else:
                    self.assertFalse(any(e[0] in {"scanning", "indexing"} for e in events))
                self.assertEqual(events[-1], ("searching", 3, 3))


if __name__ == "__main__":
    unittest.main()
