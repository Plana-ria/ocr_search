from __future__ import annotations

import argparse
import csv
import json
import shutil
import signal
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from typing import Iterable, Sequence
from urllib.parse import quote

from .config import DEFAULT_CONFIG, DatasetConfig, load_config


IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".jp2", ".bmp", ".webp"}


@dataclass(frozen=True)
class SearchHit:
    source_path: Path
    page: int | None
    txt_path: Path
    matched_keywords: tuple[str, ...]
    excerpt: str
    score: float | None = None
    line_ids: tuple[int, ...] = ()


def normalize_keywords(raw_keywords: Sequence[str]) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in raw_keywords:
        for piece in raw.split(","):
            keyword = piece.strip()
            if not keyword or keyword in seen:
                continue
            seen.add(keyword)
            normalized.append(keyword)
    return normalized


def iter_txt_files(ocr_root: Path) -> Iterable[Path]:
    return ocr_root.rglob("*.txt")


def sanitize_filename_fragment(value: str) -> str:
    safe = []
    for char in value:
        if char.isalnum() or char in ("-", "_"):
            safe.append(char)
        elif char.isspace():
            safe.append("_")
    normalized = "".join(safe).strip("_")
    return normalized or quote(value, safe="").replace("%", "_")


def parse_page_number(path: Path) -> int | None:
    stem = path.stem
    if not stem.startswith("page-"):
        return None
    suffix = stem[5:]
    return int(suffix) if suffix.isdigit() else None


def resolve_source_path(ocr_root: Path, source_root: Path, txt_path: Path) -> Path:
    rel_path = txt_path.relative_to(ocr_root)
    doc_dir = rel_path.parent
    pdf_candidate = source_root / doc_dir.parent / f"{doc_dir.name}.pdf"
    if pdf_candidate.exists():
        return pdf_candidate

    for ext in IMAGE_EXTENSIONS:
        image_candidate = source_root / doc_dir / f"{txt_path.stem}{ext}"
        if image_candidate.exists():
            return image_candidate

    return pdf_candidate


def display_source_path(source_root: Path, source_path: Path) -> str:
    try:
        return str(source_path.relative_to(source_root))
    except ValueError:
        return str(source_path)


def run_ripgrep(ocr_root: Path, keywords: Sequence[str], ignore_case: bool) -> list[Path]:
    rg_path = shutil.which("rg")
    if not rg_path:
        return []

    # OCR output is normally gitignored and must still be searchable.
    command = [rg_path, "--no-ignore", "--files-with-matches", "--fixed-strings", "--glob", "*.txt"]
    if ignore_case:
        command.append("--ignore-case")
    for keyword in keywords:
        command.extend(["-e", keyword])
    command.append(str(ocr_root))

    completed = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="ignore",
        check=False,
    )
    if completed.returncode not in (0, 1):
        raise RuntimeError(completed.stderr.strip() or "ripgrep search failed")
    return [Path(line) for line in completed.stdout.splitlines() if line.strip()]


def scan_txt_files(ocr_root: Path, keywords: Sequence[str], ignore_case: bool) -> list[Path]:
    if ignore_case:
        needles = tuple(keyword.casefold() for keyword in keywords)
        matched = []
        for txt_path in iter_txt_files(ocr_root):
            text = txt_path.read_text(encoding="utf-8", errors="ignore").casefold()
            if any(needle in text for needle in needles):
                matched.append(txt_path)
        return matched

    matched = []
    for txt_path in iter_txt_files(ocr_root):
        text = txt_path.read_text(encoding="utf-8", errors="ignore")
        if any(keyword in text for keyword in keywords):
            matched.append(txt_path)
    return matched


def matched_keywords_in_text(text: str, keywords: Sequence[str], ignore_case: bool) -> tuple[str, ...]:
    haystack = text.casefold() if ignore_case else text
    hits = []
    for keyword in keywords:
        needle = keyword.casefold() if ignore_case else keyword
        if needle in haystack:
            hits.append(keyword)
    return tuple(hits)


