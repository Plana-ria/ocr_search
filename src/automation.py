from __future__ import annotations

import subprocess
import shutil
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .config import DatasetConfig
from .ocr_batch import cleanup_image_output, image_files_in_dir, is_image_complete, is_image_file, summarize_output
from .pdf_render import page_filename, pdf_page_count, render_pdf_pages
from .prepare import IMAGE_EXTENSIONS, is_pdf_file


LogCallback = Callable[[str], None]


@dataclass
class JobState:
    running: bool = False
    finished: bool = False
    ok: bool | None = None
    started_at: float | None = None
    finished_at: float | None = None
    message: str = "待機中です。"
    logs: list[str] = field(default_factory=list)
    summary: dict[str, int] = field(default_factory=dict)

    def snapshot(self) -> dict[str, object]:
        return {
            "running": self.running,
            "finished": self.finished,
            "ok": self.ok,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "message": self.message,
            "logs": self.logs[-300:],
            "summary": self.summary,
        }


class AutomationRunner:
    def __init__(self, dataset: DatasetConfig, on_finish: Callable[[], None] | None = None) -> None:
        self.base_dataset = dataset
        self._on_finish = on_finish
        self._lock = threading.Lock()
        self._state = JobState()

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            return self._state.snapshot()

    def start(
        self,
        *,
        dpi: int = 300,
        image_format: str = "jpg",
        device: str = "cpu",
        ocr_engine: str = "ndlkotenocr-lite",
        target_path: str = "",
        target_paths: list[str] | None = None,
        force: bool = False,
        python: str = sys.executable,
    ) -> tuple[bool, str]:
        with self._lock:
            if self._state.running:
                return False, "すでに自動処理を実行中です。"
            self._state = JobState(running=True, started_at=time.time(), message="自動処理を開始しました。")
        thread = threading.Thread(
            target=self._run,
            kwargs={
                "dpi": dpi,
                "image_format": image_format,
                "device": device,
                "ocr_engine": ocr_engine,
                "target_path": target_path,
                "target_paths": list(target_paths or []),
                "force": force,
                "python": python,
            },
            daemon=True,
        )
        thread.start()
        return True, "自動処理を開始しました。"

    def _log(self, message: str) -> None:
        with self._lock:
            self._state.message = message
            self._state.logs.append(message)

    def _finish(self, ok: bool, message: str, summary: dict[str, int]) -> None:
        with self._lock:
            self._state.running = False
            self._state.finished = True
            self._state.ok = ok
            self._state.finished_at = time.time()
            self._state.message = message
            self._state.summary = summary
            self._state.logs.append(message)
        if self._on_finish:
            self._on_finish()

    def _run(self, *, dpi: int, image_format: str, device: str, ocr_engine: str, target_path: str, target_paths: list[str], force: bool, python: str) -> None:
        summary: dict[str, int] = {}
        try:
            dataset = self.base_dataset.with_ocr_engine(ocr_engine)
            dataset.source_root.mkdir(parents=True, exist_ok=True)
            dataset.image_root.mkdir(parents=True, exist_ok=True)
            dataset.ocr_root.mkdir(parents=True, exist_ok=True)
            self._log(f"OCRエンジン: {ocr_engine}")
            selected_targets = target_paths or ([target_path] if target_path else [])
            self._log(f"対象: {', '.join(selected_targets) if selected_targets else 'すべて'}")
            self._log(f"上書き処理: {'有効' if force else '無効'}")
            sources = selected_source_files(dataset, target_path, selected_targets)
            image_summary = sync_images(dataset, dpi=dpi, image_format=image_format, sources=sources, force=force, log=self._log)
            summary.update({f"image_{key}": value for key, value in image_summary.items()})
            image_paths = selected_image_paths(dataset, sources)
            ocr_summary = sync_ocr(dataset, python=python, device=device, image_paths=image_paths, force=force, log=self._log)
            summary.update({f"ocr_{key}": value for key, value in ocr_summary.items()})
        except Exception as exc:
            self._finish(False, f"自動処理に失敗しました: {exc}", summary)
            return
        failed = summary.get("image_failed", 0) + summary.get("ocr_failed", 0)
        if failed:
            self._finish(
                False,
                f"自動処理は完了しましたが、{failed}件の失敗があります。"
                "対象の画像・ページにテキストが含まれていない、またはOCRが文字領域を検出できなかった可能性があります。"
                "詳しくは処理ログで失敗したファイルを確認してください。",
                summary,
            )
            return
        self._finish(True, "自動処理が完了しました。", summary)


