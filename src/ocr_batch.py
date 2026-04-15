from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path
from typing import Iterable

from .config import DEFAULT_CONFIG, DatasetConfig, load_config


IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".jp2", ".bmp", ".webp"}
COMPLETE_MARKER = ".ocr_complete"


def is_image_file(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS


def iter_image_dirs(image_root: Path) -> Iterable[Path]:
    seen: set[Path] = set()
    for path in image_root.rglob("*"):
        if not is_image_file(path):
            continue
        parent = path.parent
        if parent in seen:
            continue
        seen.add(parent)
        yield parent


def image_files_in_dir(image_dir: Path) -> list[Path]:
    return sorted(path for path in image_dir.iterdir() if is_image_file(path))


def is_image_complete(output_dir: Path, image_path: Path) -> bool:
    basename = image_path.stem
    expected = [
        output_dir / f"{basename}.txt",
        output_dir / f"{basename}.json",
        output_dir / f"{basename}.xml",
        output_dir / f"{basename}_tei.xml",
    ]
    return all(path.is_file() for path in expected)


def is_complete_output(output_dir: Path, image_paths: list[Path]) -> bool:
    return (output_dir / COMPLETE_MARKER).is_file() and all(is_image_complete(output_dir, image) for image in image_paths)


def cleanup_image_output(output_dir: Path, image_path: Path) -> None:
    basename = image_path.stem
    for suffix in (".txt", ".json", ".xml", "_tei.xml"):
        target = output_dir / f"{basename}{suffix}"
        if target.exists():
            target.unlink()


def summarize_output(output: str, max_lines: int = 18) -> str:
    lines = [line for line in output.splitlines() if line.strip()]
    if len(lines) <= max_lines:
        return "\n".join(lines) or "(no subprocess output)"
    return "\n".join(lines[:max_lines] + [f"... ({len(lines) - max_lines} more lines omitted)"])


def run_ocr(dataset: DatasetConfig, python: str, device: str, viz: bool, force: bool, limit: int, ocr_engine: str | None = None) -> int:
    dataset = dataset.with_ocr_engine(ocr_engine)
    repo_root = dataset.ocr_repo_root()
    if repo_root is None:
        print(f"[ERROR] {dataset.ocr_engine} root is not set in the dataset config.", file=sys.stderr)
        return 1
    src_root = repo_root / "src"
    ocr_entry = src_root / "ocr.py"
    if not dataset.image_root.is_dir():
        print(f"[ERROR] image_root does not exist: {dataset.image_root}", file=sys.stderr)
        return 1
    if not ocr_entry.is_file():
        print(f"[ERROR] ocr.py does not exist: {ocr_entry}", file=sys.stderr)
        return 1

    dataset.ocr_root.mkdir(parents=True, exist_ok=True)
    image_dirs = sorted(iter_image_dirs(dataset.image_root))
    if limit > 0:
        image_dirs = image_dirs[:limit]
    total_images = sum(len(image_files_in_dir(image_dir)) for image_dir in image_dirs)
    if not image_dirs:
        print(f"[INFO] no image directories found under {dataset.image_root}")
        return 0

    failures = 0
    done_images = 0
    started = time.monotonic()
    for dir_index, image_dir in enumerate(image_dirs, start=1):
        rel_dir = image_dir.relative_to(dataset.image_root)
        output_dir = dataset.ocr_root / rel_dir
        output_dir.mkdir(parents=True, exist_ok=True)
        image_paths = image_files_in_dir(image_dir)
        if not force and is_complete_output(output_dir, image_paths):
            done_images += len(image_paths)
            print(f"[{dir_index}/{len(image_dirs)}] SKIP {rel_dir} ({done_images}/{total_images} images)")
            continue

        dir_failed = False
        for image_pos, image_path in enumerate(image_paths, start=1):
            if not force and is_image_complete(output_dir, image_path):
                done_images += 1
                print(f"[{dir_index}/{len(image_dirs)}] SKIP-IMG {rel_dir}/{image_path.name} ({done_images}/{total_images})")
                continue
            if force:
                cleanup_image_output(output_dir, image_path)

            command = [
                python,
                "ocr.py",
                "--sourceimg",
                str(image_path),
                "--output",
                str(output_dir),
                "--device",
                device,
            ]
            if viz:
                command.extend(["--viz", "True"])
            print(f"[{dir_index}/{len(image_dirs)}] RUN {rel_dir}/{image_path.name} {image_pos}/{len(image_paths)}")
            result = subprocess.run(
                command,
                cwd=src_root,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            if result.returncode == 0 and is_image_complete(output_dir, image_path):
                done_images += 1
                elapsed = int(time.monotonic() - started)
                print(f"[{dir_index}/{len(image_dirs)}] DONE {rel_dir}/{image_path.name} ({done_images}/{total_images}, {elapsed}s)")
                continue
            failures += 1
            dir_failed = True
            print(f"[ERROR] failed: {rel_dir}/{image_path.name}", file=sys.stderr)
            print(summarize_output(result.stdout), file=sys.stderr)
            break
        if not dir_failed and all(is_image_complete(output_dir, image) for image in image_paths):
            (output_dir / COMPLETE_MARKER).write_text("ok\n", encoding="utf-8")

    print(f"OCR engine: {dataset.ocr_engine}")
    print(f"Output OCR root: {dataset.ocr_root}")
    return 1 if failures else 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run OCR for a configured dataset.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--dataset", default="default")
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    parser.add_argument("--ocr-engine", choices=("ndlkotenocr-lite", "ndlocr-lite"), default=None)
    parser.add_argument("--viz", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--limit", type=int, default=0)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    dataset = load_config(args.config, args.dataset)
    return run_ocr(dataset, args.python, args.device, args.viz, args.force, args.limit, args.ocr_engine)


if __name__ == "__main__":
    raise SystemExit(main())
