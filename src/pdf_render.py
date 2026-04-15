from __future__ import annotations

from pathlib import Path


def _load_pdfium():
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:
        raise RuntimeError(
            "pypdfium2 is required for PDF rendering. Install dependencies with: "
            "python3 -m pip install -r requirements.txt"
        ) from exc
    return pdfium


def pdf_page_count(pdf_path: Path) -> int:
    pdfium = _load_pdfium()
    document = pdfium.PdfDocument(str(pdf_path))
    try:
        return len(document)
    finally:
        document.close()


def page_filename(page_number: int, page_count: int, extension: str) -> str:
    width = max(3, len(str(page_count)))
    return f"page-{page_number:0{width}d}.{extension}"


def render_pdf_pages(
    pdf_path: Path,
    output_dir: Path,
    *,
    dpi: int,
    image_format: str,
    pages_to_render: set[int] | None = None,
) -> dict[int, Path]:
    pdfium = _load_pdfium()
    output_dir.mkdir(parents=True, exist_ok=True)
    document = pdfium.PdfDocument(str(pdf_path))
    rendered: dict[int, Path] = {}
    scale = max(dpi, 1) / 72
    extension = "jpg" if image_format == "jpg" else image_format
    page_count = len(document)

    try:
        for page_index in range(page_count):
            page_number = page_index + 1
            if pages_to_render is not None and page_number not in pages_to_render:
                continue

            page = document[page_index]
            try:
                bitmap = page.render(scale=scale)
                image = bitmap.to_pil()
                target = output_dir / page_filename(page_number, page_count, extension)
                if image_format == "jpg":
                    if image.mode not in {"RGB", "L"}:
                        image = image.convert("RGB")
                    image.save(target, format="JPEG", quality=95)
                else:
                    image.save(target, format="PNG")
                rendered[page_number] = target
            finally:
                page.close()
    finally:
        document.close()

    return rendered
