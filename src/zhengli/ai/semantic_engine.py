"""Smart-VRAM-yielding ONNX multimodal semantic engine (SigLIP2 + BGE-small-zh-v1.5, v0.9)."""

from __future__ import annotations

import gc
import io
import os
import re
import subprocess
import threading
import time
import weakref
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import numpy as np
from PIL import Image, ImageOps

from zhengli.ai.semantic_models import get_models_status, resolve_model_artifacts
from zhengli.ai.tag_normalizer import is_generic_camera_stem, normalize_tags
from zhengli.taxonomy import TaxonomyConfig
from zhengli.utils import to_long_path

if TYPE_CHECKING:
    from zhengli.config import AppSettings, ConfigStore

IMAGE_RESAMPLE = getattr(Image, "Resampling", Image).BILINEAR

# Bilingual visual attribute vocabulary for zero-shot multi-tag enrichment (SigLIP2).
VISUAL_TAG_VOCAB: tuple[tuple[str, str, str], ...] = (
    ("人像", "portrait", "a portrait photo of a person or face"),
    ("风景", "landscape", "a scenic outdoor landscape nature photo"),
    ("室内", "indoor", "an indoor interior room scene"),
    ("室外", "outdoor", "an outdoor daylight scene"),
    ("夜景", "night", "a night scene with artificial lights or dark sky"),
    ("航拍", "aerial", "an aerial drone top-down view"),
    ("海边", "beach", "ocean beach sunset water scenery"),
    ("山脉", "mountain", "mountains hills forest valley view"),
    ("城市建筑", "architecture", "city skyline buildings modern architecture"),
    ("街道", "street", "street view road cars urban scene"),
    ("美食", "food", "delicious food meal dish dining table"),
    ("咖啡饮品", "beverage", "coffee tea drink cup cafe"),
    ("宠物动物", "animal", "cute pet cat dog animal wildlife"),
    ("植物花卉", "plant", "flowers plants garden trees green leaves"),
    ("产品白底", "product", "clean studio product shot on simple background"),
    ("电商海报", "poster", "promotional marketing poster graphic banner"),
    ("UI界面", "ui", "software user interface app screenshot dashboard"),
    ("文档截图", "document_shot", "screenshot of text document form or table"),
    ("证件票据", "id_receipt", "identity card invoice receipt bank document"),
    ("聊天截图", "chat_shot", "mobile chat message conversation screenshot"),
    ("表格图表", "chart", "data chart graph spreadsheet analytics"),
    ("插画漫画", "illustration", "digital illustration drawing anime artwork"),
    ("3D渲染", "render_3d", "3d rendered scene cgi blender model"),
    ("极简", "minimalist", "minimalist clean simple composition"),
    ("黑白", "monochrome", "black and white monochrome photo"),
    ("文字排版", "typography", "graphic design typography logo text layout"),
    ("汽车交通", "vehicle", "car vehicle motorcycle train airplane"),
    ("会议办公", "office", "office desk laptop meeting workspace"),
    ("聚会合影", "group", "group photo friends family gathering celebration"),
    ("旅行度假", "travel", "travel vacation landmark sightseeing"),
    ("运动健身", "sports", "sports fitness running gym outdoor exercise"),
    ("时尚穿搭", "fashion", "fashion outfit clothing style accessories"),
    ("天空云彩", "sky", "blue sky clouds sunrise sunset atmosphere"),
    ("雪景", "snow", "snow winter ice cold landscape"),
    ("儿童亲子", "kids", "children baby family parent moment"),
    ("电子数码", "tech", "smartphone computer camera electronics gadget"),
    ("包装设计", "packaging", "product box packaging mockup design"),
    ("手绘草图", "sketch", "hand drawn sketch wireframe pencil note"),
    ("婚礼庆典", "wedding", "wedding ceremony flowers celebration"),
    ("艺术展陈", "art", "museum gallery painting exhibition sculpture"),
)

# Dedicated video-content vocabulary for multi-frame temporal SigLIP2 tagging (v0.11).
VIDEO_CONTENT_VOCAB: tuple[tuple[str, str, str], ...] = (
    ("航拍", "aerial", "aerial drone video footage looking down over landscapes or city"),
    ("海边", "beach", "ocean waves beach coastline water video scene"),
    ("日落", "sunset", "golden sunset sunrise orange sky horizon clouds"),
    ("山脉", "mountain", "mountains forest valley green hills outdoor scenery"),
    ("城市建筑", "architecture", "city skyline modern buildings urban architecture"),
    ("夜景", "night", "night city lights neon dark sky evening scene"),
    ("街道", "street", "city street road traffic walking pedestrians"),
    ("风景", "landscape", "scenic outdoor nature landscape panoramic view"),
    ("旅行", "travel", "travel sightseeing vacation landmark destination"),
    ("人像", "portrait", "close-up person portrait face speaking to camera"),
    ("合影", "group", "group of people friends family gathering together"),
    ("亲子", "family", "children kids baby family moment playing at home or park"),
    ("宠物", "pet", "cute pet cat dog animal playing moving"),
    ("美食", "food", "delicious food cooking dish meal restaurant table"),
    ("会议", "meeting", "business meeting conference room people around a table"),
    ("演讲", "speech", "speaker giving a presentation talk on stage with microphone"),
    ("访谈", "interview", "two people talking interview podcast conversation"),
    ("办公", "office", "office workspace desk laptop working indoors"),
    ("录屏", "screen_recording", "computer screen recording software window desktop UI"),
    ("表格图表", "chart", "data dashboard bar chart graph analytics spreadsheet on screen"),
    ("演示文稿", "presentation", "presentation slide deck screen with text and bullet points"),
    ("代码数据", "code", "programming code editor terminal screen with syntax text"),
    ("游戏", "gaming", "video game gameplay screenshot 3d game graphics HUD"),
    ("演出", "performance", "concert stage performance live music lights crowd"),
    ("活动", "event", "public event exhibition expo booth crowd celebration"),
    ("婚礼庆典", "celebration", "wedding ceremony party flowers banquet celebration"),
    ("运动健身", "sports", "sports workout running gym basketball outdoor exercise"),
    ("汽车交通", "vehicle", "car driving road vehicle train airplane traffic"),
    ("产品", "product", "clean commercial product showcase close-up on table"),
    ("开箱", "unboxing", "hands unboxing gadget product box desk review"),
    ("科技", "tech", "smartphone computer camera electronics hardware close-up"),
    ("Vlog", "vlog", "handheld casual daily vlog lifestyle video scene"),
    ("延时", "timelapse", "wide scenic sky clouds traffic city timelapse shot"),
    ("家居", "home", "cozy home living room kitchen bedroom interior"),
    ("室内", "interior", "indoor room ceiling furniture interior space"),
    ("户外", "outdoor", "bright outdoor daylight open air environment"),
    ("天空", "sky", "blue sky white clouds open atmosphere"),
    ("教育学习", "study", "classroom whiteboard teacher lesson study tutorial"),
    ("插画", "illustration", "animated cartoon anime digital illustration artwork"),
    ("3D渲染", "render_3d", "3d rendered cgi animation futuristic abstract visuals"),
    ("海报", "poster", "bold graphic motion title card promotional banner design"),
    ("设计素材", "design_asset", "abstract background texture gradient motion graphics loop"),
)

