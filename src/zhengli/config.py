"""Persistent application configuration and taxonomy store."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from zhengli.taxonomy import Language, TaxonomyConfig, default_taxonomy, get_taxonomy_preset
from zhengli.utils import validate_offline_url

DEFAULT_PROJECT_MARKERS = [
    ".git",
    ".hg",
    ".svn",
    "package.json",
    "pyproject.toml",
    "Cargo.toml",
    "go.mod",
    "composer.json",
    "pom.xml",
    "build.gradle",
    "CMakeLists.txt",
    "*.sln",
    "*.xcodeproj",
    "*.prproj",
    "*.aep",
    "*.drp",
    "*.unity",
    "*.uproject",
]

DEFAULT_IGNORE_DIRS = [
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".git",
    ".hg",
    ".svn",
    ".idea",
    ".vscode",
    ".zhengli",
    ".zhengli-disk",
    ".zhengli-quarantine",
    "$RECYCLE.BIN",
    "System Volume Information",
    "Windows",
    "Program Files",
    "Program Files (x86)",
    "ProgramData",
    "AppData",
    "steamapps",
    "_Duplicates",
    "_重复文件",
    "_NeedsReview",
    "_待确认",
]

DEFAULT_IGNORE_FILE_GLOBS = [
    "*.crdownload",
    "*.part",
    "*.tmp",
    "*.download",
    "~$*",
    "*.zhengli_tmp",
    "desktop.ini",
    "thumbs.db",
    ".DS_Store",
]


class AppSettings(BaseModel):
    ui_language: Language = "zh-CN"
    output_language: Language = "zh-CN"
    destination_root: str = ""
    default_action: Literal["move", "copy"] = "move"
    cleanup_empty_dirs: bool = False

    # Local LLM / VLM backend (Niko1221/Strata default, strict offline-only)
    ai_provider: Literal["strata", "openai_compat"] = "strata"
    ai_base_url: str = "http://127.0.0.1:8080/v1"
    ai_api_key: str = ""
    ai_model: str = "Qwen4-35B-A3B"
    ai_text_model: str = ""  # Empty = reuse loaded Strata multimodal model
    ai_thinking: bool = False  # Disable reasoning tokens by default for fast JSON classification
    ai_allow_lan: bool = False
    ai_timeout_sec: float = Field(default=180.0, ge=5.0, le=600.0)
    ai_concurrency: int = Field(default=1, ge=1, le=8)
    ai_throttle_ms: int = Field(default=0, ge=0, le=10000)

    # Native Niko1221/Strata engine launch parameters
    strata_profile_path: str = ""  # Optional explicit path to a Strata profile JSON (takes precedence)
    strata_family: str = "qwen4-35b-a3b"
    strata_quant: str = "UD-IQ4_XS"
    strata_vision: Literal["on", "gpu", "cpu", "off"] = "on"
    strata_context: str = "32k"
    strata_parallel: int = Field(default=1, ge=1, le=16)
    strata_preset: str = ""
    strata_data_dir: str = "D:\\Strata-data"
    strata_offline: bool = True
    strata_auto_stop_enabled: bool = False
    strata_auto_stop_minutes: int = Field(default=15, ge=1, le=720)

    # Stratified resource/asset classification speed pipeline
    analysis_profile: Literal["fast", "balanced", "deep"] = "fast"
    fast_image_dim: int = Field(default=640, ge=256, le=1536)
    asset_fast_rules: bool = True
    reuse_near_dup_classification: bool = True
    near_dup_reuse_distance: int = Field(default=3, ge=0, le=8)
    auto_escalate_low_conf: bool = True
    text_batch_size: int = Field(default=6, ge=1, le=16)
    prefetch_workers: int = Field(default=4, ge=1, le=12)
    enable_local_ocr: bool = True
    ocr_fast_route: bool = True
    lazy_full_hash: bool = True
    db_batch_size: int = Field(default=50, ge=1, le=500)

    # Multimodal extraction settings
    max_image_dim: int = Field(default=1024, ge=256, le=2048)
    thumb_dim: int = Field(default=384, ge=128, le=768)
    video_keyframes: int = Field(default=6, ge=1, le=9)
    scanned_pdf_pages: int = Field(default=2, ge=1, le=4)
    doc_text_chars: int = Field(default=3500, ge=500, le=12000)

    # Automation, dedup & privacy
    default_confidence_threshold: float = Field(default=0.85, ge=0.0, le=1.0)
    phash_threshold: int = Field(default=8, ge=0, le=24)
    watcher_debounce_sec: float = Field(default=3.0, ge=0.5, le=60.0)
    blur_sensitive_thumbnails: bool = False
    hold_sensitive_from_automove: bool = True

    # Disk memory & timestamp preservation
    preserve_mtime: bool = True
    preserve_ctime: bool = True
    disk_checkpoint_enabled: bool = True

    # Built-in Harness maturity settings (v0.7)
    harness_auto_memory: bool = True
    harness_auto_skills: bool = True
    harness_mask_sensitive: bool = False
    harness_context_window: int = Field(default=32768, ge=8192, le=262144)
    harness_compact_ratio: float = Field(default=0.75, ge=0.4, le=0.92)

    # Lightweight multimodal semantic engine (v0.9: SigLIP2 + BGE-small-zh ONNX + sqlite-vec)
    semantic_enabled: bool = True
    semantic_device_policy: Literal["auto", "cpu", "dml"] = "auto"
    semantic_models_dir: str = ""
    semantic_mirror_url: str = "https://hf-mirror.com"
    semantic_idle_unload_minutes: int = Field(default=5, ge=1, le=120)
    semantic_min_free_vram_mb: int = Field(default=1800, ge=512, le=8192)
    semantic_pass3s_enabled: bool = True
    semantic_similarity_threshold: float = Field(default=0.88, ge=0.70, le=0.99)
    visual_tagger_backend: Literal["siglip_onnx", "grid_vlm"] = "siglip_onnx"

    # Project & ignore guards
    project_policy: Literal["skip", "move_whole"] = "skip"
    project_markers: list[str] = Field(default_factory=lambda: list(DEFAULT_PROJECT_MARKERS))
    ignore_dir_names: list[str] = Field(default_factory=lambda: list(DEFAULT_IGNORE_DIRS))
    ignore_file_globs: list[str] = Field(default_factory=lambda: list(DEFAULT_IGNORE_FILE_GLOBS))

    @field_validator("ai_base_url")
    @classmethod
    def _clean_url(cls, v: str) -> str:
        return (v or "").strip().rstrip("/")

    def validate_endpoints(self) -> None:
        """Raise ValueError if AI endpoint violates the strict offline guardrail."""
        validate_offline_url(self.ai_base_url, allow_lan=self.ai_allow_lan)


class ConfigStore:
    """Manages data directory, settings.json, and taxonomy.json."""

    def __init__(self, data_dir: Path | None = None) -> None:
        if data_dir is not None:
            self.data_dir = Path(data_dir).resolve()
        elif env_dir := os.environ.get("ZHENGLI_DATA_DIR"):
            self.data_dir = Path(env_dir).resolve()
        else:
            self.data_dir = (Path.cwd() / ".zhengli").resolve()

        self.thumbs_dir = self.data_dir / "thumbnails"
        self.backups_dir = self.data_dir / "backups"
        self.skills_dir = self.data_dir / "skills"
        self.models_dir = self.data_dir / "models"
        self.db_path = self.data_dir / "zhengli.db"
        self.settings_path = self.data_dir / "settings.json"
        self.taxonomy_path = self.data_dir / "taxonomy.json"
        self.mcp_config_path = self.data_dir / "mcp_servers.json"

        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.thumbs_dir.mkdir(parents=True, exist_ok=True)
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        self.models_dir.mkdir(parents=True, exist_ok=True)

    def resolve_semantic_models_dir(self, settings: AppSettings | None = None) -> Path:
        """Resolve configured custom semantic models dir or default `<data_dir>/models`."""
        cfg = settings if settings is not None else self.load_settings()
        raw = str(getattr(cfg, "semantic_models_dir", "") or "").strip()
        if raw:
            return Path(os.path.realpath(os.path.abspath(raw)))
        return self.models_dir

    def load_settings(self) -> AppSettings:
        if not self.settings_path.exists():
            settings = AppSettings()
            self.save_settings(settings)
            return settings
        data = json.loads(self.settings_path.read_text(encoding="utf-8"))
        migrated = False
        if data.get("ai_provider") == "ollama":
            data["ai_provider"] = "strata"
            if str(data.get("ai_base_url", "")).rstrip("/") in (
                "",
                "http://127.0.0.1:11434",
                "http://localhost:11434",
            ):
                data["ai_base_url"] = "http://127.0.0.1:8080/v1"
            if data.get("ai_model") in ("", "qwen2.5vl:7b", "qwen3-vl:8b"):
                data["ai_model"] = "Qwen4-35B-A3B"
            data.pop("ai_keep_alive", None)
            migrated = True
        ignore_dirs = data.get("ignore_dir_names")
        if isinstance(ignore_dirs, list) and ".zhengli" in ignore_dirs:
            for required_dir in (".zhengli-disk", ".zhengli-quarantine"):
                if required_dir not in ignore_dirs:
                    ignore_dirs.append(required_dir)
                    migrated = True
        settings = AppSettings.model_validate(data)
        settings.validate_endpoints()
        if migrated:
            self.save_settings(settings)
        return settings

    def save_settings(self, settings: AppSettings) -> AppSettings:
        settings.validate_endpoints()
        tmp = self.settings_path.with_suffix(".json.tmp")
        tmp.write_text(settings.model_dump_json(indent=2), encoding="utf-8")
        os.replace(tmp, self.settings_path)
        return settings

    def load_taxonomy(self) -> TaxonomyConfig:
        if not self.taxonomy_path.exists():
            taxonomy = default_taxonomy()
            self.save_taxonomy(taxonomy)
            return taxonomy
        data = json.loads(self.taxonomy_path.read_text(encoding="utf-8"))
        return TaxonomyConfig.model_validate(data)

    def save_taxonomy(self, taxonomy: TaxonomyConfig) -> TaxonomyConfig:
        tmp = self.taxonomy_path.with_suffix(".json.tmp")
        tmp.write_text(taxonomy.model_dump_json(indent=2), encoding="utf-8")
        os.replace(tmp, self.taxonomy_path)
        return taxonomy

    def reset_taxonomy(self) -> TaxonomyConfig:
        taxonomy = default_taxonomy()
        return self.save_taxonomy(taxonomy)

    def apply_taxonomy_preset(self, preset_id: str) -> TaxonomyConfig:
        taxonomy = get_taxonomy_preset(preset_id)
        return self.save_taxonomy(taxonomy)
