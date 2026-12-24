import json
import shutil
import tempfile
import unittest
from pathlib import Path

from src.layout_chunks import layout_chunks, page_lines, matching_line_ids
from src.semantic import sync_index, semantic_search, index_path
from src.config import DatasetConfig
from src.gui import extract_page_detail
from src.search import run_ripgrep
from test_semantic import TestEncoder


def record(i, text, x, y):
    return {"id": i, "text": text, "isVertical": "true",
            "boundingBox": [[x,y],[x,y+40],[x+10,y+40],[x+10,y]]}


def payload(records):
    return json.dumps({"contents":[records], "imginfo":{"img_width":1000,"img_height":1000}},
                      ensure_ascii=False).encode()


class LayoutTests(unittest.TestCase):
    def test_layout_break_and_ids(self):
        lines = [record(1,"第一の",800,100), record(2,"文章。",780,100),
                 record(3,"別の欄。",100,700), record(4,"次の欄。",850,100)]
        text = "\n".join(x["text"] for x in lines)
        parts = list(layout_chunks(text, payload(lines), TestEncoder(), 20, 40))
        self.assertEqual([p.line_ids for p in parts], [(1,2,3),(4,)])
        self.assertIn("第一の文章。", parts[0].text)

    def test_mismatch_falls_back_and_long_text_bounded(self):
        text = "長" * 500 + "。次の文。"
        parts = list(layout_chunks(text, payload([record(1,"違う",10,10)]), TestEncoder(), 20, 40))
        self.assertTrue(all(len("passage: " + p.text) + 2 <= 40 for p in parts))
        self.assertTrue(all(not p.line_ids for p in parts))
        self.assertIn("次の文。", parts[-1].text)

    @unittest.skipUnless(shutil.which("rg"), "ripgrep unavailable")
    def test_ignored_ocr_is_searchable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root/".gitignore").write_text("*.txt\n", encoding="utf8")
            (root/".git").mkdir()
            page = root/"page-001.txt"
            page.write_text("検索語", encoding="utf8")
            self.assertEqual(run_ripgrep(root, ["検索語"], False), [page])

    def test_fixed_passage_maps_to_lines(self):
        lines = [record(4,"第一の",800,100), record(5,"文章。",780,100)]
        self.assertEqual(matching_line_ids("第一の\n文章。", payload(lines), "一の文章"), (4,5))
        self.assertEqual(matching_line_ids("第一の\n文章。", payload(lines), "不一致"), ())

    def test_page_detail_highlights_selected_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            ocr = root/"ocr"/"ndlkotenocr-lite"
            ocr.mkdir(parents=True)
            (ocr/"page-001.txt").write_text("文章。", encoding="utf8")
            data = json.loads(payload([record(7,"文章。",800,100)]))
            data["imginfo"]["img_name"] = "page-001.jpg"
            (ocr/"page-001.json").write_text(json.dumps(data), encoding="utf8")
            images = root/"images"
            images.mkdir()
            (images/"page-001.jpg").write_bytes(b"test")
            ds=DatasetConfig("test",root,root/"sources",images,ocr,root/"results")
            detail=extract_page_detail(ds,"page-001.txt",[],False,line_ids=(7,))
            self.assertEqual(len(detail["boxes"]),1)
            self.assertEqual(detail["boxes"][0]["text"],"文章。")

    def test_json_change_reindexes_only_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            ocr=root/"ocr"/"ndlkotenocr-lite"
            ocr.mkdir(parents=True)
            txt=ocr/"page-001.txt"
            txt.write_text("文章。",encoding="utf8")
            js=txt.with_suffix(".json")
            js.write_bytes(payload([record(1,"文章。",800,100)]))
            ds=DatasetConfig("test",root,root/"sources",root/"images",ocr,root/"results")
            e=TestEncoder()
            sync_index(ds,e,"layout")
            sync_index(ds,e,"fixed")
            self.assertNotEqual(index_path(ds,"layout"),index_path(ds,"fixed"))
            self.assertEqual(semantic_search(ds,"文章",encoder=e)[0].line_ids,(1,))
            js.write_bytes(payload([record(2,"文章。",800,100)]))
            self.assertEqual(sync_index(ds,e,"layout")["updated"],1)
            self.assertEqual(sync_index(ds,e,"fixed")["updated"],0)
            self.assertEqual(semantic_search(ds,"文章",encoder=e)[0].line_ids,(2,))


if __name__ == "__main__":
    unittest.main()