def source_files(source_root: Path) -> list[Path]:
    return [
        path
        for path in sorted(source_root.rglob("*"))
        if path.is_file() and (is_pdf_file(path) or path.suffix.lower() in IMAGE_EXTENSIONS)
    ]


def resolve_source_target(dataset: DatasetConfig, target_path: str) -> Path:
    raw_target = target_path.strip().strip('"').strip("'")
    source_root = dataset.source_root.resolve()
    if not raw_target:
        return source_root
    normalized = raw_target.replace("\\", "/")
    raw_path = Path(normalized).expanduser()
    candidate = raw_path.resolve() if raw_path.is_absolute() else (source_root / raw_path).resolve()
    try:
        candidate.relative_to(source_root)
    except ValueError as exc:
        raise ValueError(f"対象パスはsource_root配下を指定してください: {target_path}") from exc
    if not candidate.exists():
        raise FileNotFoundError(f"対象パスが見つかりません: {target_path}")
    return candidate


def selected_source_files(dataset: DatasetConfig, target_path: str = "", target_paths: list[str] | None = None) -> list[Path]:
    raw_targets = [path for path in (target_paths or []) if str(path).strip()]
    if not raw_targets:
        raw_targets = [target_path] if target_path.strip() else []
    if not raw_targets:
        return source_files(dataset.source_root)

    collected: list[Path] = []
    seen: set[Path] = set()
    for raw_target in raw_targets:
        target = resolve_source_target(dataset, raw_target)
        if target.is_dir():
            for path in source_files(target):
                if path not in seen:
                    seen.add(path)
                    collected.append(path)
            continue
        if target.is_file() and (is_pdf_file(target) or target.suffix.lower() in IMAGE_EXTENSIONS):
            if target not in seen:
                seen.add(target)
                collected.append(target)
            continue
        raise ValueError(f"PDFまたは画像ファイルを指定してください: {target}")
    return collected


def expected_pdf_images(pdf_path: Path, dataset: DatasetConfig, image_format: str) -> list[Path] | None:
    page_count = pdf_page_count(pdf_path)
    rel = pdf_path.relative_to(dataset.source_root)
    output_dir = dataset.image_root / rel.parent / pdf_path.stem
    return [output_dir / page_filename(page, page_count, image_format) for page in range(1, page_count + 1)]


def convert_pdf(
    pdf_path: Path,
    output_dir: Path,
    dpi: int,
    image_format: str,
    log: LogCallback,
    pages_to_copy: set[int] | None = None,
) -> dict[int, Path]:
    result_paths = render_pdf_pages(
        pdf_path,
        output_dir,
        dpi=dpi,
        image_format=image_format,
        pages_to_render=pages_to_copy,
    )
    log(f"PDF画像を生成しました: {pdf_path.name}")
    return result_paths


def sync_pdf_images(pdf_path: Path, dataset: DatasetConfig, dpi: int, image_format: str, force: bool, log: LogCallback) -> tuple[int, int]:
    rel = pdf_path.relative_to(dataset.source_root)
    output_dir = dataset.image_root / rel.parent / pdf_path.stem
    expected = expected_pdf_images(pdf_path, dataset, image_format)
    pages_to_copy: set[int] | None = None
    if force:
        log(f"画像を上書き生成します: {rel}")
    elif expected is not None:
        missing = [path for path in expected if not path.is_file()]
        if not missing:
            log(f"画像は最新です: {rel}")
            return 0, 1
        pages_to_copy = {int(path.stem.removeprefix("page-")) for path in missing}
    elif any(output_dir.glob(f"page-*.{image_format}")):
        log(f"画像は存在します: {rel}")
        return 0, 1

    generated_paths = convert_pdf(pdf_path, output_dir, dpi, image_format, log, pages_to_copy)
    generated = len(generated_paths)
    log(f"画像生成完了: {rel} ({generated} page)")
    return generated, 0


def image_destination(image_path: Path, dataset: DatasetConfig) -> Path:
    rel = image_path.relative_to(dataset.source_root)
    return dataset.image_root / rel