def collect_excerpt(text: str, keywords: Sequence[str], ignore_case: bool, context_chars: int) -> str:
    if not text:
        return ""

    haystack = text.casefold() if ignore_case else text
    needles = [keyword.casefold() if ignore_case else keyword for keyword in keywords]
    first_index: int | None = None
    first_length = 0
    for keyword, needle in zip(keywords, needles):
        index = haystack.find(needle)
        if index < 0:
            continue
        if first_index is None or index < first_index:
            first_index = index
            first_length = len(keyword)

    if first_index is None:
        return text[: context_chars * 2].replace("\n", " ").strip()

    start = max(0, first_index - context_chars)
    end = min(len(text), first_index + first_length + context_chars)
    excerpt = text[start:end].replace("\n", " ").strip()
    if start > 0:
        excerpt = "..." + excerpt
    if end < len(text):
        excerpt += "..."
    return excerpt


def build_hit(
    txt_path: Path,
    dataset: DatasetConfig,
    keywords: Sequence[str],
    ignore_case: bool,
    include_excerpt: bool,
    context_chars: int,
) -> SearchHit | None:
    text = txt_path.read_text(encoding="utf-8", errors="ignore")
    hits = matched_keywords_in_text(text, keywords, ignore_case)
    if not hits:
        return None
    excerpt = collect_excerpt(text, hits, ignore_case, context_chars) if include_excerpt else ""
    return SearchHit(
        source_path=resolve_source_path(dataset.ocr_root, dataset.source_root, txt_path),
        page=parse_page_number(txt_path),
        txt_path=txt_path,
        matched_keywords=hits,
        excerpt=excerpt,
    )


def gather_hits(
    matched_txt_paths: Sequence[Path],
    dataset: DatasetConfig,
    keywords: Sequence[str],
    ignore_case: bool,
    include_excerpt: bool,
    context_chars: int,
    workers: int = 0,
) -> list[SearchHit]:
    if not matched_txt_paths:
        return []

    def task(path: Path) -> SearchHit | None:
        return build_hit(path, dataset, keywords, ignore_case, include_excerpt, context_chars)

    worker_count = workers if workers > 0 else min(32, len(matched_txt_paths) or 1)
    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        hits = [hit for hit in executor.map(task, matched_txt_paths) if hit is not None]

    hits.sort(key=lambda hit: (str(hit.source_path), hit.page if hit.page is not None else -1, str(hit.txt_path)))
    return hits


def search_dataset(
    dataset: DatasetConfig,
    keywords: Sequence[str],
    ignore_case: bool = False,
    include_excerpt: bool = True,
    context_chars: int = 40,
    workers: int = 0,
) -> list[SearchHit]:
    matched_txt_paths = run_ripgrep(dataset.ocr_root, keywords, ignore_case)
    if not matched_txt_paths and not shutil.which("rg"):
        matched_txt_paths = scan_txt_files(dataset.ocr_root, keywords, ignore_case)
    return gather_hits(matched_txt_paths, dataset, keywords, ignore_case, include_excerpt, max(context_chars, 0), workers)


def numbered_hits(hits: Sequence[SearchHit]) -> list[tuple[str, SearchHit]]:
    return [(f"{index:03d}", hit) for index, hit in enumerate(hits, start=1)]


def build_tsv_text(hits: Sequence[SearchHit], dataset: DatasetConfig, include_excerpt: bool) -> str:
    headers = ["id", "source_path", "page", "keywords"]
    scored = any(hit.score is not None for hit in hits)
    if scored:
        headers.append("score")
    if include_excerpt:
        headers.append("excerpt")
    lines = ["\t".join(headers)]
    for hit_id, hit in numbered_hits(hits):
        values = [
            hit_id,
            display_source_path(dataset.source_root, hit.source_path),
            "" if hit.page is None else str(hit.page),
            ",".join(hit.matched_keywords),
        ]
        if scored:
            values.append("" if hit.score is None else f"{hit.score:.6f}")
        if include_excerpt:
            values.append(hit.excerpt.replace("\t", " "))
        lines.append("\t".join(values))
    return "\n".join(lines) + "\n"