_NON_VIDEO_CATS: frozenset[str] = frozenset(
    {
        "audio",
        "audio_assets",
        "archives",
        "installers",
        "software",
        "fonts",
        "code",
        "code_projects",
        "ebooks",
        "documents",
        "docs",
        "office_docs",
        "project_files",
        "backups",
    }
)
_PREFERRED_VIDEO_CATS: frozenset[str] = frozenset(
    {
        "video",
        "videos",
        "media",
        "footage",
        "motion",
        "creative",
        "material",
        "materials",
        "personal",
        "work",
        "design",
    }
)

BGE_QUERY_PREFIX_ZH = "为这个句子生成表示以用于检索相关文章："

# Calibrated from SigLIP2 base-patch16-224 cosine similarities (populated/tuned on real model check).
SIGLIP_VISUAL_SEARCH_FLOOR = 0.04
BGE_DOC_SEARCH_FLOOR = 0.30

_ENGINE_REGISTRY: list[weakref.ReferenceType[SemanticEngine]] = []
_REGISTRY_LOCK = threading.RLock()
_SHARED_ENGINES: dict[str, SemanticEngine] = {}


def _to_rgb_safe(img: Image.Image) -> Image.Image:
    """Convert any Pillow image mode to RGB without calling deprecated getdata()."""
    if img.mode in ("RGBA", "LA", "PA"):
        bg = Image.new("RGB", img.size, (240, 240, 244))
        rgba = img.convert("RGBA")
        bg.paste(rgba, mask=rgba.split()[-1])
        return bg
    if img.mode != "RGB":
        return img.convert("RGB")
    return img


def _l2_normalize(vec: np.ndarray) -> np.ndarray:
    arr = np.asarray(vec, dtype=np.float32)
    if arr.ndim == 1:
        norm = float(np.linalg.norm(arr))
        return arr / max(norm, 1e-12)
    norms = np.linalg.norm(arr, axis=-1, keepdims=True)
    return arr / np.maximum(norms, 1e-12)


def chunk_document_text(
    text: str,
    *,
    max_chars: int = 420,
    overlap: int = 80,
    max_chunks: int = 12,
) -> list[str]:
    """Split extracted document/OCR text into clean overlapping chunks for BGE-small-zh."""
    cleaned = re.sub(r"\r\n?", "\n", text or "")
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if len(cleaned) < 20:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]

    chunks: list[str] = []
    step = max(1, max_chars - max(0, overlap))
    start = 0
    total = len(cleaned)
    while start < total and len(chunks) < max_chunks:
        end = min(total, start + max_chars)
        piece = cleaned[start:end]
        if end < total:
            # Prefer snapping to sentence/line boundary in last 25% of the window.
            snap_floor = int(len(piece) * 0.72)
            for sep in ("\n\n", "\n", "。", "！", "？", "；", ". ", "; "):
                pos = piece.rfind(sep, snap_floor)
                if pos != -1:
                    piece = piece[: pos + len(sep)]
                    break
        piece = piece.strip()
        if len(piece) >= 20:
            chunks.append(piece)
        if end >= total:
            break
        start += max(1, len(piece) - overlap) if len(piece) > overlap else step
    return chunks


def _query_free_vram_mb() -> int | None:
    """Query NVIDIA GPU free VRAM in MiB via nvidia-smi (graceful None if unavailable)."""
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=3.0,
            creationflags=flags,
        )
        if res.returncode != 0:
            return None
        first_line = (res.stdout or "").strip().splitlines()[0].strip()
        return int(float(first_line))
    except Exception:
        return None


def _load_compiled_tokenizer(tokenizer_path: Path, *, max_length: int | None = None) -> Any:
    """Load a HuggingFace tokenizer JSON, supporting both tokenizers 1.0 (`compile()`) and 0.x."""
    from tokenizers import Tokenizer

    tok = Tokenizer.from_file(str(tokenizer_path))
    if max_length is not None:
        if hasattr(tok, "enable_truncation"):
            tok.enable_truncation(max_length=max_length)
        elif hasattr(tok, "truncation"):
            try:
                from tokenizers import Truncation

                tok.truncation = Truncation(max_length=int(max_length))
            except Exception:
                # Truncation is also enforced manually on encoded token IDs.
                pass
    if hasattr(tok, "compile"):
        return tok.compile()
    return tok