def sync_source_image(image_path: Path, dataset: DatasetConfig, force: bool, log: LogCallback) -> tuple[int, int]:
    rel = image_path.relative_to(dataset.source_root)
    destination = image_destination(image_path, dataset)
    if destination.is_file() and not force:
        log(f"画像は最新です: {rel}")
        return 0, 1
    existed = destination.is_file()
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(image_path, destination)
    log(f"画像を{'上書きコピー' if force and existed else 'コピー'}しました: {rel}")
    return 1, 0


def sync_images(dataset: DatasetConfig, *, dpi: int, image_format: str, sources: list[Path] | None = None, force: bool = False, log: LogCallback) -> dict[str, int]:
    created = 0
    skipped = 0
    failed = 0
    selected_sources = sources if sources is not None else source_files(dataset.source_root)
    if not selected_sources:
        log(f"PDFまたは画像が見つかりません: {dataset.source_root}")
        return {"created": created, "skipped": skipped, "failed": failed}
    for index, source in enumerate(selected_sources, start=1):
        log(f"画像準備中 {index}/{len(selected_sources)}: {source.relative_to(dataset.source_root)}")
        try:
            if is_pdf_file(source):
                made, kept = sync_pdf_images(source, dataset, dpi, image_format, force, log)
            else:
                made, kept = sync_source_image(source, dataset, force, log)
            created += made
            skipped += kept
        except Exception as exc:
            failed += 1
            log(f"画像準備失敗: {source.relative_to(dataset.source_root)}: {exc}")
    return {"created": created, "skipped": skipped, "failed": failed}


def pdf_image_dir(pdf_path: Path, dataset: DatasetConfig) -> Path:
    rel = pdf_path.relative_to(dataset.source_root)
    return dataset.image_root / rel.parent / pdf_path.stem


def selected_image_paths(dataset: DatasetConfig, sources: list[Path] | None = None) -> list[Path]:
    if sources is None:
        return [path for path in sorted(dataset.image_root.rglob("*")) if is_image_file(path)]
    paths: list[Path] = []
    for source in sources:
        if is_pdf_file(source):
            image_dir = pdf_image_dir(source, dataset)
            paths.extend(path for path in sorted(image_dir.glob("*")) if is_image_file(path))
        else:
            destination = image_destination(source, dataset)
            if is_image_file(destination):
                paths.append(destination)
    return sorted(set(paths))


def sync_ocr(dataset: DatasetConfig, *, python: str, device: str, image_paths: list[Path] | None = None, force: bool = False, log: LogCallback) -> dict[str, int]:
    repo_root = dataset.ocr_repo_root()
    if repo_root is None:
        raise RuntimeError(f"{dataset.ocr_engine} root is not set in the dataset config.")
    src_root = repo_root / "src"
    ocr_entry = src_root / "ocr.py"
    if not ocr_entry.is_file():
        raise RuntimeError(f"ocr.py does not exist: {ocr_entry}")

    created = 0
    skipped = 0
    failed = 0
    selected_images = image_paths if image_paths is not None else [path for path in sorted(dataset.image_root.rglob("*")) if is_image_file(path)]
    if not selected_images:
        log(f"OCR対象画像が見つかりません: {dataset.image_root}")
        return {"created": created, "skipped": skipped, "failed": failed}

    for index, image_path in enumerate(selected_images, start=1):
        rel = image_path.relative_to(dataset.image_root)
        output_dir = dataset.ocr_root / rel.parent
        output_dir.mkdir(parents=True, exist_ok=True)
        if is_image_complete(output_dir, image_path) and not force:
            skipped += 1
            log(f"OCRは最新です {index}/{len(selected_images)}: {rel}")
            continue
        if force:
            log(f"OCRを上書き実行します {index}/{len(selected_images)}: {rel}")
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
        log(f"OCR実行中 {index}/{len(selected_images)}: {rel}")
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
            created += 1
            log(f"OCR完了: {rel}")
            continue
        failed += 1
        log(f"OCR失敗: {rel}\n{summarize_output(result.stdout)}")

    for image_dir in sorted({path.parent for path in selected_images}):
        rel_dir = image_dir.relative_to(dataset.image_root)
        output_dir = dataset.ocr_root / rel_dir
        images = image_files_in_dir(image_dir)
        if images and all(is_image_complete(output_dir, image) for image in images):
            (output_dir / ".ocr_complete").write_text("ok\n", encoding="utf-8")
    return {"created": created, "skipped": skipped, "failed": failed}
