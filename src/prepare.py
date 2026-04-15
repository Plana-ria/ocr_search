from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from .config import DEFAULT_CONFIG, DatasetConfig, load_config
from .pdf_render import page_filename, pdf_page_count, render_pdf_pages


PDF_EXTENSIONS = {".pdf"}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".jp2", ".bmp", ".webp"}


def is_image_file(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS


def is_pdf_file(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in PDF_EXTENSIONS


def iter_sources(source_root: Path):
    for path in sorted(source_root.rglob("*")):
        if is_pdf_file(path) or is_image_file(path):
            yield path


def expected_pdf_images(pdf_path: Path, dataset: DatasetConfig, fmt: str) -> list[Path]:
    rel = pdf_path.relative_to(dataset.source_root)
    output_dir = dataset.image_root / rel.parent / pdf_path.stem
    page_count = pdf_page_count(pdf_path)
    return [output_dir / page_filename(page, page_count, fmt) for page in range(1, page_count + 1)]


def prepare_pdf(pdf_path: Path, dataset: DatasetConfig, dpi: int, fmt: str, force: bool) -> tuple[int, str]:
    rel = pdf_path.relative_to(dataset.source_root)
    output_dir = dataset.image_root / rel.parent / pdf_path.stem
    output_dir.mkdir(parents=True, exist_ok=True)
    try:
        expected = expected_pdf_images(pdf_path, dataset, fmt)
    except Exception as exc:
        return 1, str(exc)

    pages_to_render: set[int] | None = None
    if not force:
        missing = [path for path in expected if not path.is_file()]
        if not missing:
            return 0, f"SKIP PDF {rel}"
        pages_to_render = {int(path.stem.removeprefix("page-")) for path in missing}

    try:
        render_pdf_pages(pdf_path, output_dir, dpi=dpi, image_format=fmt, pages_to_render=pages_to_render)
    except Exception as exc:
        return 1, str(exc)
    return 0, f"DONE PDF {rel}"


def image_destination(image_path: Path, dataset: DatasetConfig) -> Path:
    rel = image_path.relative_to(dataset.source_root)
    return dataset.image_root / rel


def prepare_image(image_path: Path, dataset: DatasetConfig, force: bool) -> tuple[int, str]:
    rel = image_path.relative_to(dataset.source_root)
    destination = image_destination(image_path, dataset)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() and not force:
        return 0, f"SKIP IMG {rel}"
    shutil.copy2(image_path, destination)
    return 0, f"DONE IMG {rel}"


def prepare_sources(dataset: DatasetConfig, dpi: int = 300, fmt: str = "jpg", force: bool = False, limit: int = 0) -> int:
    if not dataset.source_root.is_dir():
        print(f"[ERROR] source_root does not exist: {dataset.source_root}", file=sys.stderr)
        return 1
    dataset.image_root.mkdir(parents=True, exist_ok=True)
    sources = list(iter_sources(dataset.source_root))
    if limit > 0:
        sources = sources[:limit]
    if not sources:
        print(f"[INFO] no PDF or image files found under {dataset.source_root}")
        return 0

    failures = 0
    for index, source in enumerate(sources, start=1):
        if is_pdf_file(source):
            code, message = prepare_pdf(source, dataset, dpi, fmt, force)
        else:
            code, message = prepare_image(source, dataset, force)
        print(f"[{index}/{len(sources)}] {message}", flush=True)
        if code != 0:
            failures += 1
    print(f"Prepared images in: {dataset.image_root}")
    return 1 if failures else 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Prepare page images from dataset PDFs and image files.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--dataset", default="default")
    parser.add_argument("--dpi", type=int, default=300)
    parser.add_argument("--format", choices=("jpg", "png"), default="jpg")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--limit", type=int, default=0)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    dataset = load_config(args.config, args.dataset)
    return prepare_sources(dataset, args.dpi, args.format, args.force, args.limit)


if __name__ == "__main__":
    raise SystemExit(main())