def _pick_pooled_output(outputs: list[np.ndarray], output_names: list[str], preferred: tuple[str, ...]) -> np.ndarray:
    """Pick pooled 2D (B, D) embedding from ONNX session outputs dynamically."""
    for pref in preferred:
        for name, arr in zip(output_names, outputs):
            if pref in name.lower() and arr.ndim == 2:
                return np.asarray(arr, dtype=np.float32)
    for arr in outputs:
        if arr.ndim == 2:
            return np.asarray(arr, dtype=np.float32)
    for arr in outputs:
        if arr.ndim == 3:
            # Transformer last_hidden_state -> CLS token pooling (works for BGE-small-zh).
            return np.asarray(arr[:, 0, :], dtype=np.float32)
    return np.asarray(outputs[0], dtype=np.float32)


def _preprocess_siglip_image(source: Path | bytes | Image.Image, size: int = 224) -> np.ndarray:
    """Convert image source to CHW float32 tensor normalized with mean=0.5, std=0.5."""
    if isinstance(source, Image.Image):
        img = _to_rgb_safe(source)
    elif isinstance(source, (bytes, bytearray)):
        with Image.open(io.BytesIO(source)) as im:
            if getattr(im, "is_animated", False):
                im.seek(0)
            img = _to_rgb_safe(ImageOps.exif_transpose(im)).copy()
    else:
        lp = to_long_path(Path(source))
        with Image.open(lp) as im:
            if getattr(im, "is_animated", False):
                im.seek(0)
            img = _to_rgb_safe(ImageOps.exif_transpose(im)).copy()

    resized = img.resize((size, size), IMAGE_RESAMPLE)
    arr = np.asarray(resized, dtype=np.float32) / 255.0
    arr = (arr - 0.5) / 0.5
    return np.transpose(arr, (2, 0, 1))


def unload_all_semantic_engines() -> int:
    """Unload all live SemanticEngine ONNX sessions (called before starting Strata 35B!)."""
    unloaded = 0
    with _REGISTRY_LOCK:
        alive: list[weakref.ReferenceType[SemanticEngine]] = []
        for ref in _ENGINE_REGISTRY:
            eng = ref()
            if eng is not None:
                alive.append(ref)
                if eng.unload():
                    unloaded += 1
        _ENGINE_REGISTRY[:] = alive
    return unloaded


