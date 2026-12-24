from __future__ import annotations

import json
import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any


DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "datasets.json"
SUPPORTED_OCR_ENGINES = {"ndlkotenocr-lite", "ndlocr-lite"}


@dataclass(frozen=True)
class DatasetConfig:
    name: str
    root: Path
    source_root: Path
    image_root: Path
    ocr_root: Path
    results_root: Path
    ndlkotenocr_root: Path | None = None
    ndlocr_root: Path | None = None
    ocr_engine: str = "ndlkotenocr-lite"

    @classmethod
    def from_mapping(cls, name: str, mapping: dict[str, Any], base_dir: Path) -> "DatasetConfig":
        root = _resolve_path(mapping.get("root", "."), base_dir)
        return cls(
            name=name,
            root=root,
            source_root=_resolve_path(mapping.get("source_root", root / "sources"), root),
            image_root=_resolve_path(mapping.get("image_root", root / "images"), root),
            ocr_root=_resolve_path(mapping.get("ocr_root", root / "ocr"), root),
            results_root=_resolve_path(mapping.get("results_root", root / "outputs" / "search_results"), root),
            ndlkotenocr_root=_optional_path(mapping.get("ndlkotenocr_root"), root),
            ndlocr_root=_optional_path(mapping.get("ndlocr_root"), root),
            ocr_engine=str(mapping.get("ocr_engine", "ndlkotenocr-lite")),
        )

    def ocr_repo_root(self, engine: str | None = None) -> Path | None:
        selected = engine or self.ocr_engine
        if selected == "ndlkotenocr-lite":
            return self.ndlkotenocr_root
        if selected == "ndlocr-lite":
            return self.ndlocr_root
        raise ValueError(f"Unsupported OCR engine: {selected}")

    def with_ocr_engine(self, engine: str | None = None) -> "DatasetConfig":
        selected = engine or self.ocr_engine
        if selected not in SUPPORTED_OCR_ENGINES:
            raise ValueError(f"Unsupported OCR engine: {selected}")
        ocr_base_root = self.ocr_root.parent if self.ocr_root.name in SUPPORTED_OCR_ENGINES else self.ocr_root
        return replace(self, ocr_engine=selected, ocr_root=ocr_base_root / selected)


def _resolve_path(value: str | Path, base_dir: Path) -> Path:
    path = Path(value).expanduser()
    if path.is_absolute():
        return path
    return (base_dir / path).resolve()


def _optional_path(value: str | Path | None, base_dir: Path) -> Path | None:
    if value in (None, ""):
        return None
    return _resolve_path(value, base_dir)


def load_config(config_path: str | Path = DEFAULT_CONFIG, dataset: str = "default") -> DatasetConfig:
    path = Path(config_path).expanduser().resolve()
    payload = json.loads(path.read_text(encoding="utf-8"))
    datasets = payload.get("datasets")
    if not isinstance(datasets, dict):
        raise ValueError(f"Config must contain a 'datasets' object: {path}")
    if dataset not in datasets:
        available = ", ".join(sorted(datasets)) or "(none)"
        raise KeyError(f"Dataset '{dataset}' is not defined in {path}. Available: {available}")
    if not isinstance(datasets[dataset], dict):
        raise ValueError(f"Dataset '{dataset}' must be an object.")
    config = DatasetConfig.from_mapping(dataset, datasets[dataset], path.parent)
    # Optional read-only corpus location. Keep application outputs in the project.
    override = os.environ.get("OCR_SEARCH_DATA_ROOT")
    if override:
        root = Path(override).expanduser().resolve()
        config = replace(config, root=root, source_root=root / "sources",
                         image_root=root / "images", ocr_root=root / "ocr")
    return config