def build_csv_text(hits: Sequence[SearchHit], dataset: DatasetConfig, include_excerpt: bool) -> str:
    output = StringIO()
    writer = csv.writer(output, lineterminator="\n")
    headers = ["id", "source_path", "page", "keywords"]
    scored = any(hit.score is not None for hit in hits)
    if scored:
        headers.append("score")
    if include_excerpt:
        headers.append("excerpt")
    writer.writerow(headers)
    for hit_id, hit in numbered_hits(hits):
        row = [
            hit_id,
            display_source_path(dataset.source_root, hit.source_path),
            "" if hit.page is None else str(hit.page),
            ",".join(hit.matched_keywords),
        ]
        if scored:
            row.append("" if hit.score is None else f"{hit.score:.6f}")
        if include_excerpt:
            row.append(hit.excerpt)
        writer.writerow(row)
    return output.getvalue()


def build_json_text(hits: Sequence[SearchHit], dataset: DatasetConfig, include_excerpt: bool) -> str:
    payload = []
    for hit_id, hit in numbered_hits(hits):
        item = {
            "id": hit_id,
            "source_path": display_source_path(dataset.source_root, hit.source_path),
            "page": hit.page,
            "keywords": list(hit.matched_keywords),
        }
        if hit.score is not None:
            item["score"] = hit.score
        if include_excerpt:
            item["excerpt"] = hit.excerpt
        payload.append(item)
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def save_results(path: Path, hits: Sequence[SearchHit], dataset: DatasetConfig, output_format: str, include_excerpt: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if output_format == "json":
        text = build_json_text(hits, dataset, include_excerpt)
        encoding = "utf-8"
    elif output_format == "csv":
        text = build_csv_text(hits, dataset, include_excerpt)
        encoding = "utf-8-sig"
    else:
        text = build_tsv_text(hits, dataset, include_excerpt)
        encoding = "utf-8"
    path.write_text(text, encoding=encoding)


def build_output_path(dataset: DatasetConfig, keywords: Sequence[str], output_format: str, save_path: Path | None) -> Path:
    if save_path is not None:
        return save_path
    keyword_part = "__".join(sanitize_filename_fragment(keyword) for keyword in keywords[:5])
    if len(keywords) > 5:
        keyword_part += f"__and_{len(keywords) - 5}_more"
    return dataset.results_root / f"search_{keyword_part or 'query'}.{output_format}"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Search OCR text files for a configured dataset.")
    parser.add_argument("keywords", nargs="+", help="Keywords. Multiple values and comma-separated values are supported.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--dataset", default="default")
    parser.add_argument("--ocr-engine", choices=("ndlkotenocr-lite", "ndlocr-lite"), default=None)
    parser.add_argument("--ignore-case", action="store_true")
    parser.add_argument("--workers", type=int, default=0)
    parser.add_argument("--context-chars", type=int, default=40)
    parser.add_argument("--format", choices=("table", "tsv", "csv", "json"), default="table")
    parser.add_argument("--no-excerpt", action="store_true")
    parser.add_argument("--save-path", type=Path)
    return parser.parse_args()


def main() -> int:
    if hasattr(signal, "SIGPIPE"):
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    args = parse_args()
    dataset = load_config(args.config, args.dataset).with_ocr_engine(args.ocr_engine)
    keywords = normalize_keywords(args.keywords)
    if not keywords:
        print("[ERROR] At least one keyword is required.", file=sys.stderr)
        return 1
    if not dataset.ocr_root.is_dir():
        print(f"[ERROR] OCR directory does not exist: {dataset.ocr_root}", file=sys.stderr)
        return 1

    include_excerpt = not args.no_excerpt
    hits = search_dataset(dataset, keywords, args.ignore_case, include_excerpt, args.context_chars, args.workers)
    output_format = args.format if args.format != "table" else "tsv"
    save_path = build_output_path(dataset, keywords, output_format, args.save_path)
    save_results(save_path, hits, dataset, output_format, include_excerpt)

    if args.format == "json":
        sys.stdout.write(build_json_text(hits, dataset, include_excerpt))
    elif args.format == "csv":
        sys.stdout.write(build_csv_text(hits, dataset, include_excerpt))
    elif args.format == "tsv":
        sys.stdout.write(build_tsv_text(hits, dataset, include_excerpt))
    else:
        print(build_tsv_text(hits, dataset, include_excerpt), end="")

    print(f"\n{len(hits)} page(s) matched {len(keywords)} keyword(s).", file=sys.stderr)
    print(f"Saved results to: {save_path}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BrokenPipeError:
        raise SystemExit(0)
