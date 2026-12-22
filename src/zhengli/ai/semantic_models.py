"""Registry and resumable HF-Mirror downloader for lightweight ONNX semantic models (v0.9)."""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

DEFAULT_MIRROR_URL = "https://hf-mirror.com"


@dataclass(frozen=True)
class ModelFileSpec:
    rel_path: str
    expected_bytes: int = 0
    required: bool = True


@dataclass(frozen=True)
class SemanticModelSpec:
    model_id: str
    display_name_zh: str
    display_name_en: str
    repo_id: str
    subdir: str
    embedding_dim: int
    files: tuple[ModelFileSpec, ...]
    vision_fallbacks: tuple[str, ...] = ()
    text_fallbacks: tuple[str, ...] = ()
    doc_fallbacks: tuple[str, ...] = ()


SEMANTIC_MODEL_SPECS: dict[str, SemanticModelSpec] = {
    "siglip2": SemanticModelSpec(
        model_id="siglip2",
        display_name_zh="SigLIP2 多语种图文模型 (ONNX)",
        display_name_en="SigLIP2 Multilingual Vision-Text (ONNX)",
        repo_id="onnx-community/siglip2-base-patch16-224-ONNX",
        subdir="siglip2-base-patch16-224",
        embedding_dim=768,
        files=(
            ModelFileSpec("onnx/vision_model_fp16.onnx", 186_000_000, required=True),
            ModelFileSpec("onnx/text_model_quantized.onnx", 283_400_000, required=True),
            ModelFileSpec("tokenizer.json", 34_400_000, required=True),
            ModelFileSpec("config.json", 1_000, required=False),
            ModelFileSpec("preprocessor_config.json", 500, required=False),
            ModelFileSpec("tokenizer_config.json", 2_000, required=False),
        ),
        vision_fallbacks=(
            "onnx/vision_model_fp16.onnx",
            "onnx/vision_model.onnx",
            "onnx/vision_model_int8.onnx",
            "onnx/vision_model_quantized.onnx",
        ),
        text_fallbacks=(
            "onnx/text_model_quantized.onnx",
            "onnx/text_model_int8.onnx",
            "onnx/text_model_fp16.onnx",
            "onnx/text_model.onnx",
        ),
    ),
    "bge_zh": SemanticModelSpec(
        model_id="bge_zh",
        display_name_zh="BGE-small-zh-v1.5 中文文档模型 (ONNX)",
        display_name_en="BGE-small-zh-v1.5 Chinese Document (ONNX)",
        repo_id="Xenova/bge-small-zh-v1.5",
        subdir="bge-small-zh-v1.5",
        embedding_dim=512,
        files=(
            ModelFileSpec("onnx/model.onnx", 94_900_000, required=True),
            ModelFileSpec("tokenizer.json", 440_000, required=True),
            ModelFileSpec("config.json", 1_000, required=False),
            ModelFileSpec("tokenizer_config.json", 1_000, required=False),
        ),
        doc_fallbacks=(
            "onnx/model.onnx",
            "onnx/model_fp16.onnx",
            "onnx/model_quantized.onnx",
            "onnx/model_int8.onnx",
        ),
    ),
}


def resolve_model_dir(models_dir: Path, model_id: str) -> Path:
    """Resolve model directory, tolerating direct flat folders when users import manually."""
    spec = SEMANTIC_MODEL_SPECS[model_id]
    base = Path(os.path.realpath(os.path.abspath(str(models_dir))))
    nested = base / spec.subdir
    if nested.exists():
        return nested
    # Also accept `<models_dir>/<model_id>` if user named folder by short id.
    short_dir = base / model_id
    if short_dir.exists():
        return short_dir
    return nested


def _find_first_existing(model_dir: Path, rel_paths: tuple[str, ...]) -> Path | None:
    for rel in rel_paths:
        cand = model_dir / rel
        if cand.is_file() and cand.stat().st_size > 0:
            return cand
        # Also allow user dropping ONNX directly in model_dir root without `onnx/`.
        flat = model_dir / Path(rel).name
        if flat.is_file() and flat.stat().st_size > 0:
            return flat
    return None