class SemanticEngine:
    """Thread-safe dual-ONNX semantic engine with smart RTX 3080 VRAM yielding."""

    def __init__(self, config_store: ConfigStore) -> None:
        self.config_store = config_store
        self._lock = threading.RLock()
        self._vision_sess: Any = None
        self._text_sess: Any = None
        self._doc_sess: Any = None
        self._siglip_tokenizer: Any = None
        self._bge_tokenizer: Any = None
        self._vision_provider: str = ""
        self._text_provider: str = ""
        self._doc_provider: str = ""
        self._loaded_models_dir: str = ""
        self._last_used_mono: float = 0.0

        # Short-lived probe cache (avoid hammering nvidia-smi or localhost HTTP per image).
        self._probe_ts: float = 0.0
        self._cached_free_vram_mb: int | None = None
        self._cached_strata_running: bool = False

        # Cached zero-shot text embeddings keyed by taxonomy signature.
        self._label_cache_key: str = ""
        self._label_cache_meta: list[dict[str, Any]] = []
        self._label_cache_vecs: np.ndarray | None = None
        self._vocab_vecs: np.ndarray | None = None
        self._video_label_cache_key: str = ""
        self._video_label_cache_meta: list[dict[str, Any]] = []
        self._video_label_cache_vecs: np.ndarray | None = None
        self._video_vocab_vecs: np.ndarray | None = None

        with _REGISTRY_LOCK:
            _ENGINE_REGISTRY.append(weakref.ref(self))

    def _get_settings(self) -> AppSettings:
        return self.config_store.load_settings()

    def _models_dir(self, cfg: AppSettings | None = None) -> Path:
        settings = cfg if cfg is not None else self._get_settings()
        return self.config_store.resolve_semantic_models_dir(settings)

    def _refresh_runtime_probe(self, cfg: AppSettings, *, force: bool = False) -> tuple[int | None, bool]:
        now = time.monotonic()
        if not force and (now - self._probe_ts) < 5.0:
            return self._cached_free_vram_mb, self._cached_strata_running

        free_mb = _query_free_vram_mb()
        strata_running = False
        try:
            from zhengli.ai.client import get_local_ai_activity

            _last_ts, active_calls = get_local_ai_activity()
            if active_calls > 0:
                strata_running = True
        except Exception:
            pass

        if not strata_running and cfg.ai_provider == "strata":
            try:
                base = cfg.ai_base_url.rstrip("/")
                with httpx.Client(trust_env=False, timeout=0.4) as client:
                    resp = client.get(f"{base}/models")
                    if resp.status_code == 200:
                        strata_running = True
            except Exception:
                strata_running = False

        self._probe_ts = now
        self._cached_free_vram_mb = free_mb
        self._cached_strata_running = strata_running
        return free_mb, strata_running

    def _available_providers(self) -> list[str]:
        try:
            import onnxruntime as ort

            return list(ort.get_available_providers())
        except Exception:
            return ["CPUExecutionProvider"]

    def _select_providers(
        self,
        cfg: AppSettings,
        *,
        for_text_only: bool = False,
    ) -> tuple[list[str], str]:
        if for_text_only:
            # Quantized INT8 SigLIP text encoder is ultra-fast on CPU and avoids DirectML int8 op issues.
            return ["CPUExecutionProvider"], "CPUExecutionProvider"

        avail = self._available_providers()
        has_dml = "DmlExecutionProvider" in avail
        policy = str(getattr(cfg, "semantic_device_policy", "auto") or "auto").lower()

        if policy == "cpu" or not has_dml:
            return ["CPUExecutionProvider"], "CPUExecutionProvider"

        if policy == "dml":
            return ["DmlExecutionProvider", "CPUExecutionProvider"], "DmlExecutionProvider"

        # Smart Auto VRAM Yield: use DirectML GPU only when Strata is idle and free VRAM suffices.
        free_mb, strata_running = self._refresh_runtime_probe(cfg)
        min_vram = int(getattr(cfg, "semantic_min_free_vram_mb", 1800))
        if strata_running:
            return ["CPUExecutionProvider"], "CPUExecutionProvider"
        if free_mb is not None and free_mb < min_vram:
            return ["CPUExecutionProvider"], "CPUExecutionProvider"
        return ["DmlExecutionProvider", "CPUExecutionProvider"], "DmlExecutionProvider"

    def maybe_unload_idle(self) -> bool:
        """Unload cached ONNX sessions if idle longer than `semantic_idle_unload_minutes`."""
        cfg = self._get_settings()
        timeout_sec = max(60.0, float(getattr(cfg, "semantic_idle_unload_minutes", 5)) * 60.0)
        with self._lock:
            if not self._has_loaded_sessions():
                return False
            if self._last_used_mono > 0 and (time.monotonic() - self._last_used_mono) >= timeout_sec:
                return self.unload()
        return False

    def _has_loaded_sessions(self) -> bool:
        return any(s is not None for s in (self._vision_sess, self._text_sess, self._doc_sess))

    def unload(self) -> bool:
        """Release all ONNX InferenceSessions and free DirectML GPU memory immediately."""
        with self._lock:
            had_any = self._has_loaded_sessions()
            self._vision_sess = None
            self._text_sess = None
            self._doc_sess = None
            self._vision_provider = ""
            self._text_provider = ""
            self._doc_provider = ""
            self._loaded_models_dir = ""
            self._last_used_mono = 0.0
            if had_any:
                gc.collect()
            return had_any

    def is_model_ready(self, model_id: str) -> bool:
        cfg = self._get_settings()
        if not getattr(cfg, "semantic_enabled", True):
            return False
        st = get_models_status(self._models_dir(cfg))
        return bool(st.get("models", {}).get(model_id, {}).get("ready", False))

    def get_status(self, db: Any = None) -> dict[str, Any]:
        cfg = self._get_settings()
        mdir = self._models_dir(cfg)
        models_st = get_models_status(mdir)
        free_mb, strata_running = self._refresh_runtime_probe(cfg)
        avail = self._available_providers()
        preferred, planned_ep = self._select_providers(cfg, for_text_only=False)
        index_stats = db.get_semantic_index_stats() if (db is not None and hasattr(db, "get_semantic_index_stats")) else {}
        return {
            "enabled": bool(getattr(cfg, "semantic_enabled", True)),
            "device_policy": str(getattr(cfg, "semantic_device_policy", "auto")),
            "available_providers": avail,
            "planned_provider": planned_ep,
            "planned_providers": preferred,
            "loaded": {
                "vision": self._vision_sess is not None,
                "text": self._text_sess is not None,
                "doc": self._doc_sess is not None,
            },
            "active_providers": {
                "vision": self._vision_provider,
                "text": self._text_provider,
                "doc": self._doc_provider,
            },
            "free_vram_mb": free_mb,
            "strata_running": strata_running,
            "models_dir": models_st["models_dir"],
            "all_ready": models_st["all_ready"],
            "any_ready": models_st["any_ready"],
            "models": models_st["models"],
            "index": index_stats,
        }

    def _create_session(self, onnx_path: Path, providers: list[str]) -> tuple[Any, str]:
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.log_severity_level = 3
        # ORT_ENABLE_EXTENDED avoids an ORT 1.24 SimplifiedLayerNormFusion crash on fp16 SigLIP2 CPU.
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_EXTENDED
        if "CPUExecutionProvider" in providers[:1]:
            opts.intra_op_num_threads = max(2, min(8, (os.cpu_count() or 4) // 2 or 2))

        try:
            sess = ort.InferenceSession(str(onnx_path), sess_options=opts, providers=providers)
            actual = sess.get_providers()
            return sess, (actual[0] if actual else providers[0])
        except Exception:
            if providers == ["CPUExecutionProvider"]:
                raise
            # Graceful fallback to CPU when DirectML rejects a graph/dtype or runs out of VRAM.
            opts_cpu = ort.SessionOptions()
            opts_cpu.log_severity_level = 3
            opts_cpu.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_EXTENDED
            opts_cpu.intra_op_num_threads = max(2, min(8, (os.cpu_count() or 4) // 2 or 2))
            sess = ort.InferenceSession(str(onnx_path), sess_options=opts_cpu, providers=["CPUExecutionProvider"])
            return sess, "CPUExecutionProvider"

    def _sync_models_dir(self, mdir: Path) -> None:
        mdir_str = str(mdir)
        if self._loaded_models_dir and self._loaded_models_dir != mdir_str:
            self.unload()
            self._siglip_tokenizer = None
            self._bge_tokenizer = None
            self._label_cache_key = ""
            self._label_cache_vecs = None
            self._vocab_vecs = None
            self._video_label_cache_key = ""
            self._video_label_cache_vecs = None
            self._video_vocab_vecs = None
        self._loaded_models_dir = mdir_str

    def _ensure_siglip_vision(self, cfg: AppSettings) -> tuple[Any, str]:
        with self._lock:
            mdir = self._models_dir(cfg)
            self._sync_models_dir(mdir)
            providers, desired_ep = self._select_providers(cfg, for_text_only=False)
            # Yield GPU immediately if Strata started after we loaded a DirectML session.
            if (
                self._vision_sess is not None
                and self._vision_provider == "DmlExecutionProvider"
                and desired_ep == "CPUExecutionProvider"
            ):
                self._vision_sess = None
                self._vision_provider = ""
                gc.collect()
            if self._vision_sess is None:
                art = resolve_model_artifacts(mdir, "siglip2")
                if art["vision_onnx"] is None:
                    raise FileNotFoundError(f"SigLIP2 vision ONNX model not found in {mdir}")
                self._vision_sess, self._vision_provider = self._create_session(art["vision_onnx"], providers)
            self._last_used_mono = time.monotonic()
            return self._vision_sess, self._vision_provider

    def _ensure_siglip_text(self, cfg: AppSettings) -> tuple[Any, Any, str]:
        with self._lock:
            mdir = self._models_dir(cfg)
            self._sync_models_dir(mdir)
            if self._text_sess is None or self._siglip_tokenizer is None:
                art = resolve_model_artifacts(mdir, "siglip2")
                if art["text_onnx"] is None or art["tokenizer"] is None:
                    raise FileNotFoundError(f"SigLIP2 text ONNX/tokenizer not found in {mdir}")
                providers, _ = self._select_providers(cfg, for_text_only=True)
                self._text_sess, self._text_provider = self._create_session(art["text_onnx"], providers)
                self._siglip_tokenizer = _load_compiled_tokenizer(art["tokenizer"])
            self._last_used_mono = time.monotonic()
            return self._text_sess, self._siglip_tokenizer, self._text_provider

    def _ensure_bge_doc(self, cfg: AppSettings) -> tuple[Any, Any, str]:
        with self._lock:
            mdir = self._models_dir(cfg)
            self._sync_models_dir(mdir)
            providers, desired_ep = self._select_providers(cfg, for_text_only=False)
            if (
                self._doc_sess is not None
                and self._doc_provider == "DmlExecutionProvider"
                and desired_ep == "CPUExecutionProvider"
            ):
                self._doc_sess = None
                self._doc_provider = ""
                gc.collect()
            if self._doc_sess is None or self._bge_tokenizer is None:
                art = resolve_model_artifacts(mdir, "bge_zh")
                if art["doc_onnx"] is None or art["tokenizer"] is None:
                    raise FileNotFoundError(f"BGE-small-zh ONNX/tokenizer not found in {mdir}")
                self._doc_sess, self._doc_provider = self._create_session(art["doc_onnx"], providers)
                self._bge_tokenizer = _load_compiled_tokenizer(art["tokenizer"], max_length=512)
            self._last_used_mono = time.monotonic()
            return self._doc_sess, self._bge_tokenizer, self._doc_provider

    def encode_images(
        self,
        sources: list[Path | bytes | Image.Image],
        *,
        batch_size: int = 16,
    ) -> np.ndarray:
        """Encode images into L2-normalized float32 `(N, 768)` SigLIP2 embeddings."""
        if not sources:
            return np.zeros((0, 768), dtype=np.float32)
        cfg = self._get_settings()
        sess, _ep = self._ensure_siglip_vision(cfg)
        inp = sess.get_inputs()[0]
        inp_name = inp.name
        inp_dtype = np.float16 if "float16" in str(inp.type).lower() else np.float32
        out_names = [o.name for o in sess.get_outputs()]

        all_vecs: list[np.ndarray] = []
        bs = max(1, int(batch_size))
        for start in range(0, len(sources), bs):
            batch_srcs = sources[start : start + bs]
            batch_arr = np.stack([_preprocess_siglip_image(s, 224) for s in batch_srcs], axis=0).astype(inp_dtype)
            try:
                outputs = sess.run(None, {inp_name: batch_arr})
            except Exception:
                # One-shot retry on CPU if DirectML throws during inference.
                with self._lock:
                    mdir = self._models_dir(cfg)
                    art = resolve_model_artifacts(mdir, "siglip2")
                    assert art["vision_onnx"] is not None
                    self._vision_sess, self._vision_provider = self._create_session(
                        art["vision_onnx"], ["CPUExecutionProvider"]
                    )
                    sess = self._vision_sess
                    inp = sess.get_inputs()[0]
                    inp_name = inp.name
                    inp_dtype = np.float16 if "float16" in str(inp.type).lower() else np.float32
                    out_names = [o.name for o in sess.get_outputs()]
                outputs = sess.run(None, {inp_name: batch_arr.astype(inp_dtype)})
            pooled = _pick_pooled_output(outputs, out_names, ("image_embeds", "pooler_output", "embeds"))
            all_vecs.append(_l2_normalize(pooled))

        self._last_used_mono = time.monotonic()
        return np.vstack(all_vecs).astype(np.float32)

    def encode_visual_texts(self, texts: list[str], *, batch_size: int = 32) -> np.ndarray:
        """Encode multilingual text prompts into L2-normalized float32 `(N, 768)` SigLIP2 embeddings."""
        if not texts:
            return np.zeros((0, 768), dtype=np.float32)
        cfg = self._get_settings()
        sess, tok, _ep = self._ensure_siglip_text(cfg)
        input_specs = {inp.name: inp for inp in sess.get_inputs()}
        out_names = [o.name for o in sess.get_outputs()]
        max_len = 64

        all_vecs: list[np.ndarray] = []
        bs = max(1, int(batch_size))
        for start in range(0, len(texts), bs):
            chunk = [str(t or "").strip().lower() or "image" for t in texts[start : start + bs]]
            ids_rows: list[list[int]] = []
            mask_rows: list[list[int]] = []
            for txt in chunk:
                enc = tok.encode(txt)
                # Strip trailing pad tokens first so EOS check works even when tokenizer pre-pads to 64.
                raw_ids = list(enc.ids)
                while raw_ids and raw_ids[-1] == 0:
                    raw_ids.pop()
                if raw_ids and raw_ids[-1] == 1:
                    ids = raw_ids[:max_len]
                    if ids[-1] != 1:
                        ids[-1] = 1
                else:
                    ids = raw_ids[: max_len - 1] + [1]
                attn = [1] * len(ids)
                if len(ids) < max_len:
                    pad_n = max_len - len(ids)
                    ids.extend([0] * pad_n)
                    attn.extend([0] * pad_n)
                ids_rows.append(ids)
                mask_rows.append(attn)

            feed: dict[str, np.ndarray] = {}
            if "input_ids" in input_specs:
                feed["input_ids"] = np.asarray(ids_rows, dtype=np.int64)
            else:
                first_name = next(iter(input_specs))
                feed[first_name] = np.asarray(ids_rows, dtype=np.int64)
            if "attention_mask" in input_specs:
                feed["attention_mask"] = np.asarray(mask_rows, dtype=np.int64)
            if "token_type_ids" in input_specs:
                feed["token_type_ids"] = np.zeros_like(np.asarray(ids_rows, dtype=np.int64))

            outputs = sess.run(None, feed)
            pooled = _pick_pooled_output(outputs, out_names, ("text_embeds", "pooler_output", "embeds"))
            all_vecs.append(_l2_normalize(pooled))

        self._last_used_mono = time.monotonic()
        return np.vstack(all_vecs).astype(np.float32)

    def encode_doc_texts(
        self,
        texts: list[str],
        *,
        is_query: bool = False,
        batch_size: int = 16,
    ) -> np.ndarray:
        """Encode Chinese/English document chunks into L2-normalized float32 `(N, 512)` BGE embeddings."""
        if not texts:
            return np.zeros((0, 512), dtype=np.float32)
        cfg = self._get_settings()
        sess, tok, _ep = self._ensure_bge_doc(cfg)
        input_specs = {inp.name: inp for inp in sess.get_inputs()}
        out_names = [o.name for o in sess.get_outputs()]

        prepared = [
            (BGE_QUERY_PREFIX_ZH + t.strip()) if (is_query and t.strip()) else (t.strip() or " ")
            for t in texts
        ]
        all_vecs: list[np.ndarray] = []
        bs = max(1, int(batch_size))
        for start in range(0, len(prepared), bs):
            chunk = prepared[start : start + bs]
            encs = [tok.encode(t) for t in chunk]
            max_len = max(1, min(512, max(len(e.ids) for e in encs)))
            ids_mat = np.zeros((len(encs), max_len), dtype=np.int64)
            mask_mat = np.zeros((len(encs), max_len), dtype=np.int64)
            type_mat = np.zeros((len(encs), max_len), dtype=np.int64)
            for i, e in enumerate(encs):
                n = min(max_len, len(e.ids))
                ids_mat[i, :n] = e.ids[:n]
                mask_mat[i, :n] = e.attention_mask[:n]
                if e.type_ids:
                    type_mat[i, :n] = e.type_ids[:n]
            feed: dict[str, np.ndarray] = {}
            if "input_ids" in input_specs:
                feed["input_ids"] = ids_mat
            if "attention_mask" in input_specs:
                feed["attention_mask"] = mask_mat
            if "token_type_ids" in input_specs:
                feed["token_type_ids"] = type_mat
            try:
                outputs = sess.run(None, feed)
            except Exception:
                with self._lock:
                    mdir = self._models_dir(cfg)
                    art = resolve_model_artifacts(mdir, "bge_zh")
                    assert art["doc_onnx"] is not None
                    self._doc_sess, self._doc_provider = self._create_session(
                        art["doc_onnx"], ["CPUExecutionProvider"]
                    )
                    sess = self._doc_sess
                    out_names = [o.name for o in sess.get_outputs()]
                outputs = sess.run(None, feed)
            pooled = _pick_pooled_output(outputs, out_names, ("pooler_output", "sentence_embedding"))
            all_vecs.append(_l2_normalize(pooled))

        self._last_used_mono = time.monotonic()
        return np.vstack(all_vecs).astype(np.float32)

    def _ensure_taxonomy_vectors(self, taxonomy: TaxonomyConfig) -> tuple[list[dict[str, Any]], np.ndarray, np.ndarray]:
        non_visual_cats = {
            "audio",
            "audio_assets",
            "archives",
            "installers",
            "software",
            "fonts",
            "code",
            "code_projects",
            "project_files",
            "backups",
        }
        parts: list[str] = []
        meta: list[dict[str, Any]] = []
        prompts: list[str] = []
        for cat in taxonomy.categories:
            if cat.id.lower() in non_visual_cats:
                continue
            for sub in cat.subcategories:
                kw = ", ".join((sub.keywords or [])[:6]) if hasattr(sub, "keywords") and sub.keywords else ""
                key = f"{cat.id}/{sub.id}:{sub.label_zh}:{sub.label_en}"
                parts.append(key)
                meta.append(
                    {
                        "category_id": cat.id,
                        "subcategory_id": sub.id,
                        "label_zh": sub.label_zh,
                        "label_en": sub.label_en,
                        "sensitive": bool(getattr(sub, "sensitive", False) or taxonomy.is_sensitive_pair(cat.id, sub.id)),
                    }
                )
                prompt = f"a photo of {cat.label_en} {sub.label_en}, {cat.label_zh} {sub.label_zh}"
                if kw:
                    prompt += f", {kw}"
                prompts.append(prompt)
        if not prompts:
            for cat in taxonomy.categories:
                for sub in cat.subcategories:
                    parts.append(f"{cat.id}/{sub.id}")
                    meta.append(
                        {
                            "category_id": cat.id,
                            "subcategory_id": sub.id,
                            "label_zh": sub.label_zh,
                            "label_en": sub.label_en,
                            "sensitive": bool(getattr(sub, "sensitive", False) or taxonomy.is_sensitive_pair(cat.id, sub.id)),
                        }
                    )
                    prompts.append(f"a photo of {cat.label_en} {sub.label_en}, {cat.label_zh} {sub.label_zh}")
        cache_key = "|".join(parts)
        with self._lock:
            if self._label_cache_key != cache_key or self._label_cache_vecs is None:
                self._label_cache_vecs = self.encode_visual_texts(prompts)
                self._label_cache_meta = meta
                self._label_cache_key = cache_key
            if self._vocab_vecs is None:
                self._vocab_vecs = self.encode_visual_texts([v[2] for v in VISUAL_TAG_VOCAB])
            return self._label_cache_meta, self._label_cache_vecs, self._vocab_vecs

    def zero_shot_classify_embeddings(
        self,
        image_vecs: np.ndarray,
        taxonomy: TaxonomyConfig,
        *,
        lang: str = "zh-CN",
        top_tags: int = 4,
    ) -> list[dict[str, Any]]:
        """Classify `(N, 768)` unit-norm image vectors against TaxonomyConfig + visual tag vocab."""
        if image_vecs.size == 0:
            return []
        meta, label_vecs, vocab_vecs = self._ensure_taxonomy_vectors(taxonomy)
        norm_imgs = _l2_normalize(image_vecs)

        label_sims = norm_imgs @ label_vecs.T  # (N, L)
        vocab_sims = norm_imgs @ vocab_vecs.T  # (N, V)

        results: list[dict[str, Any]] = []
        for i in range(norm_imgs.shape[0]):
            scores = label_sims[i]
            order = np.argsort(scores)[::-1]
            best_idx = int(order[0])
            best_sim = float(scores[best_idx])
            second_sim = float(scores[int(order[1])]) if len(order) > 1 else 0.0
            margin = max(0.0, best_sim - second_sim)

            # Softmax over logit-scaled cosine similarities (calibrated for SigLIP2 spread ~0.04..0.22).
            logits = (scores - best_sim) * 55.0
            probs = np.exp(np.clip(logits, -40.0, 0.0))
            top_prob = float(probs[best_idx] / max(float(probs.sum()), 1e-12))

            # Blend raw cosine signal, top-1 vs top-2 margin, and softmax probability.
            conf = max(
                0.20,
                min(
                    0.95,
                    0.45 * top_prob
                    + 0.35 * min(1.0, max(0.0, (best_sim - 0.02) / 0.14))
                    + 0.20 * min(1.0, margin / 0.04),
                ),
            )
            chosen = meta[best_idx]

            v_scores = vocab_sims[i]
            v_order = np.argsort(v_scores)[::-1][: max(1, top_tags)]
            tags: list[str] = []
            for vi in v_order:
                if float(v_scores[int(vi)]) >= 0.05 or not tags:
                    label_zh, label_en, _ = VISUAL_TAG_VOCAB[int(vi)]
                    tags.append(label_zh if lang == "zh-CN" else label_en)
            caption_label = chosen["label_zh"] if lang == "zh-CN" else chosen["label_en"]
            results.append(
                {
                    "category_id": chosen["category_id"],
                    "subcategory_id": chosen["subcategory_id"],
                    "confidence": round(conf, 3),
                    "raw_cosine": round(best_sim, 4),
                    "tags": tags,
                    "caption": f"{caption_label} · {'、'.join(tags[:3])}" if lang == "zh-CN" else f"{caption_label} · {', '.join(tags[:3])}",
                    "sensitive": bool(chosen["sensitive"]),
                    "sensitive_reason": "Sensitive visual category" if chosen["sensitive"] else "",
                }
            )
        return results

    def _ensure_video_vectors(
        self, taxonomy: TaxonomyConfig
    ) -> tuple[list[dict[str, Any]], np.ndarray, np.ndarray]:
        parts: list[str] = []
        meta: list[dict[str, Any]] = []
        prompts: list[str] = []

        # Restrict to video-compatible categories when available in the active taxonomy.
        eligible_cats = [
            c for c in taxonomy.categories if c.id.lower() in _PREFERRED_VIDEO_CATS
        ]
        if not eligible_cats:
            eligible_cats = [
                c for c in taxonomy.categories if c.id.lower() not in _NON_VIDEO_CATS
            ]
        if not eligible_cats:
            eligible_cats = list(taxonomy.categories)

        for cat in eligible_cats:
            for sub in cat.subcategories:
                kw = ", ".join((sub.keywords or [])[:6]) if hasattr(sub, "keywords") and sub.keywords else ""
                parts.append(f"{cat.id}/{sub.id}:{sub.label_zh}:{sub.label_en}")
                meta.append(
                    {
                        "category_id": cat.id,
                        "subcategory_id": sub.id,
                        "label_zh": sub.label_zh,
                        "label_en": sub.label_en,
                        "sensitive": bool(
                            getattr(sub, "sensitive", False)
                            or taxonomy.is_sensitive_pair(cat.id, sub.id)
                        ),
                    }
                )
                prompt = f"a video frame of {cat.label_en} {sub.label_en}, {cat.label_zh} {sub.label_zh}"
                if kw:
                    prompt += f", {kw}"
                prompts.append(prompt)

        cache_key = "|".join(parts)
        with self._lock:
            if self._video_label_cache_key != cache_key or self._video_label_cache_vecs is None:
                self._video_label_cache_vecs = self.encode_visual_texts(prompts)
                self._video_label_cache_meta = meta
                self._video_label_cache_key = cache_key
            if self._video_vocab_vecs is None:
                self._video_vocab_vecs = self.encode_visual_texts([v[2] for v in VIDEO_CONTENT_VOCAB])
            return self._video_label_cache_meta, self._video_label_cache_vecs, self._video_vocab_vecs

    def classify_video_frames(
        self,
        frames: list[Image.Image],
        taxonomy: TaxonomyConfig,
        *,
        lang: str = "zh-CN",
        spec_tags: list[str] | None = None,
        captured_at: str | None = None,
        mtime_ns: int = 0,
        original_name: str = "",
    ) -> dict[str, Any]:
        """Batch-encode multiple video keyframes and classify via temporal pooled similarity."""
        if not frames:
            raise ValueError("classify_video_frames requires at least one frame")
        norm_frames = _l2_normalize(self.encode_images(frames, batch_size=max(4, len(frames))))
        video_vec = _l2_normalize(norm_frames.mean(axis=0))

        meta, label_vecs, vocab_vecs = self._ensure_video_vectors(taxonomy)
        vocab_sims = norm_frames @ vocab_vecs.T  # (F, V)
        # Blend average scene presence (mean) with salient peak moments (max) across the timeline.
        combined_vocab = 0.65 * vocab_sims.mean(axis=0) + 0.35 * vocab_sims.max(axis=0)
        v_order = np.argsort(combined_vocab)[::-1][:8]
        raw_content_tags: list[str] = []
        for vi in v_order:
            if float(combined_vocab[int(vi)]) >= 0.04 or len(raw_content_tags) < 3:
                label_zh, label_en, _ = VIDEO_CONTENT_VOCAB[int(vi)]
                raw_content_tags.append(label_zh if lang == "zh-CN" else label_en)
            if len(raw_content_tags) >= 5:
                break

        content_tags = normalize_tags(raw_content_tags, lang=lang, max_tags=3)
        final_tags = list(content_tags)
        seen_low = {t.lower() for t in final_tags}
        extra_specs = [str(s).strip() for s in (spec_tags or []) if str(s).strip()]
        for st in extra_specs[:2]:
            if st.lower() not in seen_low and len(final_tags) < 5:
                seen_low.add(st.lower())
                final_tags.append(st)

        # Taxonomy classification on pooled video embedding.
        scores = label_vecs @ video_vec
        order = np.argsort(scores)[::-1]
        best_idx = int(order[0])
        best_sim = float(scores[best_idx])
        second_sim = float(scores[int(order[1])]) if len(order) > 1 else 0.0
        margin = max(0.0, best_sim - second_sim)
        logits = (scores - best_sim) * 55.0
        probs = np.exp(np.clip(logits, -40.0, 0.0))
        top_prob = float(probs[best_idx] / max(float(probs.sum()), 1e-12))
        conf = max(
            0.25,
            min(
                0.95,
                0.45 * top_prob
                + 0.35 * min(1.0, max(0.0, (best_sim - 0.02) / 0.14))
                + 0.20 * min(1.0, margin / 0.04),
            ),
        )
        chosen = meta[best_idx]

        # Build concise caption and content-first, date-last suggested filename stem.
        is_zh = lang == "zh-CN"
        if content_tags:
            lead = content_tags[0]
            rest = content_tags[1:3]
            caption = (
                f"{lead} · {'、'.join(rest)}" if (is_zh and rest)
                else (f"{lead} · {', '.join(rest)}" if rest else lead)
            )
        else:
            caption = chosen["label_zh"] if is_zh else chosen["label_en"]

        date_compact = ""
        ct_str = str(captured_at or "").strip()
        m_dt = re.search(r"((?:19|20)\d{2})[-_./]?(\d{2})[-_./]?(\d{2})", ct_str)
        if m_dt:
            date_compact = f"{m_dt.group(1)}{m_dt.group(2)}{m_dt.group(3)}"
        elif mtime_ns and mtime_ns > 0:
            try:
                date_compact = time.strftime("%Y%m%d", time.localtime(mtime_ns / 1e9))
            except Exception:
                date_compact = ""

        stem_parts: list[str] = []
        if content_tags:
            stem_parts.append(content_tags[0])
            if len(content_tags) >= 2:
                secondary = "".join(content_tags[1:3])
                if secondary and secondary.lower() != content_tags[0].lower():
                    stem_parts.append(secondary)
        orig_stem = Path(original_name).stem if original_name else ""
        if orig_stem and not is_generic_camera_stem(orig_stem):
            clean_orig = re.sub(r"[\\/:*?\"<>|\s]+", "_", orig_stem).strip("._-")[:24]
            if clean_orig and clean_orig.lower() not in {p.lower() for p in stem_parts}:
                if len(stem_parts) < 2:
                    stem_parts.append(clean_orig)
        if not stem_parts:
            stem_parts.append(chosen["label_zh"] if is_zh else chosen["label_en"])
        if date_compact:
            stem_parts.append(date_compact)
        suggested_stem = re.sub(r"[\\/:*?\"<>|]+", "_", "_".join(stem_parts)).strip("._-")[:80]

        return {
            "embedding": video_vec.astype(np.float32),
            "category_id": chosen["category_id"],
            "subcategory_id": chosen["subcategory_id"],
            "confidence": round(conf, 3),
            "raw_cosine": round(best_sim, 4),
            "content_tags": content_tags,
            "tags": final_tags,
            "caption": caption,
            "suggested_filename": suggested_stem,
            "sensitive": bool(chosen["sensitive"]),
            "sensitive_reason": "Sensitive visual category" if chosen["sensitive"] else "",
        }


def get_shared_semantic_engine(config_store: ConfigStore) -> SemanticEngine:
    key = str(Path(os.path.realpath(os.path.abspath(str(config_store.data_dir)))))
    with _REGISTRY_LOCK:
        eng = _SHARED_ENGINES.get(key)
        if eng is None:
            eng = SemanticEngine(config_store)
            _SHARED_ENGINES[key] = eng
        return eng
