"""Local multilingual passage retrieval over OCR pages."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import threading
from pathlib import Path

from .config import DEFAULT_CONFIG, DatasetConfig, load_config
from .search import SearchHit, parse_page_number, resolve_source_path
from .layout_chunks import Passage, layout_chunks, matching_line_ids
from .index_session import index_session

MODEL = "intfloat/multilingual-e5-small"
REVISION = "614241f622f53c4eeff9890bdc4f31cfecc418b3"
# Change this when chunking or preprocessing changes.
INDEX_VERSION = "1"
CHUNK_CHARS = 360
OVERLAP_CHARS = 60
MAX_TOKENS = 480
_LOCK = threading.RLock()
_ENCODER = None


class E5Encoder:
    def __init__(self):
        try:
            import torch
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise RuntimeError(
                "意味検索の依存関係がありません。python -m pip install -r requirements-semantic.txt を実行してください。"
            ) from exc
        device = "mps" if torch.backends.mps.is_available() else (
            "cuda" if torch.cuda.is_available() else "cpu"
        )
        self.model = SentenceTransformer(MODEL, revision=REVISION, device=device)
        self.device = str(self.model.device)
        self.tokenizer = self.model.tokenizer

    def token_count(self, text: str) -> int:
        return len(self.tokenizer.encode(text, add_special_tokens=True, truncation=False, verbose=False))

    def encode(self, texts: list[str]):
        return self.model.encode(
            texts, batch_size=16, normalize_embeddings=True,
            convert_to_numpy=True, show_progress_bar=False, prompt="",
        ).astype("float32")


def get_encoder():
    global _ENCODER
    with _LOCK:
        if _ENCODER is None:
            _ENCODER = E5Encoder()
        return _ENCODER


def chunks(text: str, encoder):
    """Yield overlapping character spans bounded by the model token limit."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    start = 0
    while start < len(text):
        end = min(start + CHUNK_CHARS, len(text))
        while end > start and encoder.token_count("passage: " + text[start:end]) > MAX_TOKENS:
            end = start + (end - start) // 2
        if end == start:
            raise ValueError("OCR text cannot be split within the model token limit")
        part = text[start:end].strip()
        if part:
            yield part
        if end == len(text):
            break
        start = max(start + 1, end - min(OVERLAP_CHARS, (end - start) // 3))


def index_path(dataset: DatasetConfig, chunking: str = "layout") -> Path:
    if chunking not in ("layout", "fixed"):
        raise ValueError("Unsupported chunking strategy")
    override = os.environ.get("OCR_SEARCH_INDEX_ROOT")
    if override:
        root = Path(override).expanduser().resolve()
    elif os.environ.get("OCR_SEARCH_DATA_ROOT"):
        corpus = hashlib.sha256(str(dataset.root).encode()).hexdigest()[:12]
        root = DEFAULT_CONFIG.parent / "outputs" / "semantic_index" / corpus
    else:
        root = dataset.root / "semantic_index"
    suffix = ".layout" if chunking == "layout" else ""
    return root / (dataset.ocr_engine + suffix + ".sqlite3")


def _connect(path: Path, chunking: str = "layout"):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=120)
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, digest TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS passages (
            path TEXT NOT NULL REFERENCES files(path) ON DELETE CASCADE,
            ordinal INTEGER NOT NULL, text TEXT NOT NULL, vector BLOB NOT NULL,
            line_ids TEXT NOT NULL DEFAULT '[]',
            PRIMARY KEY(path, ordinal)
        );
    """)
    if "line_ids" not in {row[1] for row in db.execute("PRAGMA table_info(passages)")}:
        db.execute("ALTER TABLE passages ADD COLUMN line_ids TEXT NOT NULL DEFAULT '[]'")
    signature = json.dumps(
        [MODEL, REVISION, INDEX_VERSION, CHUNK_CHARS, OVERLAP_CHARS, MAX_TOKENS]
        if chunking == "fixed" else [MODEL, REVISION, "layout-v1", 192, 256]
    )
    row = db.execute("SELECT value FROM metadata WHERE key='signature'").fetchone()
    if not row or row[0] != signature:
        with db:
            if row:
                db.execute("DELETE FROM files")
                db.execute("DELETE FROM metadata")
            db.execute("INSERT OR REPLACE INTO metadata VALUES ('signature', ?)", (signature,))
    return db


def sync_index(dataset: DatasetConfig, encoder=None, chunking: str = "layout", progress=None) -> dict[str, int]:
    """Update pages atomically, committing batches so interrupted builds can resume."""
    if not dataset.ocr_root.is_dir():
        raise FileNotFoundError(f"OCR directory does not exist: {dataset.ocr_root}")
    with _LOCK:
        db = _connect(index_path(dataset, chunking), chunking)
        try:
            db.execute("BEGIN IMMEDIATE")
            known = dict(db.execute("SELECT path, digest FROM files"))
            seen = set()
            updated = 0
            paths = sorted(dataset.ocr_root.rglob("*.txt"))
            if progress:
                progress(0, len(paths))
            for number, path in enumerate(paths, 1):
                rel = path.relative_to(dataset.ocr_root).as_posix()
                seen.add(rel)
                content = path.read_bytes()
                json_path = path.with_suffix(".json")
                layout_bytes = json_path.read_bytes() if chunking == "layout" and json_path.is_file() else None
                digest = hashlib.sha256(content if chunking == "fixed" else
                    hashlib.sha256(content).digest() + hashlib.sha256(layout_bytes or b"").digest()).hexdigest()
                if known.get(rel) == digest:
                    if progress:
                        progress(number, len(paths))
                    continue
                text = content.decode("utf-8", errors="replace")
                if text.strip():
                    encoder = encoder or get_encoder()
                    parts = (list(layout_chunks(text, layout_bytes, encoder)) if chunking == "layout"
                             else [Passage(part) for part in chunks(text, encoder)])
                    vectors = encoder.encode(["passage: " + part.text for part in parts]) if parts else []
                    if len(vectors) != len(parts):
                        raise ValueError("埋め込み数と文章数が一致しません。")
                else:
                    parts, vectors = [], []
                db.execute("DELETE FROM files WHERE path=?", (rel,))
                db.execute("INSERT INTO files VALUES (?, ?)", (rel, digest))
                db.executemany(
                    "INSERT INTO passages (path, ordinal, text, vector, line_ids) VALUES (?, ?, ?, ?, ?)",
                    ((rel, i, part.text, vector.astype("float32").tobytes(), json.dumps(part.line_ids))
                     for i, (part, vector) in enumerate(zip(parts, vectors))),
                )
                updated += 1
                if updated % 100 == 0:
                    db.commit()
                if progress:
                    progress(number, len(paths))
            removed = set(known) - seen
            db.executemany("DELETE FROM files WHERE path=?", ((p,) for p in removed))
            db.commit()
            count = db.execute("SELECT COUNT(*) FROM passages").fetchone()[0]
            return {"updated": updated, "removed": len(removed), "pages": len(seen), "passages": count}
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()


def semantic_search(dataset: DatasetConfig, query: str, limit: int = 20, encoder=None, chunking: str = "layout", progress=None) -> list[SearchHit]:
    query = query.strip()
    if not query or limit < 1:
        raise ValueError("検索文と1以上の件数を指定してください。")
    if not dataset.ocr_root.is_dir():
        raise ValueError(f"OCRテキストがありません。先にOCRを実行してください。保存先: {dataset.ocr_root}")
    with _LOCK:
        path = index_path(dataset, chunking)
        generation = index_session.generation(dataset.ocr_root)
        stats = index_session.verified(dataset.ocr_root, path, generation)
        if stats is None and next(dataset.ocr_root.rglob("*.txt"), None) is None:
            raise ValueError(f"OCRテキストがありません。先にOCRを実行してください。保存先: {dataset.ocr_root}")
        if progress:
            progress("model", 0, 0)
        encoder = encoder or get_encoder()
        if progress and getattr(encoder, "device", None):
            progress("model", 0, 0, encoder.device)
        if encoder.token_count("query: " + query) > MAX_TOKENS:
            raise ValueError("検索文がモデルのトークン上限を超えています。")
        if stats is None:
            if progress:
                progress("scanning", 0, 0)
            stats = sync_index(dataset, encoder, chunking,
                               (lambda n, total: progress("indexing", n, total)) if progress else None)
            if stats["passages"]:
                index_session.remember(dataset.ocr_root, path, generation, stats)
        if progress:
            progress("searching", stats["pages"], stats["pages"])
        if not stats["passages"]:
            raise ValueError("OCRテキストに索引化できる本文がありません。OCR結果を確認してください。")
        import numpy as np
        query_vector = encoder.encode(["query: " + query])[0]
        db = _connect(index_path(dataset, chunking), chunking)
        best = {}
        try:
            for rel, text, blob, line_ids in db.execute("SELECT path, text, vector, line_ids FROM passages ORDER BY path, ordinal"):
                vector = np.frombuffer(blob, dtype="float32")
                if vector.shape != query_vector.shape:
                    raise ValueError("索引のベクトル次元が一致しません。索引を削除して再作成してください。")
                score = float(np.dot(query_vector, vector))
                if rel not in best or score > best[rel][0]:
                    best[rel] = (score, text, tuple(json.loads(line_ids)))
        finally:
            db.close()
        ranked = sorted(best.items(), key=lambda item: (-item[1][0], item[0]))[:limit]
        hits = []
        for rel, (score, text, line_ids) in ranked:
            path = dataset.ocr_root / rel
            if chunking == "fixed" and not line_ids:
                json_path = path.with_suffix(".json")
                if json_path.is_file():
                    line_ids = matching_line_ids(path.read_text(encoding="utf-8", errors="replace"),
                                                 json_path.read_bytes(), text)
            hits.append(SearchHit(
                source_path=resolve_source_path(dataset.ocr_root, dataset.source_root, path),
                page=parse_page_number(path), txt_path=path, matched_keywords=(),
                excerpt=text.replace("\n", " "), score=score, line_ids=line_ids,
            ))
        return hits


def main() -> int:
    parser = argparse.ArgumentParser(description="Build or search the local OCR vector index.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--dataset", default="default")
    parser.add_argument("--ocr-engine", choices=("ndlkotenocr-lite", "ndlocr-lite"))
    parser.add_argument("--chunking", choices=("layout", "fixed"), default="layout")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("index")
    search_parser = sub.add_parser("search")
    search_parser.add_argument("query")
    search_parser.add_argument("--limit", type=int, default=20)
    args = parser.parse_args()
    try:
        dataset = load_config(args.config, args.dataset).with_ocr_engine(args.ocr_engine)
        if args.command == "index":
            print(json.dumps(sync_index(dataset, chunking=args.chunking,
                progress=lambda n, total: print(f"OCR確認 {n}/{total}", file=sys.stderr, flush=True)
                if n == 0 or n % 100 == 0 or n == total else None), ensure_ascii=False))
        else:
            for hit in semantic_search(dataset, args.query, args.limit, chunking=args.chunking):
                print(json.dumps({"source_path": str(hit.source_path), "page": hit.page,
                                  "score": hit.score, "excerpt": hit.excerpt}, ensure_ascii=False))
        return 0
    except (ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