def resolve_model_artifacts(models_dir: Path, model_id: str) -> dict[str, Path | None]:
    """Return resolved artifact file paths for a given model_id."""
    spec = SEMANTIC_MODEL_SPECS[model_id]
    mdir = resolve_model_dir(models_dir, model_id)
    tok = _find_first_existing(mdir, ("tokenizer.json",))
    if model_id == "siglip2":
        return {
            "dir": mdir,
            "vision_onnx": _find_first_existing(mdir, spec.vision_fallbacks),
            "text_onnx": _find_first_existing(mdir, spec.text_fallbacks),
            "doc_onnx": None,
            "tokenizer": tok,
        }
    return {
        "dir": mdir,
        "vision_onnx": None,
        "text_onnx": None,
        "doc_onnx": _find_first_existing(mdir, spec.doc_fallbacks),
        "tokenizer": tok,
    }


def _dir_total_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    for root, _dirs, files in os.walk(path):
        for fn in files:
            if fn.endswith(".part"):
                continue
            try:
                total += (Path(root) / fn).stat().st_size
            except OSError:
                continue
    return total


def get_models_status(models_dir: Path) -> dict[str, Any]:
    """Inspect local availability for all registered ONNX semantic models."""
    base = Path(os.path.realpath(os.path.abspath(str(models_dir))))
    out: dict[str, Any] = {
        "models_dir": str(base),
        "models": {},
        "all_ready": True,
        "any_ready": False,
    }
    for model_id, spec in SEMANTIC_MODEL_SPECS.items():
        art = resolve_model_artifacts(base, model_id)
        mdir = art["dir"] or (base / spec.subdir)
        missing: list[str] = []
        if model_id == "siglip2":
            if art["vision_onnx"] is None:
                missing.append("onnx/vision_model_fp16.onnx")
            if art["text_onnx"] is None:
                missing.append("onnx/text_model_quantized.onnx")
            if art["tokenizer"] is None:
                missing.append("tokenizer.json")
        else:
            if art["doc_onnx"] is None:
                missing.append("onnx/model.onnx")
            if art["tokenizer"] is None:
                missing.append("tokenizer.json")

        ready = len(missing) == 0
        if ready:
            out["any_ready"] = True
        else:
            out["all_ready"] = False

        out["models"][model_id] = {
            "model_id": model_id,
            "display_name_zh": spec.display_name_zh,
            "display_name_en": spec.display_name_en,
            "repo_id": spec.repo_id,
            "embedding_dim": spec.embedding_dim,
            "ready": ready,
            "missing_files": missing,
            "total_bytes": _dir_total_bytes(mdir),
            "expected_bytes": sum(f.expected_bytes for f in spec.files),
            "dir_path": str(mdir),
            "vision_onnx": str(art["vision_onnx"]) if art["vision_onnx"] else "",
            "text_onnx": str(art["text_onnx"]) if art["text_onnx"] else "",
            "doc_onnx": str(art["doc_onnx"]) if art["doc_onnx"] else "",
            "tokenizer": str(art["tokenizer"]) if art["tokenizer"] else "",
        }
    return out


class SemanticModelDownloader:
    """Thread-safe resumable HF-Mirror downloader using HTTP Range `.part` files."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._state: dict[str, Any] = {
            "state": "idle",
            "model_ids": [],
            "mirror_url": DEFAULT_MIRROR_URL,
            "models_dir": "",
            "current_file": "",
            "downloaded_bytes": 0,
            "total_bytes": 0,
            "progress_pct": 0.0,
            "error": "",
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def cancel(self) -> dict[str, Any]:
        self._cancel_event.set()
        with self._lock:
            if self._state["state"] == "downloading":
                self._state["state"] = "cancelled"
            return dict(self._state)

    def start(
        self,
        model_ids: list[str] | None,
        models_dir: Path,
        mirror_url: str = DEFAULT_MIRROR_URL,
    ) -> dict[str, Any]:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return dict(self._state)
            selected = [m for m in (model_ids or list(SEMANTIC_MODEL_SPECS.keys())) if m in SEMANTIC_MODEL_SPECS]
            if not selected:
                raise ValueError("No valid semantic model_ids provided")
            clean_mirror = (mirror_url or DEFAULT_MIRROR_URL).strip().rstrip("/")
            target_dir = Path(os.path.realpath(os.path.abspath(str(models_dir))))
            target_dir.mkdir(parents=True, exist_ok=True)
            total_est = sum(
                f.expected_bytes for mid in selected for f in SEMANTIC_MODEL_SPECS[mid].files
            )
            self._cancel_event.clear()
            self._state = {
                "state": "downloading",
                "model_ids": selected,
                "mirror_url": clean_mirror,
                "models_dir": str(target_dir),
                "current_file": "",
                "downloaded_bytes": 0,
                "total_bytes": total_est,
                "progress_pct": 0.0,
                "error": "",
            }
            self._thread = threading.Thread(
                target=self._run,
                args=(selected, target_dir, clean_mirror),
                name="zhengli-model-downloader",
                daemon=True,
            )
            self._thread.start()
            return dict(self._state)

    def _download_file(
        self,
        client: httpx.Client,
        url: str,
        dest: Path,
        expected_bytes: int,
        base_downloaded: int,
        total_bytes: int,
    ) -> int:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.is_file() and dest.stat().st_size > 0:
            size_now = dest.stat().st_size
            # Skip already downloaded files (allow small variance for metadata json estimates).
            if expected_bytes <= 10_000 or size_now >= int(expected_bytes * 0.9):
                return size_now

        part = dest.with_name(dest.name + ".part")
        resume_from = part.stat().st_size if part.is_file() else 0
        headers: dict[str, str] = {}
        if resume_from > 0:
            headers["Range"] = f"bytes={resume_from}-"

        with client.stream("GET", url, headers=headers) as resp:
            if resp.status_code == 416 and resume_from > 0:
                os.replace(part, dest)
                return dest.stat().st_size
            resp.raise_for_status()
            is_partial = resp.status_code == 206 and resume_from > 0
            mode = "ab" if is_partial else "wb"
            written = resume_from if is_partial else 0
            with open(part, mode) as fh:
                for chunk in resp.iter_bytes(chunk_size=1024 * 256):
                    if self._cancel_event.is_set():
                        return written
                    if not chunk:
                        continue
                    fh.write(chunk)
                    written += len(chunk)
                    with self._lock:
                        cur_total = max(total_bytes, base_downloaded + written, 1)
                        self._state["downloaded_bytes"] = base_downloaded + written
                        self._state["total_bytes"] = cur_total
                        self._state["progress_pct"] = round(
                            min(99.9, ((base_downloaded + written) / cur_total) * 100.0), 1
                        )
        if not self._cancel_event.is_set():
            os.replace(part, dest)
            return dest.stat().st_size
        return written

    def _run(self, selected: list[str], target_dir: Path, mirror_url: str) -> None:
        base_downloaded = 0
        total_est = max(
            1, sum(f.expected_bytes for mid in selected for f in SEMANTIC_MODEL_SPECS[mid].files)
        )
        # External model downloads may honor user system proxy / default env.
        try:
            with httpx.Client(follow_redirects=True, timeout=60.0) as client:
                for mid in selected:
                    spec = SEMANTIC_MODEL_SPECS[mid]
                    model_dir = target_dir / spec.subdir
                    model_dir.mkdir(parents=True, exist_ok=True)
                    for fspec in spec.files:
                        if self._cancel_event.is_set():
                            with self._lock:
                                self._state["state"] = "cancelled"
                                self._state["current_file"] = ""
                            return
                        rel = fspec.rel_path
                        url = f"{mirror_url}/{spec.repo_id}/resolve/main/{rel}"
                        dest = model_dir / rel
                        with self._lock:
                            self._state["current_file"] = f"{mid}/{rel}"
                        try:
                            got = self._download_file(
                                client,
                                url,
                                dest,
                                fspec.expected_bytes,
                                base_downloaded,
                                total_est,
                            )
                        except Exception:
                            if not fspec.required:
                                continue
                            raise
                        base_downloaded += got
                        with self._lock:
                            self._state["downloaded_bytes"] = base_downloaded
                            cur_total = max(total_est, base_downloaded)
                            self._state["total_bytes"] = cur_total
                            self._state["progress_pct"] = round(
                                min(99.9, (base_downloaded / cur_total) * 100.0), 1
                            )
            if self._cancel_event.is_set():
                with self._lock:
                    self._state["state"] = "cancelled"
                    self._state["current_file"] = ""
                return
            with self._lock:
                self._state["state"] = "completed"
                self._state["current_file"] = ""
                self._state["progress_pct"] = 100.0
        except Exception as exc:
            with self._lock:
                self._state["state"] = "failed"
                self._state["error"] = f"{type(exc).__name__}: {exc}"
                self._state["current_file"] = ""


_SHARED_DOWNLOADER: SemanticModelDownloader | None = None
_DOWNLOADER_LOCK = threading.Lock()


def get_shared_model_downloader() -> SemanticModelDownloader:
    global _SHARED_DOWNLOADER
    with _DOWNLOADER_LOCK:
        if _SHARED_DOWNLOADER is None:
            _SHARED_DOWNLOADER = SemanticModelDownloader()
        return _SHARED_DOWNLOADER
