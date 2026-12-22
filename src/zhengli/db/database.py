"""SQLite (WAL + FTS5 trigram) catalog, cache, rule, watcher, and undo ledger store."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from zhengli.utils import to_long_path, utc_now_iso

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    source_dir TEXT NOT NULL,
    dest_root TEXT NOT NULL,
    in_place INTEGER NOT NULL DEFAULT 0,
    recursive INTEGER NOT NULL DEFAULT 1,
    action_mode TEXT NOT NULL DEFAULT 'move',
    use_ai INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'queued',
    total_files INTEGER NOT NULL DEFAULT 0,
    processed_files INTEGER NOT NULL DEFAULT 0,
    classified_files INTEGER NOT NULL DEFAULT 0,
    cached_files INTEGER NOT NULL DEFAULT 0,
    skipped_projects INTEGER NOT NULL DEFAULT 0,
    skipped_projects_json TEXT NOT NULL DEFAULT '[]',
    failed_files INTEGER NOT NULL DEFAULT 0,
    current_file TEXT NOT NULL DEFAULT '',
    error_message TEXT NOT NULL DEFAULT '',
    metrics_json TEXT NOT NULL DEFAULT '{}',
    volume_id TEXT NOT NULL DEFAULT '',
    strategy_json TEXT NOT NULL DEFAULT '{}',
    phase TEXT NOT NULL DEFAULT '',
    pass_metrics_json TEXT NOT NULL DEFAULT '{}',
    job_mode TEXT NOT NULL DEFAULT 'standard',
    started_at TEXT,
    finished_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS file_items (
    id TEXT PRIMARY KEY,
    source_path TEXT NOT NULL UNIQUE,
    current_path TEXT NOT NULL,
    original_name TEXT NOT NULL,
    ext TEXT NOT NULL DEFAULT '',
    media_kind TEXT NOT NULL DEFAULT 'other',
    is_project_dir INTEGER NOT NULL DEFAULT 0,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    mtime_ns INTEGER NOT NULL DEFAULT 0,
    atime_ns INTEGER NOT NULL DEFAULT 0,
    partial_hash TEXT NOT NULL DEFAULT '',
    sha256 TEXT NOT NULL DEFAULT '',
    phash TEXT NOT NULL DEFAULT '',
    dhash TEXT NOT NULL DEFAULT '',
    width INTEGER,
    height INTEGER,
    duration_sec REAL,
    captured_at TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    sidecars_json TEXT NOT NULL DEFAULT '[]',
    thumb_relpath TEXT NOT NULL DEFAULT '',
    category_id TEXT NOT NULL DEFAULT 'other',
    subcategory_id TEXT NOT NULL DEFAULT 'misc',
    proposed_subcategory TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0.0,
    caption TEXT NOT NULL DEFAULT '',
    ocr_text TEXT NOT NULL DEFAULT '',
    doc_snippet TEXT NOT NULL DEFAULT '',
    tags_text TEXT NOT NULL DEFAULT '',
    tags_json TEXT NOT NULL DEFAULT '[]',
    suggested_filename TEXT NOT NULL DEFAULT '',
    rename_enabled INTEGER,
    sensitive INTEGER NOT NULL DEFAULT 0,
    sensitive_reason TEXT NOT NULL DEFAULT '',
    reasoning TEXT NOT NULL DEFAULT '',
    classified_by TEXT NOT NULL DEFAULT 'pending',
    model_used TEXT NOT NULL DEFAULT '',
    destination_path TEXT NOT NULL DEFAULT '',
    planned_action TEXT NOT NULL DEFAULT 'move',
    status TEXT NOT NULL DEFAULT 'pending',
    error_message TEXT NOT NULL DEFAULT '',
    job_id TEXT,
    volume_id TEXT NOT NULL DEFAULT '',
    rel_path TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_file_items_status ON file_items(status);
CREATE INDEX IF NOT EXISTS idx_file_items_category ON file_items(category_id, subcategory_id);
CREATE INDEX IF NOT EXISTS idx_file_items_sha256 ON file_items(sha256);
CREATE INDEX IF NOT EXISTS idx_file_items_partial ON file_items(size_bytes, partial_hash);
CREATE INDEX IF NOT EXISTS idx_file_items_job ON file_items(job_id);
CREATE INDEX IF NOT EXISTS idx_file_items_kind ON file_items(media_kind);
CREATE INDEX IF NOT EXISTS idx_file_items_sensitive ON file_items(sensitive);
CREATE INDEX IF NOT EXISTS idx_file_items_current_path ON file_items(current_path);
CREATE INDEX IF NOT EXISTS idx_file_items_size ON file_items(size_bytes DESC);

CREATE TABLE IF NOT EXISTS volume_dir_stats (
    volume_id TEXT NOT NULL DEFAULT '',
    dir_path TEXT NOT NULL,
    parent_dir TEXT NOT NULL DEFAULT '',
    depth INTEGER NOT NULL DEFAULT 0,
    file_count INTEGER NOT NULL DEFAULT 0,
    direct_file_count INTEGER NOT NULL DEFAULT 0,
    total_bytes INTEGER NOT NULL DEFAULT 0,
    direct_bytes INTEGER NOT NULL DEFAULT 0,
    max_file_bytes INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (volume_id, dir_path)
);

CREATE INDEX IF NOT EXISTS idx_vol_dir_parent ON volume_dir_stats(volume_id, parent_dir, total_bytes DESC);

CREATE TABLE IF NOT EXISTS rules (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 100,
    enabled INTEGER NOT NULL DEFAULT 1,
    ext_pattern TEXT NOT NULL DEFAULT '',
    name_regex TEXT NOT NULL DEFAULT '',
    source_glob TEXT NOT NULL DEFAULT '',
    keyword TEXT NOT NULL DEFAULT '',
    min_size_bytes INTEGER,
    max_size_bytes INTEGER,
    category_id TEXT NOT NULL,
    subcategory_id TEXT NOT NULL,
    sensitive INTEGER NOT NULL DEFAULT 0,
    rename_enabled INTEGER,
    spec_json TEXT NOT NULL DEFAULT '{}',
    actions_json TEXT NOT NULL DEFAULT '{}',
    stop_on_match INTEGER NOT NULL DEFAULT 1,
    conflict_policy TEXT NOT NULL DEFAULT 'rename_new',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_rules_priority ON rules(enabled, priority);

CREATE TABLE IF NOT EXISTS proposed_subcategories (
    id TEXT PRIMARY KEY,
    category_id TEXT NOT NULL,
    slug TEXT NOT NULL,
    label_zh TEXT NOT NULL,
    label_en TEXT NOT NULL,
    sample_count INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'pending',
    merged_into TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(category_id, slug)
);

CREATE TABLE IF NOT EXISTS watched_folders (
    id TEXT PRIMARY KEY,
    source_dir TEXT NOT NULL UNIQUE,
    dest_root TEXT NOT NULL DEFAULT '',
    in_place INTEGER NOT NULL DEFAULT 0,
    recursive INTEGER NOT NULL DEFAULT 1,
    enabled INTEGER NOT NULL DEFAULT 1,
    auto_move INTEGER NOT NULL DEFAULT 0,
    confidence_threshold REAL NOT NULL DEFAULT 0.85,
    action_mode TEXT NOT NULL DEFAULT 'move',
    use_ai INTEGER NOT NULL DEFAULT 1,
    last_event_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS execution_batches (
    id TEXT PRIMARY KEY,
    job_id TEXT,
    source TEXT NOT NULL DEFAULT 'manual',
    mode TEXT NOT NULL DEFAULT 'execute',
    status TEXT NOT NULL DEFAULT 'applied',
    total_items INTEGER NOT NULL DEFAULT 0,
    succeeded_items INTEGER NOT NULL DEFAULT 0,
    failed_items INTEGER NOT NULL DEFAULT 0,
    rolled_back INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    rolled_back_at TEXT
);

CREATE TABLE IF NOT EXISTS transactions (
    id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL,
    file_item_id TEXT NOT NULL,
    src_path TEXT NOT NULL,
    dst_path TEXT NOT NULL,
    action TEXT NOT NULL,
    sha256 TEXT NOT NULL DEFAULT '',
    original_name TEXT NOT NULL DEFAULT '',
    sidecars_moved_json TEXT NOT NULL DEFAULT '[]',
    cleaned_dirs_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'applied',
    error_message TEXT NOT NULL DEFAULT '',
    meta_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    reverted_at TEXT,
    FOREIGN KEY(batch_id) REFERENCES execution_batches(id)
);

CREATE INDEX IF NOT EXISTS idx_tx_batch ON transactions(batch_id);
CREATE INDEX IF NOT EXISTS idx_tx_item ON transactions(file_item_id);

CREATE TABLE IF NOT EXISTS agent_sessions (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL DEFAULT 'fast',
    scope_json TEXT NOT NULL DEFAULT '{}',
    unlocked_sensitive_json TEXT NOT NULL DEFAULT '[]',
    summary_text TEXT NOT NULL DEFAULT '',
    compacted_before_msg_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_messages (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    reasoning_content TEXT NOT NULL DEFAULT '',
    trace_json TEXT NOT NULL DEFAULT '[]',
    citations_json TEXT NOT NULL DEFAULT '[]',
    usage_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    FOREIGN KEY(session_id) REFERENCES agent_sessions(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_agent_msg_session ON agent_messages(session_id, created_at);

CREATE TABLE IF NOT EXISTS agent_proposals (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    message_id TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    preview_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'pending',
    batch_id TEXT NOT NULL DEFAULT '',
    result_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    FOREIGN KEY(session_id) REFERENCES agent_sessions(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_agent_prop_session ON agent_proposals(session_id, created_at);

CREATE TABLE IF NOT EXISTS agent_memory (
    id TEXT PRIMARY KEY,
    mem_key TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL DEFAULT 'general',
    content TEXT NOT NULL,
    source_session_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS duplicate_dismissals (
    item_a TEXT NOT NULL,
    item_b TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'any',
    created_at TEXT NOT NULL,
    PRIMARY KEY(item_a, item_b)
);

CREATE TABLE IF NOT EXISTS volumes (
    volume_id TEXT PRIMARY KEY,
    volume_guid TEXT NOT NULL DEFAULT '',
    serial_number TEXT NOT NULL DEFAULT '',
    label TEXT NOT NULL DEFAULT '',
    fs_type TEXT NOT NULL DEFAULT '',
    total_bytes INTEGER NOT NULL DEFAULT 0,
    free_bytes INTEGER NOT NULL DEFAULT 0,
    last_mount_letter TEXT NOT NULL DEFAULT '',
    checkpoint_path TEXT NOT NULL DEFAULT '',
    is_online INTEGER NOT NULL DEFAULT 1,
    last_seen_at TEXT,
    active_strategy_json TEXT NOT NULL DEFAULT '{}',
    disk_rules_json TEXT NOT NULL DEFAULT '[]',
    default_archive_mode TEXT NOT NULL DEFAULT 'in_place',
    default_dest_relpath TEXT NOT NULL DEFAULT '',
    default_rename_enabled INTEGER NOT NULL DEFAULT 0,
    preserve_ctime INTEGER NOT NULL DEFAULT 1,
    checkpoint_synced_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

FTS_SQL_TEMPLATE = """
CREATE VIRTUAL TABLE IF NOT EXISTS file_items_fts USING fts5(
    original_name,
    caption,
    ocr_text,
    doc_snippet,
    tags_text,
    content='file_items',
    content_rowid='rowid',
    tokenize='{tokenizer}'
);

CREATE TRIGGER IF NOT EXISTS file_items_ai AFTER INSERT ON file_items BEGIN
    INSERT INTO file_items_fts(rowid, original_name, caption, ocr_text, doc_snippet, tags_text)
    VALUES (new.rowid, new.original_name, new.caption, new.ocr_text, new.doc_snippet, new.tags_text);
END;

CREATE TRIGGER IF NOT EXISTS file_items_ad AFTER DELETE ON file_items BEGIN
    INSERT INTO file_items_fts(file_items_fts, rowid, original_name, caption, ocr_text, doc_snippet, tags_text)
    VALUES ('delete', old.rowid, old.original_name, old.caption, old.ocr_text, old.doc_snippet, old.tags_text);
END;

CREATE TRIGGER IF NOT EXISTS file_items_au AFTER UPDATE ON file_items BEGIN
    INSERT INTO file_items_fts(file_items_fts, rowid, original_name, caption, ocr_text, doc_snippet, tags_text)
    VALUES ('delete', old.rowid, old.original_name, old.caption, old.ocr_text, old.doc_snippet, old.tags_text);
    INSERT INTO file_items_fts(rowid, original_name, caption, ocr_text, doc_snippet, tags_text)
    VALUES (new.rowid, new.original_name, new.caption, new.ocr_text, new.doc_snippet, new.tags_text);
END;
"""


INSTALLER_EXTS = frozenset(
    {".exe", ".msi", ".iso", ".dmg", ".pkg", ".zip", ".rar", ".7z", ".tar", ".gz", ".whl", ".apk"}
)
_LARGE_INSTALLER_EXTS = frozenset(
    {".exe", ".msi", ".dmg", ".pkg", ".iso", ".img", ".apk", ".whl", ".appimage", ".deb", ".rpm"}
)
_LARGE_ARCHIVE_EXTS = frozenset(
    {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".tgz", ".tbz2", ".zst"}
)
_LARGE_VIDEO_EXTS = frozenset(
    {
        ".mp4", ".mov", ".mkv", ".avi", ".wmv", ".flv", ".webm",
        ".m4v", ".ts", ".m2ts", ".mts", ".mpg", ".mpeg", ".braw", ".r3d",
    }
)
_LARGE_DESIGN_EXTS = frozenset(
    {
        ".psd", ".psb", ".ai", ".xd", ".fig", ".sketch", ".blend", ".c4d",
        ".max", ".ma", ".mb", ".prproj", ".aep", ".drp", ".fcpxml",
        ".eps", ".cdr", ".indd", ".xcf", ".kra",
    }
)
_LARGE_DOCUMENT_EXTS = frozenset(
    {
        ".pdf", ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx", ".xlsm",
        ".csv", ".tsv", ".rtf", ".odt", ".ods", ".odp", ".txt", ".md",
        ".epub", ".mobi", ".pages", ".numbers",
    }
)
LARGE_CATEGORY_LABELS: dict[str, str] = {
    "video": "大视频",
    "archive": "压缩包",
    "installer": "安装包/镜像",
    "design": "设计工程",
    "document": "大文档",
    "other": "其他大文件",
}
HIGH_RISK_EXTS = frozenset(
    {".db", ".sqlite", ".sqlite3", ".vhd", ".vhdx", ".vmdk", ".kdbx", ".pfx", ".key", ".pem"}
)
LOW_RISK_EXTS = frozenset(
    {
        ".exe", ".msi", ".dmg", ".pkg", ".iso", ".zip", ".rar", ".7z",
        ".tar", ".gz", ".bz2", ".xz", ".apk", ".whl", ".tmp", ".log",
    }
)
_SYSTEM_PATH_SEGMENTS = frozenset(
    {
        "system volume information",
        "$recycle.bin",
    }
)
_SYSTEM_WIN_TOP_DIRS = frozenset(
    {
        "windows",
        "program files",
        "program files (x86)",
        "programdata",
        "windowsapps",
    }
)
_SYSTEM_POSIX_PREFIXES = ("/etc", "/usr", "/bin", "/sbin", "/boot", "/proc", "/sys", "/dev")
_SENSITIVE_DOC_NAME_TOKENS = (
    "合同", "contract", "协议", "agreement", "证件", "身份证",
    "护照", "病历", "发票", "财务", "薪资", "工资条",
)
_SENSITIVE_DOC_CATEGORIES = frozenset(
    {"document", "documents", "contract", "contracts", "finance", "legal", "privacy", "sensitive"}
)
_FAST_TAG_SOURCES = ("rule", "asset_rule", "fast_tag", "extension", "pass3a")
_AI_TAG_SOURCES = ("vlm", "vlm_cache", "llm", "ocr_llm", "near_dup", "siglip_onnx")


def _extract_ext_lower(item: dict[str, Any]) -> str:
    raw = str(item.get("ext") or "").strip().lower()
    if not raw:
        cur = str(item.get("current_path") or item.get("source_path") or item.get("original_name") or "")
        raw = Path(cur).suffix.strip().lower() if cur else ""
    if raw and not raw.startswith("."):
        raw = "." + raw
    return raw


def classify_large_category(item: dict[str, Any]) -> str:
    """Classify an item into video/archive/installer/design/document/other."""
    ext_low = _extract_ext_lower(item)
    media_kind = str(item.get("media_kind") or "").strip().lower()
    if ext_low in HIGH_RISK_EXTS:
        return "other"
    if ext_low in _LARGE_INSTALLER_EXTS:
        return "installer"
    if ext_low in _LARGE_ARCHIVE_EXTS:
        return "archive"
    if media_kind == "video" or ext_low in _LARGE_VIDEO_EXTS:
        return "video"
    if media_kind == "design" or ext_low in _LARGE_DESIGN_EXTS:
        return "design"
    if media_kind == "document" or ext_low in _LARGE_DOCUMENT_EXTS:
        return "document"
    return "other"


def _is_system_like_path(path_str: str) -> bool:
    if not path_str:
        return False
    norm = os.path.normcase(os.path.realpath(os.path.abspath(path_str)))
    parts = [p.rstrip("\\/").lower() for p in Path(norm).parts[:-1] if p]
    if any(seg in _SYSTEM_PATH_SEGMENTS for seg in parts):
        return True
    if len(parts) >= 2 and parts[1] in _SYSTEM_WIN_TOP_DIRS:
        return True
    # Protect AppData except user Temp (AppData\Local\Temp), which stores disposable temps and test tmpdirs.
    for idx, seg in enumerate(parts):
        if seg == "appdata":
            rest = parts[idx + 1 :]
            if len(rest) >= 2 and rest[0] == "local" and rest[1] == "temp":
                return False
            return True
    if os.name != "nt":
        for prefix in _SYSTEM_POSIX_PREFIXES:
            if norm == prefix or norm.startswith(prefix + "/"):
                return True
    return False


def assess_large_file(
    item: dict[str, Any],
    *,
    now_ts: float | None = None,
    probe_stat: bool = True,
) -> dict[str, Any]:
    """Return a copy of `item` annotated with last-used timing, category, and deletion risk."""
    now = time.time() if now_ts is None else float(now_ts)
    cur_path = str(item.get("current_path") or item.get("source_path") or "").strip()
    raw_mtime_ns = int(item.get("mtime_ns") or 0)
    raw_atime_ns = int(item.get("atime_ns") or 0)

    if raw_atime_ns <= 0 and probe_stat and cur_path:
        try:
            st = os.stat(to_long_path(Path(cur_path)))
            raw_atime_ns = int(getattr(st, "st_atime_ns", 0) or 0)
            if raw_mtime_ns <= 0:
                raw_mtime_ns = int(getattr(st, "st_mtime_ns", 0) or 0)
        except OSError:
            raw_atime_ns = 0

    effective_atime_ns = raw_atime_ns if raw_atime_ns > 0 else raw_mtime_ns
    last_used_ns = max(effective_atime_ns, raw_mtime_ns)
    if last_used_ns > 0:
        last_used_sec = last_used_ns / 1_000_000_000
        last_used_iso = datetime.fromtimestamp(last_used_sec, tz=UTC).isoformat(timespec="seconds")
        days_since_used = max(0, int((now - last_used_sec) // 86400))
    else:
        last_used_iso = ""
        days_since_used = 0

    large_category = classify_large_category(item)
    large_category_label = LARGE_CATEGORY_LABELS[large_category]
    ext_low = _extract_ext_lower(item)
    media_kind = str(item.get("media_kind") or "").strip().lower()
    name_low = str(item.get("original_name") or (Path(cur_path).name if cur_path else "")).lower()
    is_sens_doc = bool(item.get("sensitive")) and (
        large_category == "document"
        or media_kind == "document"
        or str(item.get("category_id") or "").strip().lower() in _SENSITIVE_DOC_CATEGORIES
        or any(tok in name_low for tok in _SENSITIVE_DOC_NAME_TOKENS)
    )

    if ext_low in HIGH_RISK_EXTS:
        delete_risk = "high"
        delete_risk_label = "高风险 · 慎删"
        delete_risk_reason = f"关键数据/虚拟机/密钥文件（{ext_low}），删除可能导致数据或凭证丢失"
    elif bool(item.get("is_project_dir")):
        delete_risk = "high"
        delete_risk_label = "高风险 · 慎删"
        delete_risk_reason = "属于工程项目目录，删除可能破坏项目依赖或源码"
    elif _is_system_like_path(cur_path):
        delete_risk = "high"
        delete_risk_label = "高风险 · 慎删"
        delete_risk_reason = "位于系统或应用数据目录，删除可能影响系统或软件运行"
    elif is_sens_doc:
        delete_risk = "high"
        delete_risk_label = "高风险 · 慎删"
        delete_risk_reason = "被标记为敏感文档/合同资料，请务必人工核实后再处理"
    elif last_used_ns <= 0:
        delete_risk = "high"
        delete_risk_label = "高风险 · 慎删"
        delete_risk_reason = "缺少可靠的修改或访问时间记录，建议先预览确认"
    elif days_since_used <= 14:
        delete_risk = "high"
        delete_risk_label = "高风险 · 慎删"
        delete_risk_reason = f"最近 {days_since_used} 天内有修改或访问记录（14 天内活跃），建议保留"
    elif ext_low in LOW_RISK_EXTS and days_since_used > 30:
        delete_risk = "low"
        delete_risk_label = "低风险 · 可清理"
        delete_risk_reason = f"安装包/压缩包/临时文件且超过 {days_since_used} 天未使用（>30 天），通常可安全清理"
    elif ext_low in LOW_RISK_EXTS:
        delete_risk = "medium"
        delete_risk_label = "中风险 · 建议先预览"
        delete_risk_reason = f"安装包/压缩包距今 {days_since_used} 天未使用（15–30 天），建议确认是否仍需使用"
    else:
        delete_risk = "medium"
        delete_risk_label = "中风险 · 建议先预览"
        delete_risk_reason = f"{large_category_label}距今 {days_since_used} 天未使用，可能包含重要内容，建议先预览"

    annotated = dict(item)
    annotated["atime_ns"] = effective_atime_ns
    annotated["last_used_iso"] = last_used_iso
    annotated["days_since_used"] = days_since_used
    annotated["large_category"] = large_category
    annotated["large_category_label"] = large_category_label
    annotated["delete_risk"] = delete_risk
    annotated["delete_risk_label"] = delete_risk_label
    annotated["delete_risk_reason"] = delete_risk_reason
    return annotated


def _norm_fs_path(raw: str | Path) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    resolved = os.path.realpath(os.path.abspath(s))
    if os.name == "nt":
        drive, tail = os.path.splitdrive(resolved)
        if drive and tail in ("", "\\", "/"):
            return f"{drive}\\"
        return resolved.rstrip("\\/")
    if resolved == "/":
        return "/"
    return resolved.rstrip("/")


def _norm_fs_key(raw: str | Path) -> str:
    norm = _norm_fs_path(raw)
    return os.path.normcase(norm) if norm else ""


def _dir_matches_prefix_key(norm_dir_key: str, norm_prefix_key: str) -> bool:
    if not norm_prefix_key:
        return True
    if norm_dir_key == norm_prefix_key:
        return True
    sep = "\\" if os.name == "nt" else "/"
    prefix_with_sep = norm_prefix_key if norm_prefix_key.endswith(sep) else norm_prefix_key + sep
    return norm_dir_key.startswith(prefix_with_sep)


def _file_matches_prefix_cached(
    raw_file_path: str,
    norm_prefix_key: str,
    dir_cache: dict[str, str],
) -> bool:
    if not norm_prefix_key:
        return True
    parent_raw = os.path.dirname(raw_file_path)
    parent_key = dir_cache.get(parent_raw)
    if parent_key is None:
        parent_key = _norm_fs_key(parent_raw) if parent_raw else _norm_fs_key(raw_file_path)
        dir_cache[parent_raw] = parent_key
    if _dir_matches_prefix_key(parent_key, norm_prefix_key):
        return True
    return False


def _decode_json(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return default


def row_to_file_item(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["is_project_dir"] = bool(d["is_project_dir"])
    d["sensitive"] = bool(d["sensitive"])
    d["rename_enabled"] = None if d["rename_enabled"] is None else bool(d["rename_enabled"])
    d["metadata"] = _decode_json(d.pop("metadata_json", "{}"), {})
    d["sidecars"] = _decode_json(d.pop("sidecars_json", "[]"), [])
    d["tags"] = _decode_json(d.pop("tags_json", "[]"), [])
    d.pop("tags_text", None)
    return d


def row_to_rule(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["enabled"] = bool(d["enabled"])
    d["sensitive"] = bool(d["sensitive"])
    d["rename_enabled"] = None if d["rename_enabled"] is None else bool(d["rename_enabled"])
    d["spec"] = _decode_json(d.pop("spec_json", "{}"), {})
    d["actions"] = _decode_json(d.pop("actions_json", "{}"), {})
    d["stop_on_match"] = bool(d.get("stop_on_match", 1))
    d["conflict_policy"] = str(d.get("conflict_policy") or "rename_new")
    return d


def row_to_watch(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["in_place"] = bool(d["in_place"])
    d["recursive"] = bool(d["recursive"])
    d["enabled"] = bool(d["enabled"])
    d["auto_move"] = bool(d["auto_move"])
    d["use_ai"] = bool(d["use_ai"])
    return d


def row_to_job(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["in_place"] = bool(d["in_place"])
    d["recursive"] = bool(d["recursive"])
    d["use_ai"] = bool(d["use_ai"])
    d["skipped_project_list"] = _decode_json(d.pop("skipped_projects_json", "[]"), [])
    metrics = _decode_json(d.pop("metrics_json", "{}"), {})
    if isinstance(metrics, dict) and metrics:
        d["metrics"] = metrics
    strategy = _decode_json(d.pop("strategy_json", "{}"), {})
    d["strategy"] = strategy if isinstance(strategy, dict) else {}
    d["volume_id"] = str(d.get("volume_id") or "")
    d["phase"] = str(d.get("phase") or "")
    pass_metrics = _decode_json(d.pop("pass_metrics_json", "{}"), {})
    d["pass_metrics"] = pass_metrics if isinstance(pass_metrics, dict) else {}
    d["job_mode"] = str(d.get("job_mode") or "standard")
    return d


def row_to_volume(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["is_online"] = bool(d.get("is_online", 0))
    d["default_rename_enabled"] = bool(d.get("default_rename_enabled", 0))
    d["preserve_ctime"] = bool(d.get("preserve_ctime", 1))
    d["total_bytes"] = int(d.get("total_bytes") or 0)
    d["free_bytes"] = int(d.get("free_bytes") or 0)
    active_strategy = _decode_json(d.pop("active_strategy_json", "{}"), {})
    d["active_strategy"] = active_strategy if isinstance(active_strategy, dict) else {}
    disk_rules = _decode_json(d.pop("disk_rules_json", "[]"), [])
    d["disk_rules"] = disk_rules if isinstance(disk_rules, list) else []
    files_indexed = int(d.get("files_indexed") or 0)
    indexed_bytes = int(d.get("indexed_bytes") or 0)
    d["files_indexed"] = files_indexed
    d["online_items"] = (
        int(d["online_items"])
        if d.get("online_items") is not None
        else (files_indexed if d["is_online"] else 0)
    )
    d["indexed_bytes"] = indexed_bytes
    return d


def _normalize_mount_root(mount: str) -> str:
    raw = (mount or "").strip()
    if not raw:
        return ""
    if len(raw) == 2 and raw[1] == ":" and raw[0].isalpha():
        return f"{raw[0].upper()}:\\"
    if len(raw) >= 3 and raw[1] == ":" and raw[0].isalpha() and raw[2:].strip("\\/") == "":
        return f"{raw[0].upper()}:\\"
    if raw == "/":
        return "/"
    return raw.rstrip("\\/")


def _remap_mount_path(path_str: str, old_mount: str, new_mount: str) -> str:
    if not path_str or not old_mount or not new_mount:
        return path_str
    old_norm = _normalize_mount_root(old_mount)
    new_norm = _normalize_mount_root(new_mount)
    if not old_norm or not new_norm:
        return path_str

    is_old_drive = len(old_norm) == 3 and old_norm[1:3] == ":\\"
    is_new_drive = len(new_norm) == 3 and new_norm[1:3] == ":\\"
    if is_old_drive:
        if len(path_str) >= 2 and path_str[1] == ":" and path_str[0].upper() == old_norm[0].upper():
            rest = path_str[2:].lstrip("\\/")
            if not rest:
                return new_norm
            if is_new_drive:
                return f"{new_norm}{rest.replace('/', '\\')}"
            sep = "\\" if "\\" in new_norm else "/"
            return f"{new_norm.rstrip('\\/')}{sep}{rest.replace('/', sep).replace('\\', sep)}"
        return path_str

    old_clean = old_norm.replace("\\", "/").rstrip("/")
    path_clean = path_str.replace("\\", "/")
    case_insensitive = ":" in old_clean or "\\" in old_mount
    old_cmp = old_clean.lower() if case_insensitive else old_clean
    path_cmp = path_clean.lower() if case_insensitive else path_clean
    if path_cmp == old_cmp:
        return new_norm
    if path_cmp.startswith(old_cmp + "/"):
        rest = path_clean[len(old_clean) + 1 :]
        if is_new_drive:
            return f"{new_norm}{rest.replace('/', '\\')}"
        sep = "\\" if ("\\" in new_norm or ":" in new_norm) else "/"
        return f"{new_norm.rstrip('\\/')}{sep}{rest.replace('/', sep)}"
    return path_str


def row_to_tx(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["sidecars_moved"] = _decode_json(d.pop("sidecars_moved_json", "[]"), [])
    d["cleaned_dirs"] = _decode_json(d.pop("cleaned_dirs_json", "[]"), [])
    meta = _decode_json(d.pop("meta_json", "{}"), {})
    d["meta"] = meta if isinstance(meta, dict) else {}
    return d


def row_to_agent_session(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    scope = _decode_json(d.pop("scope_json", "{}"), {})
    d["scope"] = scope if isinstance(scope, dict) else {}
    unlocked = _decode_json(d.pop("unlocked_sensitive_json", "[]"), [])
    d["unlocked_sensitive"] = unlocked if isinstance(unlocked, list) else []
    return d


def row_to_agent_message(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    trace = _decode_json(d.pop("trace_json", "[]"), [])
    d["trace"] = trace if isinstance(trace, list) else []
    citations = _decode_json(d.pop("citations_json", "[]"), [])
    d["citations"] = citations if isinstance(citations, list) else []
    usage = _decode_json(d.pop("usage_json", "{}"), {})
    d["usage"] = usage if isinstance(usage, dict) else {}
    return d


def row_to_agent_proposal(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    payload = _decode_json(d.pop("payload_json", "{}"), {})
    d["payload"] = payload if isinstance(payload, dict) else {}
    preview = _decode_json(d.pop("preview_json", "{}"), {})
    d["preview"] = preview if isinstance(preview, dict) else {}
    result = _decode_json(d.pop("result_json", "{}"), {})
    d["result"] = result if isinstance(result, dict) else {}
    return d


class Database:
    """Thread-safe SQLite WAL + FTS5 store with persistent connection reuse."""

    _SCALAR_FILE_ITEM_COLS = (
        "current_path",
        "original_name",
        "ext",
        "media_kind",
        "size_bytes",
        "mtime_ns",
        "atime_ns",
        "partial_hash",
        "sha256",
        "phash",
        "dhash",
        "width",
        "height",
        "duration_sec",
        "captured_at",
        "thumb_relpath",
        "category_id",
        "subcategory_id",
        "proposed_subcategory",
        "confidence",
        "caption",
        "ocr_text",
        "doc_snippet",
        "suggested_filename",
        "sensitive_reason",
        "reasoning",
        "classified_by",
        "model_used",
        "destination_path",
        "planned_action",
        "status",
        "error_message",
        "job_id",
        "volume_id",
        "rel_path",
    )

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._session_depth = 0
        self._fts_tokenizer = "trigram"
        self.vec_enabled = False
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=10000;")
        conn.execute("PRAGMA cache_size=-16000;")
        conn.execute("PRAGMA temp_store=MEMORY;")
        self.vec_enabled = self._try_load_sqlite_vec(conn)
        return conn

    @staticmethod
    def _try_load_sqlite_vec(conn: sqlite3.Connection) -> bool:
        try:
            import sqlite_vec

            conn.enable_load_extension(True)
            try:
                sqlite_vec.load(conn)
            finally:
                try:
                    conn.enable_load_extension(False)
                except Exception:
                    pass
            return True
        except Exception:
            return False

    def _get_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = self._connect()
        return self._conn

    def close(self) -> None:
        """Close the persistent SQLite connection cleanly (safe to call multiple times)."""
        with self._lock:
            conn = self._conn
            self._conn = None
            if conn is not None:
                try:
                    if conn.in_transaction:
                        conn.commit()
                except Exception:
                    pass
                try:
                    conn.close()
                except Exception:
                    pass

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    @contextmanager
    def session(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self._get_conn()
            is_outer = self._session_depth == 0
            self._session_depth += 1
            try:
                yield conn
                if is_outer and conn.in_transaction:
                    conn.commit()
            except Exception:
                if is_outer and conn.in_transaction:
                    conn.rollback()
                raise
            finally:
                self._session_depth -= 1

    def _init_schema(self) -> None:
        with self.session() as conn:
            conn.executescript(SCHEMA_SQL)
            # Idempotent lightweight migrations for existing local SQLite databases
            job_cols = {
                r["name"] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()
            }
            if "skipped_projects_json" not in job_cols:
                conn.execute(
                    "ALTER TABLE jobs ADD COLUMN skipped_projects_json TEXT NOT NULL DEFAULT '[]'"
                )
            if "metrics_json" not in job_cols:
                conn.execute(
                    "ALTER TABLE jobs ADD COLUMN metrics_json TEXT NOT NULL DEFAULT '{}'"
                )
            if "volume_id" not in job_cols:
                conn.execute(
                    "ALTER TABLE jobs ADD COLUMN volume_id TEXT NOT NULL DEFAULT ''"
                )
            if "strategy_json" not in job_cols:
                conn.execute(
                    "ALTER TABLE jobs ADD COLUMN strategy_json TEXT NOT NULL DEFAULT '{}'"
                )
            if "phase" not in job_cols:
                conn.execute(
                    "ALTER TABLE jobs ADD COLUMN phase TEXT NOT NULL DEFAULT ''"
                )
            if "pass_metrics_json" not in job_cols:
                conn.execute(
                    "ALTER TABLE jobs ADD COLUMN pass_metrics_json TEXT NOT NULL DEFAULT '{}'"
                )
            if "job_mode" not in job_cols:
                conn.execute(
                    "ALTER TABLE jobs ADD COLUMN job_mode TEXT NOT NULL DEFAULT 'standard'"
                )

            fi_cols = {
                r["name"] for r in conn.execute("PRAGMA table_info(file_items)").fetchall()
            }
            if "atime_ns" not in fi_cols:
                conn.execute(
                    "ALTER TABLE file_items ADD COLUMN atime_ns INTEGER NOT NULL DEFAULT 0"
                )
            if "volume_id" not in fi_cols:
                conn.execute(
                    "ALTER TABLE file_items ADD COLUMN volume_id TEXT NOT NULL DEFAULT ''"
                )
            if "rel_path" not in fi_cols:
                conn.execute(
                    "ALTER TABLE file_items ADD COLUMN rel_path TEXT NOT NULL DEFAULT ''"
                )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_file_items_vol_rel ON file_items(volume_id, rel_path)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_file_items_vol_partial ON file_items(volume_id, size_bytes, partial_hash)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_file_items_vol_size ON file_items(volume_id, size_bytes)"
            )

            batch_cols = {
                r["name"] for r in conn.execute("PRAGMA table_info(execution_batches)").fetchall()
            }
            if "mode" not in batch_cols:
                conn.execute(
                    "ALTER TABLE execution_batches ADD COLUMN mode TEXT NOT NULL DEFAULT 'execute'"
                )
                conn.execute(
                    """
                    UPDATE execution_batches
                    SET mode = 'quarantine'
                    WHERE source IN ('dedup_batch', 'quarantine') AND mode = 'execute'
                    """
                )
            if "status" not in batch_cols:
                conn.execute(
                    "ALTER TABLE execution_batches ADD COLUMN status TEXT NOT NULL DEFAULT 'applied'"
                )
                conn.execute(
                    """
                    UPDATE execution_batches
                    SET status = 'rolled_back'
                    WHERE rolled_back = 1 AND status = 'applied'
                    """
                )

            rule_cols = {
                r["name"] for r in conn.execute("PRAGMA table_info(rules)").fetchall()
            }
            if "spec_json" not in rule_cols:
                conn.execute(
                    "ALTER TABLE rules ADD COLUMN spec_json TEXT NOT NULL DEFAULT '{}'"
                )
            if "actions_json" not in rule_cols:
                conn.execute(
                    "ALTER TABLE rules ADD COLUMN actions_json TEXT NOT NULL DEFAULT '{}'"
                )
            if "stop_on_match" not in rule_cols:
                conn.execute(
                    "ALTER TABLE rules ADD COLUMN stop_on_match INTEGER NOT NULL DEFAULT 1"
                )
            if "conflict_policy" not in rule_cols:
                conn.execute(
                    "ALTER TABLE rules ADD COLUMN conflict_policy TEXT NOT NULL DEFAULT 'rename_new'"
                )

            tx_cols = {
                r["name"] for r in conn.execute("PRAGMA table_info(transactions)").fetchall()
            }
            if "meta_json" not in tx_cols:
                conn.execute(
                    "ALTER TABLE transactions ADD COLUMN meta_json TEXT NOT NULL DEFAULT '{}'"
                )

            ag_sess_cols = {
                r["name"] for r in conn.execute("PRAGMA table_info(agent_sessions)").fetchall()
            }
            if "summary_text" not in ag_sess_cols:
                conn.execute(
                    "ALTER TABLE agent_sessions ADD COLUMN summary_text TEXT NOT NULL DEFAULT ''"
                )
            if "compacted_before_msg_id" not in ag_sess_cols:
                conn.execute(
                    "ALTER TABLE agent_sessions ADD COLUMN compacted_before_msg_id TEXT NOT NULL DEFAULT ''"
                )

            try:
                conn.executescript(FTS_SQL_TEMPLATE.format(tokenizer="trigram"))
                self._fts_tokenizer = "trigram"
            except sqlite3.OperationalError:
                conn.executescript(FTS_SQL_TEMPLATE.format(tokenizer="unicode61"))
                self._fts_tokenizer = "unicode61"

            # v0.9 semantic vector metadata + backing blob tables + sqlite-vec virtual tables
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS semantic_index_meta (
                    item_id TEXT NOT NULL,
                    modality TEXT NOT NULL,
                    model_id TEXT NOT NULL DEFAULT '',
                    content_sig TEXT NOT NULL DEFAULT '',
                    chunk_count INTEGER NOT NULL DEFAULT 1,
                    indexed_at TEXT NOT NULL,
                    PRIMARY KEY (item_id, modality)
                );

                CREATE TABLE IF NOT EXISTS vec_visual_map (
                    rowid INTEGER PRIMARY KEY AUTOINCREMENT,
                    item_id TEXT NOT NULL UNIQUE,
                    volume_id TEXT NOT NULL DEFAULT '',
                    media_kind TEXT NOT NULL DEFAULT '',
                    embedding_blob BLOB NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_vec_visual_vol ON vec_visual_map(volume_id);

                CREATE TABLE IF NOT EXISTS vec_doc_map (
                    rowid INTEGER PRIMARY KEY AUTOINCREMENT,
                    item_id TEXT NOT NULL,
                    volume_id TEXT NOT NULL DEFAULT '',
                    chunk_idx INTEGER NOT NULL,
                    chunk_text TEXT NOT NULL,
                    embedding_blob BLOB NOT NULL,
                    UNIQUE (item_id, chunk_idx)
                );
                CREATE INDEX IF NOT EXISTS idx_vec_doc_map_item ON vec_doc_map(item_id);
                CREATE INDEX IF NOT EXISTS idx_vec_doc_map_vol ON vec_doc_map(volume_id);
                """
            )
            if self.vec_enabled:
                try:
                    conn.execute(
                        "CREATE VIRTUAL TABLE IF NOT EXISTS vec_visual USING vec0(embedding float[768] distance_metric=cosine)"
                    )
                    conn.execute(
                        "CREATE VIRTUAL TABLE IF NOT EXISTS vec_doc USING vec0(embedding float[512] distance_metric=cosine)"
                    )
                except sqlite3.OperationalError:
                    self.vec_enabled = False

    def recover_interrupted_jobs(self) -> int:
        """Mark stale queued/running jobs as paused after an unclean server restart."""
        now = utc_now_iso()
        with self.session() as conn:
            cur = conn.execute(
                """
                UPDATE jobs
                SET status = 'paused',
                    current_file = '',
                    error_message = CASE
                        WHEN error_message = '' THEN 'Interrupted by restart — click Resume to continue (cached files skipped automatically).'
                        ELSE error_message
                    END,
                    updated_at = ?
                WHERE status IN ('running', 'queued')
                """,
                (now,),
            )
        return cur.rowcount

    @property
    def fts_tokenizer(self) -> str:
        return self._fts_tokenizer

    # ---- Jobs ----

    def create_job(
        self,
        source_dir: str,
        dest_root: str,
        *,
        in_place: bool = False,
        recursive: bool = True,
        action_mode: str = "move",
        use_ai: bool = True,
        volume_id: str = "",
        strategy: dict[str, Any] | None = None,
        phase: str = "",
        pass_metrics: dict[str, Any] | None = None,
        job_mode: str = "standard",
    ) -> dict[str, Any]:
        now = utc_now_iso()
        job_id = f"job_{uuid.uuid4().hex[:12]}"
        strategy_json = json.dumps(strategy or {}, ensure_ascii=False)
        pass_metrics_json = json.dumps(pass_metrics or {}, ensure_ascii=False)
        with self.session() as conn:
            conn.execute(
                """
                INSERT INTO jobs (
                    id, source_dir, dest_root, in_place, recursive, action_mode, use_ai,
                    volume_id, strategy_json, phase, pass_metrics_json, job_mode,
                    status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?)
                """,
                (
                    job_id,
                    source_dir,
                    dest_root,
                    int(in_place),
                    int(recursive),
                    action_mode,
                    int(use_ai),
                    volume_id,
                    strategy_json,
                    str(phase or ""),
                    pass_metrics_json,
                    str(job_mode or "standard"),
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return row_to_job(row)

    def update_job(self, job_id: str, **fields: Any) -> dict[str, Any] | None:
        if not fields:
            return self.get_job(job_id)
        allowed = {
            "status",
            "total_files",
            "processed_files",
            "classified_files",
            "cached_files",
            "skipped_projects",
            "skipped_projects_json",
            "failed_files",
            "current_file",
            "error_message",
            "metrics_json",
            "volume_id",
            "strategy_json",
            "phase",
            "pass_metrics_json",
            "job_mode",
            "started_at",
            "finished_at",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if "skipped_project_list" in fields:
            updates["skipped_projects_json"] = json.dumps(
                fields["skipped_project_list"], ensure_ascii=False
            )
        if "metrics" in fields:
            updates["metrics_json"] = json.dumps(fields["metrics"] or {}, ensure_ascii=False)
        if "strategy" in fields:
            updates["strategy_json"] = json.dumps(fields["strategy"] or {}, ensure_ascii=False)
        if "pass_metrics" in fields:
            updates["pass_metrics_json"] = json.dumps(
                fields["pass_metrics"] or {}, ensure_ascii=False
            )
        updates["updated_at"] = utc_now_iso()
        set_clause = ", ".join(f"{k} = ?" for k in updates)
        values = [*updates.values(), job_id]
        with self.session() as conn:
            conn.execute(f"UPDATE jobs SET {set_clause} WHERE id = ?", values)
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return row_to_job(row) if row else None

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self.session() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return row_to_job(row) if row else None

    def list_jobs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.session() as conn:
            rows = conn.execute(
                "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [row_to_job(r) for r in rows]

    # ---- File Items ----

    def get_file_item(self, item_id: str) -> dict[str, Any] | None:
        with self.session() as conn:
            row = conn.execute("SELECT * FROM file_items WHERE id = ?", (item_id,)).fetchone()
        return row_to_file_item(row) if row else None

    def get_file_item_by_source(self, source_path: str) -> dict[str, Any] | None:
        with self.session() as conn:
            row = conn.execute(
                "SELECT * FROM file_items WHERE source_path = ?", (source_path,)
            ).fetchone()
        return row_to_file_item(row) if row else None

    def get_file_item_by_sha256(self, sha256: str) -> dict[str, Any] | None:
        if not sha256:
            return None
        with self.session() as conn:
            row = conn.execute(
                """
                SELECT * FROM file_items
                WHERE sha256 = ? AND classified_by IN ('vlm', 'vlm_cache', 'llm', 'ocr_llm', 'rule', 'manual')
                ORDER BY updated_at DESC LIMIT 1
                """,
                (sha256,),
            ).fetchone()
        return row_to_file_item(row) if row else None

    def find_by_size_and_partial(
        self, size_bytes: int, partial_hash: str, exclude_source: str = ""
    ) -> list[dict[str, Any]]:
        """Find catalog items matching size_bytes + partial_hash for lazy full SHA-256 collision resolution."""
        if not partial_hash:
            return []
        with self.session() as conn:
            if exclude_source:
                rows = conn.execute(
                    """
                    SELECT * FROM file_items
                    WHERE size_bytes = ? AND partial_hash = ? AND source_path != ?
                    ORDER BY updated_at DESC
                    """,
                    (int(size_bytes), partial_hash, exclude_source),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM file_items
                    WHERE size_bytes = ? AND partial_hash = ?
                    ORDER BY updated_at DESC
                    """,
                    (int(size_bytes), partial_hash),
                ).fetchall()
        return [row_to_file_item(r) for r in rows]

    def list_classified_phashes(self, limit: int = 8000) -> list[dict[str, Any]]:
        """Return previously VLM- or manually-classified visual items with pHash for near-dup reuse."""
        with self.session() as conn:
            rows = conn.execute(
                """
                SELECT id, source_path, original_name, phash, dhash, metadata_json,
                       category_id, subcategory_id, proposed_subcategory, confidence,
                       caption, ocr_text, tags_json, suggested_filename,
                       sensitive, sensitive_reason, model_used
                FROM file_items
                WHERE phash != '' AND classified_by IN ('vlm', 'manual') AND sensitive = 0
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["tags"] = _decode_json(d.pop("tags_json", "[]"), [])
            d["metadata"] = _decode_json(d.pop("metadata_json", "{}"), {})
            d["sensitive"] = bool(d["sensitive"])
            out.append(d)
        return out

    def _build_file_item_update_patch(self, data: dict[str, Any], now: str) -> dict[str, Any]:
        patch: dict[str, Any] = {}
        for col in self._SCALAR_FILE_ITEM_COLS:
            if col in data:
                patch[col] = data[col]
        if "is_project_dir" in data:
            patch["is_project_dir"] = int(bool(data["is_project_dir"]))
        if "sensitive" in data:
            patch["sensitive"] = int(bool(data["sensitive"]))
        if "rename_enabled" in data:
            patch["rename_enabled"] = (
                None if data["rename_enabled"] is None else int(bool(data["rename_enabled"]))
            )
        if "tags" in data:
            tags = data["tags"] or []
            patch["tags_json"] = json.dumps(tags, ensure_ascii=False)
            patch["tags_text"] = " ".join(str(t) for t in tags)
        if "metadata" in data:
            patch["metadata_json"] = json.dumps(data["metadata"] or {}, ensure_ascii=False)
        if "sidecars" in data:
            patch["sidecars_json"] = json.dumps(data["sidecars"] or [], ensure_ascii=False)
        if patch:
            explicit_ts = data.get("updated_at")
            patch["updated_at"] = str(explicit_ts) if explicit_ts else now
        return patch

    def _upsert_one_in_conn(
        self, conn: sqlite3.Connection, data: dict[str, Any], now: str
    ) -> dict[str, Any]:
        source_path = data["source_path"]
        item_id = data.get("id") or f"fi_{uuid.uuid4().hex[:14]}"
        tags = data.get("tags") or []
        tags_json = json.dumps(tags, ensure_ascii=False)
        tags_text = " ".join(str(t) for t in tags)
        metadata_json = json.dumps(data.get("metadata") or {}, ensure_ascii=False)
        sidecars_json = json.dumps(data.get("sidecars") or [], ensure_ascii=False)
        ts_updated = str(data["updated_at"]) if data.get("updated_at") else now
        ts_created = str(data["created_at"]) if data.get("created_at") else ts_updated

        update_cols: list[str] = []
        for col in self._SCALAR_FILE_ITEM_COLS:
            if col in data:
                update_cols.append(f"{col} = excluded.{col}")
        if "is_project_dir" in data:
            update_cols.append("is_project_dir = excluded.is_project_dir")
        if "sensitive" in data:
            update_cols.append("sensitive = excluded.sensitive")
        if "rename_enabled" in data:
            update_cols.append("rename_enabled = excluded.rename_enabled")
        if "tags" in data:
            update_cols.append("tags_json = excluded.tags_json")
            update_cols.append("tags_text = excluded.tags_text")
        if "metadata" in data:
            update_cols.append("metadata_json = excluded.metadata_json")
        if "sidecars" in data:
            update_cols.append("sidecars_json = excluded.sidecars_json")
        update_cols.append("updated_at = excluded.updated_at")
        conflict_clause = ", ".join(update_cols)

        conn.execute(
            f"""
            INSERT INTO file_items (
                id, source_path, current_path, original_name, ext, media_kind,
                is_project_dir, size_bytes, mtime_ns, atime_ns, partial_hash, sha256,
                phash, dhash, width, height, duration_sec, captured_at,
                metadata_json, sidecars_json, thumb_relpath,
                category_id, subcategory_id, proposed_subcategory, confidence,
                caption, ocr_text, doc_snippet, tags_text, tags_json,
                suggested_filename, rename_enabled, sensitive, sensitive_reason,
                reasoning, classified_by, model_used, destination_path,
                planned_action, status, error_message, job_id,
                volume_id, rel_path,
                created_at, updated_at
            ) VALUES (
                ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?, ?,
                ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?,
                ?, ?
            )
            ON CONFLICT(source_path) DO UPDATE SET {conflict_clause}
            """,
            (
                item_id,
                source_path,
                data.get("current_path", source_path),
                data.get("original_name") or Path(source_path).name,
                data.get("ext", ""),
                data.get("media_kind", "other"),
                int(bool(data.get("is_project_dir", False))),
                int(data.get("size_bytes", 0)),
                int(data.get("mtime_ns", 0)),
                int(data.get("atime_ns", 0)),
                data.get("partial_hash", ""),
                data.get("sha256", ""),
                data.get("phash", ""),
                data.get("dhash", ""),
                data.get("width"),
                data.get("height"),
                data.get("duration_sec"),
                data.get("captured_at"),
                metadata_json,
                sidecars_json,
                data.get("thumb_relpath", ""),
                data.get("category_id", "other"),
                data.get("subcategory_id", "misc"),
                data.get("proposed_subcategory", ""),
                float(data.get("confidence", 0.0)),
                data.get("caption", ""),
                data.get("ocr_text", ""),
                data.get("doc_snippet", ""),
                tags_text,
                tags_json,
                data.get("suggested_filename", ""),
                None if data.get("rename_enabled") is None else int(bool(data["rename_enabled"])),
                int(bool(data.get("sensitive", False))),
                data.get("sensitive_reason", ""),
                data.get("reasoning", ""),
                data.get("classified_by", "pending"),
                data.get("model_used", ""),
                data.get("destination_path", ""),
                data.get("planned_action", "move"),
                data.get("status", "pending"),
                data.get("error_message", ""),
                data.get("job_id"),
                data.get("volume_id", ""),
                data.get("rel_path", ""),
                ts_created,
                ts_updated,
            ),
        )
        row = conn.execute(
            "SELECT * FROM file_items WHERE source_path = ?", (source_path,)
        ).fetchone()
        return row_to_file_item(row)

    def upsert_file_item(self, data: dict[str, Any]) -> dict[str, Any]:
        now = utc_now_iso()
        with self.session() as conn:
            return self._upsert_one_in_conn(conn, data, now)

    def upsert_file_items_batch(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Upsert many file items in a single SQLite transaction."""
        if not items:
            return []
        now = utc_now_iso()
        results: list[dict[str, Any]] = []
        with self.session() as conn:
            for item in items:
                results.append(self._upsert_one_in_conn(conn, item, now))
        return results

    def update_file_item(self, item_id: str, **fields: Any) -> dict[str, Any] | None:
        now = utc_now_iso()
        patch = self._build_file_item_update_patch(fields, now)
        with self.session() as conn:
            if patch:
                set_clause = ", ".join(f"{k} = ?" for k in patch)
                cur = conn.execute(
                    f"UPDATE file_items SET {set_clause} WHERE id = ?",
                    [*patch.values(), item_id],
                )
                if cur.rowcount == 0:
                    return None
            row = conn.execute("SELECT * FROM file_items WHERE id = ?", (item_id,)).fetchone()
        return row_to_file_item(row) if row else None

    def update_file_items_bulk(self, patches: list[tuple[str, dict[str, Any]]]) -> int:
        """Apply many (item_id, fields) updates in one SQLite transaction. Returns total rows updated."""
        if not patches:
            return 0
        now = utc_now_iso()
        updated = 0
        with self.session() as conn:
            for item_id, fields in patches:
                patch = self._build_file_item_update_patch(fields, now)
                if not patch:
                    continue
                set_clause = ", ".join(f"{k} = ?" for k in patch)
                cur = conn.execute(
                    f"UPDATE file_items SET {set_clause} WHERE id = ?",
                    [*patch.values(), item_id],
                )
                updated += cur.rowcount
        return updated

    def query_file_items(
        self,
        *,
        q: str = "",
        statuses: list[str] | None = None,
        category_id: str | None = None,
        subcategory_id: str | None = None,
        media_kind: str | None = None,
        sensitive: bool | None = None,
        job_id: str | None = None,
        volume_id: str | None = None,
        min_confidence: float | None = None,
        max_confidence: float | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        has_proposal: bool | None = None,
        classified_by: list[str] | None = None,
        orientation: str | None = None,
        has_alpha: bool | None = None,
        sort: str = "updated_desc",
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        where: list[str] = []
        params: list[Any] = []

        if statuses:
            placeholders = ",".join("?" for _ in statuses)
            where.append(f"f.status IN ({placeholders})")
            params.extend(statuses)
        if category_id:
            where.append("f.category_id = ?")
            params.append(category_id)
        if subcategory_id:
            where.append("f.subcategory_id = ?")
            params.append(subcategory_id)
        if media_kind:
            where.append("f.media_kind = ?")
            params.append(media_kind)
        if sensitive is not None:
            where.append("f.sensitive = ?")
            params.append(int(sensitive))
        if job_id:
            where.append("f.job_id = ?")
            params.append(job_id)
        if volume_id:
            where.append("f.volume_id = ?")
            params.append(volume_id)
        if min_confidence is not None:
            where.append("f.confidence >= ?")
            params.append(min_confidence)
        if max_confidence is not None:
            where.append("f.confidence <= ?")
            params.append(max_confidence)
        if date_from:
            where.append("COALESCE(f.captured_at, f.created_at) >= ?")
            params.append(date_from)
        if date_to:
            where.append("COALESCE(f.captured_at, f.created_at) <= ?")
            params.append(date_to)
        if has_proposal is True:
            where.append("f.proposed_subcategory != ''")
        elif has_proposal is False:
            where.append("f.proposed_subcategory = ''")
        if classified_by:
            placeholders = ",".join("?" for _ in classified_by)
            where.append(f"f.classified_by IN ({placeholders})")
            params.extend(classified_by)
        if orientation:
            orient_norm = orientation.strip().lower()
            if orient_norm == "landscape":
                where.append("json_extract(f.metadata_json, '$.orientation') IN ('landscape', 'horizontal')")
            elif orient_norm == "portrait":
                where.append("json_extract(f.metadata_json, '$.orientation') IN ('portrait', 'vertical')")
            else:
                where.append("json_extract(f.metadata_json, '$.orientation') = ?")
                params.append(orient_norm)
        if has_alpha is True:
            where.append("json_extract(f.metadata_json, '$.has_alpha') = 1")
        elif has_alpha is False:
            where.append("COALESCE(json_extract(f.metadata_json, '$.has_alpha'), 0) = 0")

        query_clean = (q or "").strip()
        if query_clean:
            tokens = [t for t in query_clean.split() if t]
            use_fts = (
                self._fts_tokenizer == "trigram"
                and all(len(t) >= 3 for t in tokens)
            )
            if use_fts:
                fts_expr = " AND ".join('"' + t.replace('"', '""') + '"' for t in tokens)
                where.append(
                    "f.rowid IN (SELECT rowid FROM file_items_fts WHERE file_items_fts MATCH ?)"
                )
                params.append(fts_expr)
            else:
                for tok in tokens:
                    like = f"%{tok}%"
                    where.append(
                        "("
                        "f.original_name LIKE ? OR "
                        "f.caption LIKE ? OR "
                        "f.ocr_text LIKE ? OR "
                        "f.doc_snippet LIKE ? OR "
                        "f.tags_text LIKE ? OR "
                        "f.category_id LIKE ? OR "
                        "f.subcategory_id LIKE ?"
                        ")"
                    )
                    params.extend([like] * 7)

        where_sql = ("WHERE " + " AND ".join(where)) if where else ""
        order_map = {
            "updated_desc": "f.updated_at DESC",
            "confidence_asc": "f.confidence ASC, f.updated_at DESC",
            "confidence_desc": "f.confidence DESC, f.updated_at DESC",
            "size_desc": "f.size_bytes DESC",
            "name_asc": "f.original_name COLLATE NOCASE ASC",
            "date_desc": "COALESCE(f.captured_at, f.created_at) DESC",
        }
        order_sql = order_map.get(sort, "f.updated_at DESC")

        with self.session() as conn:
            total = conn.execute(
                f"SELECT COUNT(*) FROM file_items f {where_sql}", params
            ).fetchone()[0]
            rows = conn.execute(
                f"SELECT f.* FROM file_items f {where_sql} ORDER BY {order_sql} LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
        return [row_to_file_item(r) for r in rows], int(total)

    def list_items_by_ids(self, item_ids: list[str]) -> list[dict[str, Any]]:
        if not item_ids:
            return []
        placeholders = ",".join("?" for _ in item_ids)
        with self.session() as conn:
            rows = conn.execute(
                f"SELECT * FROM file_items WHERE id IN ({placeholders})", item_ids
            ).fetchall()
        return [row_to_file_item(r) for r in rows]

    def list_all_active_for_dedup(self) -> list[dict[str, Any]]:
        with self.session() as conn:
            rows = conn.execute(
                """
                SELECT * FROM file_items
                WHERE status NOT IN ('trashed', 'quarantined', 'skipped')
                  AND is_project_dir = 0
                ORDER BY size_bytes DESC, created_at ASC
                """
            ).fetchall()
        return [row_to_file_item(r) for r in rows]

    def export_all_items(self) -> list[dict[str, Any]]:
        with self.session() as conn:
            rows = conn.execute("SELECT * FROM file_items ORDER BY updated_at DESC").fetchall()
        return [row_to_file_item(r) for r in rows]

    def get_pending_destination_collisions(self) -> set[str]:
        """Return lowercased destination_path values targeted by 2+ pending/approved items."""
        with self.session() as conn:
            rows = conn.execute(
                """
                SELECT LOWER(destination_path) AS dp
                FROM file_items
                WHERE status IN ('needs_review', 'approved') AND destination_path != ''
                GROUP BY LOWER(destination_path)
                HAVING COUNT(*) > 1
                """
            ).fetchall()
        return {str(r["dp"]) for r in rows}

    def list_referenced_thumbnails(self) -> set[str]:
        with self.session() as conn:
            rows = conn.execute(
                "SELECT thumb_relpath FROM file_items WHERE thumb_relpath != ''"
            ).fetchall()
        return {str(r["thumb_relpath"]).replace("\\", "/") for r in rows}

    def optimize_database(self) -> dict[str, int]:
        """Optimize FTS5 index, VACUUM, and truncate WAL safely on the persistent connection."""
        before = self.db_path.stat().st_size if self.db_path.exists() else 0
        with self._lock:
            conn = self._get_conn()
            conn.execute("INSERT INTO file_items_fts(file_items_fts) VALUES('optimize');")
            if conn.in_transaction:
                conn.commit()
            prev_iso = conn.isolation_level
            try:
                conn.isolation_level = None
                conn.execute("VACUUM;")
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            finally:
                conn.isolation_level = prev_iso
        after = self.db_path.stat().st_size if self.db_path.exists() else 0
        return {"bytes_before": before, "bytes_after": after, "reclaimed_bytes": max(0, before - after)}

    # ---- Duplicate Dismissals ----

    def dismiss_duplicate_pair(self, item_a: str, item_b: str, kind: str = "any") -> None:
        a, b = sorted((item_a, item_b))
        with self.session() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO duplicate_dismissals (item_a, item_b, kind, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (a, b, kind, utc_now_iso()),
            )

    def get_dismissed_pairs(self) -> set[tuple[str, str]]:
        with self.session() as conn:
            rows = conn.execute("SELECT item_a, item_b FROM duplicate_dismissals").fetchall()
        return {(r["item_a"], r["item_b"]) for r in rows}

    # ---- Rules ----

    def list_rules(self, enabled_only: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM rules"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY priority ASC, created_at ASC"
        with self.session() as conn:
            rows = conn.execute(sql).fetchall()
        return [row_to_rule(r) for r in rows]

    def create_rule(self, data: dict[str, Any]) -> dict[str, Any]:
        rule_id = data.get("id") or f"rule_{uuid.uuid4().hex[:10]}"
        now = utc_now_iso()
        spec_val = data.get("spec")
        spec_json = (
            spec_val
            if isinstance(spec_val, str)
            else json.dumps(spec_val or {}, ensure_ascii=False)
        )
        if "spec_json" in data and spec_val is None:
            spec_json = str(data["spec_json"] or "{}")
        actions_val = data.get("actions")
        actions_json = (
            actions_val
            if isinstance(actions_val, str)
            else json.dumps(actions_val or {}, ensure_ascii=False)
        )
        if "actions_json" in data and actions_val is None:
            actions_json = str(data["actions_json"] or "{}")
        stop_on_match = int(bool(data.get("stop_on_match", True)))
        conflict_policy = str(data.get("conflict_policy") or "rename_new")
        with self.session() as conn:
            conn.execute(
                """
                INSERT INTO rules (
                    id, name, priority, enabled, ext_pattern, name_regex, source_glob,
                    keyword, min_size_bytes, max_size_bytes, category_id, subcategory_id,
                    sensitive, rename_enabled, spec_json, actions_json,
                    stop_on_match, conflict_policy, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rule_id,
                    data["name"],
                    int(data.get("priority", 100)),
                    int(bool(data.get("enabled", True))),
                    data.get("ext_pattern", ""),
                    data.get("name_regex", ""),
                    data.get("source_glob", ""),
                    data.get("keyword", ""),
                    data.get("min_size_bytes"),
                    data.get("max_size_bytes"),
                    data.get("category_id", ""),
                    data.get("subcategory_id", ""),
                    int(bool(data.get("sensitive", False))),
                    None
                    if data.get("rename_enabled") is None
                    else int(bool(data["rename_enabled"])),
                    spec_json,
                    actions_json,
                    stop_on_match,
                    conflict_policy,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM rules WHERE id = ?", (rule_id,)).fetchone()
        return row_to_rule(row)

    def update_rule(self, rule_id: str, data: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {
            "name",
            "priority",
            "enabled",
            "ext_pattern",
            "name_regex",
            "source_glob",
            "keyword",
            "min_size_bytes",
            "max_size_bytes",
            "category_id",
            "subcategory_id",
            "sensitive",
            "rename_enabled",
            "stop_on_match",
            "conflict_policy",
            "spec_json",
            "actions_json",
        }
        patch: dict[str, Any] = {}
        for k, v in data.items():
            if k == "spec":
                patch["spec_json"] = v if isinstance(v, str) else json.dumps(v or {}, ensure_ascii=False)
                continue
            if k == "actions":
                patch["actions_json"] = v if isinstance(v, str) else json.dumps(v or {}, ensure_ascii=False)
                continue
            if k not in allowed:
                continue
            if k in ("enabled", "sensitive", "stop_on_match"):
                patch[k] = int(bool(v))
            elif k == "rename_enabled":
                patch[k] = None if v is None else int(bool(v))
            else:
                patch[k] = v
        if not patch:
            with self.session() as conn:
                row = conn.execute("SELECT * FROM rules WHERE id = ?", (rule_id,)).fetchone()
            return row_to_rule(row) if row else None
        set_clause = ", ".join(f"{k} = ?" for k in patch)
        with self.session() as conn:
            conn.execute(f"UPDATE rules SET {set_clause} WHERE id = ?", [*patch.values(), rule_id])
            row = conn.execute("SELECT * FROM rules WHERE id = ?", (rule_id,)).fetchone()
        return row_to_rule(row) if row else None

    def delete_rule(self, rule_id: str) -> bool:
        with self.session() as conn:
            cur = conn.execute("DELETE FROM rules WHERE id = ?", (rule_id,))
        return cur.rowcount > 0

    # ---- Proposed Subcategories ----

    def record_proposed_subcategory(
        self, category_id: str, slug: str, label_zh: str, label_en: str
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self.session() as conn:
            existing = conn.execute(
                "SELECT * FROM proposed_subcategories WHERE category_id = ? AND slug = ?",
                (category_id, slug),
            ).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE proposed_subcategories
                    SET sample_count = sample_count + 1, updated_at = ?
                    WHERE id = ?
                    """,
                    (now, existing["id"]),
                )
                row = conn.execute(
                    "SELECT * FROM proposed_subcategories WHERE id = ?", (existing["id"],)
                ).fetchone()
                return dict(row)
            pid = f"prop_{uuid.uuid4().hex[:10]}"
            conn.execute(
                """
                INSERT INTO proposed_subcategories (
                    id, category_id, slug, label_zh, label_en, sample_count,
                    status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 1, 'pending', ?, ?)
                """,
                (pid, category_id, slug, label_zh, label_en, now, now),
            )
            row = conn.execute(
                "SELECT * FROM proposed_subcategories WHERE id = ?", (pid,)
            ).fetchone()
        return dict(row)

    def list_proposed_subcategories(self, status: str | None = "pending") -> list[dict[str, Any]]:
        with self.session() as conn:
            if status:
                rows = conn.execute(
                    """
                    SELECT * FROM proposed_subcategories
                    WHERE status = ? ORDER BY sample_count DESC, updated_at DESC
                    """,
                    (status,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM proposed_subcategories ORDER BY updated_at DESC"
                ).fetchall()
        return [dict(r) for r in rows]

    def update_proposed_subcategory(
        self, proposal_id: str, status: str, merged_into: str = ""
    ) -> dict[str, Any] | None:
        with self.session() as conn:
            conn.execute(
                """
                UPDATE proposed_subcategories
                SET status = ?, merged_into = ?, updated_at = ?
                WHERE id = ?
                """,
                (status, merged_into, utc_now_iso(), proposal_id),
            )
            row = conn.execute(
                "SELECT * FROM proposed_subcategories WHERE id = ?", (proposal_id,)
            ).fetchone()
        return dict(row) if row else None

    # ---- Watched Folders ----

    def list_watched_folders(self) -> list[dict[str, Any]]:
        with self.session() as conn:
            rows = conn.execute("SELECT * FROM watched_folders ORDER BY created_at DESC").fetchall()
        return [row_to_watch(r) for r in rows]

    def get_watched_folder(self, watch_id: str) -> dict[str, Any] | None:
        with self.session() as conn:
            row = conn.execute("SELECT * FROM watched_folders WHERE id = ?", (watch_id,)).fetchone()
        return row_to_watch(row) if row else None

    def upsert_watched_folder(self, data: dict[str, Any]) -> dict[str, Any]:
        now = utc_now_iso()
        source_dir = str(Path(data["source_dir"]).resolve())
        with self.session() as conn:
            existing = conn.execute(
                "SELECT * FROM watched_folders WHERE source_dir = ?", (source_dir,)
            ).fetchone()
            if existing:
                wid = existing["id"]
                conn.execute(
                    """
                    UPDATE watched_folders
                    SET dest_root = ?, in_place = ?, recursive = ?, enabled = ?,
                        auto_move = ?, confidence_threshold = ?, action_mode = ?,
                        use_ai = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        data.get("dest_root", existing["dest_root"]),
                        int(bool(data.get("in_place", existing["in_place"]))),
                        int(bool(data.get("recursive", existing["recursive"]))),
                        int(bool(data.get("enabled", existing["enabled"]))),
                        int(bool(data.get("auto_move", existing["auto_move"]))),
                        float(data.get("confidence_threshold", existing["confidence_threshold"])),
                        data.get("action_mode", existing["action_mode"]),
                        int(bool(data.get("use_ai", existing["use_ai"]))),
                        now,
                        wid,
                    ),
                )
            else:
                wid = f"wf_{uuid.uuid4().hex[:10]}"
                conn.execute(
                    """
                    INSERT INTO watched_folders (
                        id, source_dir, dest_root, in_place, recursive, enabled,
                        auto_move, confidence_threshold, action_mode, use_ai,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        wid,
                        source_dir,
                        data.get("dest_root", ""),
                        int(bool(data.get("in_place", False))),
                        int(bool(data.get("recursive", True))),
                        int(bool(data.get("enabled", True))),
                        int(bool(data.get("auto_move", False))),
                        float(data.get("confidence_threshold", 0.85)),
                        data.get("action_mode", "move"),
                        int(bool(data.get("use_ai", True))),
                        now,
                        now,
                    ),
                )
            row = conn.execute("SELECT * FROM watched_folders WHERE id = ?", (wid,)).fetchone()
        return row_to_watch(row)

    def touch_watched_folder(self, watch_id: str) -> None:
        now = utc_now_iso()
        with self.session() as conn:
            conn.execute(
                "UPDATE watched_folders SET last_event_at = ?, updated_at = ? WHERE id = ?",
                (now, now, watch_id),
            )

    def delete_watched_folder(self, watch_id: str) -> bool:
        with self.session() as conn:
            cur = conn.execute("DELETE FROM watched_folders WHERE id = ?", (watch_id,))
        return cur.rowcount > 0

    # ---- Execution Batches & Transactions (Undo Ledger) ----

    def create_batch(
        self,
        total_items: int,
        source: str = "manual",
        job_id: str | None = None,
        *,
        mode: str = "execute",
        status: str = "applied",
    ) -> str:
        batch_id = f"batch_{uuid.uuid4().hex[:12]}"
        with self.session() as conn:
            conn.execute(
                """
                INSERT INTO execution_batches (id, job_id, source, mode, status, total_items, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (batch_id, job_id, source, mode, status, total_items, utc_now_iso()),
            )
        return batch_id

    def finalize_batch(self, batch_id: str, succeeded: int, failed: int) -> None:
        with self.session() as conn:
            conn.execute(
                """
                UPDATE execution_batches
                SET succeeded_items = ?, failed_items = ?
                WHERE id = ?
                """,
                (succeeded, failed, batch_id),
            )

    def update_batch_status(self, batch_id: str, status: str) -> None:
        with self.session() as conn:
            conn.execute(
                "UPDATE execution_batches SET status = ? WHERE id = ?",
                (status, batch_id),
            )

    def mark_batch_rolled_back(self, batch_id: str) -> None:
        with self.session() as conn:
            conn.execute(
                """
                UPDATE execution_batches
                SET rolled_back = 1, status = 'rolled_back', rolled_back_at = ?
                WHERE id = ?
                """,
                (utc_now_iso(), batch_id),
            )

    def record_transaction(
        self,
        batch_id: str,
        file_item_id: str,
        src_path: str,
        dst_path: str,
        action: str,
        *,
        sha256: str = "",
        original_name: str = "",
        sidecars_moved: list[dict[str, str]] | None = None,
        cleaned_dirs: list[str] | None = None,
        status: str = "applied",
        error_message: str = "",
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        tx_id = f"tx_{uuid.uuid4().hex[:12]}"
        with self.session() as conn:
            conn.execute(
                """
                INSERT INTO transactions (
                    id, batch_id, file_item_id, src_path, dst_path, action,
                    sha256, original_name, sidecars_moved_json, cleaned_dirs_json,
                    status, error_message, meta_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tx_id,
                    batch_id,
                    file_item_id,
                    src_path,
                    dst_path,
                    action,
                    sha256,
                    original_name,
                    json.dumps(sidecars_moved or [], ensure_ascii=False),
                    json.dumps(cleaned_dirs or [], ensure_ascii=False),
                    status,
                    error_message,
                    json.dumps(meta or {}, ensure_ascii=False),
                    utc_now_iso(),
                ),
            )
            row = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
        return row_to_tx(row)

    def mark_transaction_reverted(self, tx_id: str) -> None:
        with self.session() as conn:
            conn.execute(
                "UPDATE transactions SET status = 'reverted', reverted_at = ? WHERE id = ?",
                (utc_now_iso(), tx_id),
            )

    def mark_transaction_status(self, tx_id: str, status: str) -> None:
        with self.session() as conn:
            conn.execute(
                "UPDATE transactions SET status = ? WHERE id = ?",
                (status, tx_id),
            )

    def get_transaction(self, tx_id: str) -> dict[str, Any] | None:
        with self.session() as conn:
            row = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
        return row_to_tx(row) if row else None

    def list_batches(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.session() as conn:
            rows = conn.execute(
                "SELECT * FROM execution_batches ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
            batches = []
            for r in rows:
                d = dict(r)
                d["rolled_back"] = bool(d["rolled_back"])
                tx_rows = conn.execute(
                    "SELECT * FROM transactions WHERE batch_id = ? ORDER BY created_at DESC",
                    (d["id"],),
                ).fetchall()
                d["transactions"] = [row_to_tx(t) for t in tx_rows]
                batches.append(d)
        return batches

    def get_batch_transactions(self, batch_id: str) -> list[dict[str, Any]]:
        with self.session() as conn:
            rows = conn.execute(
                "SELECT * FROM transactions WHERE batch_id = ? ORDER BY created_at DESC",
                (batch_id,),
            ).fetchall()
        return [row_to_tx(r) for r in rows]

    # ---- Volumes & Disk Memory ----

    def _select_volume_with_stats_sql(self, where_sql: str = "", order_sql: str = "") -> str:
        return (
            "SELECT v.*, "
            "COALESCE(s.files_indexed, 0) AS files_indexed, "
            "COALESCE(s.indexed_bytes, 0) AS indexed_bytes "
            "FROM volumes v "
            "LEFT JOIN ("
            "  SELECT volume_id, COUNT(*) AS files_indexed, COALESCE(SUM(size_bytes), 0) AS indexed_bytes "
            "  FROM file_items "
            "  WHERE volume_id != '' AND status != 'trashed' "
            "  GROUP BY volume_id"
            ") s ON s.volume_id = v.volume_id "
            f"{where_sql} {order_sql}"
        )

    def upsert_volume(self, data: dict[str, Any]) -> dict[str, Any]:
        volume_id = str(data["volume_id"]).strip()
        if not volume_id:
            raise ValueError("volume_id is required")
        now = utc_now_iso()

        normalized = dict(data)
        if "mount_letter" in normalized and "last_mount_letter" not in normalized:
            normalized["last_mount_letter"] = normalized["mount_letter"]

        active_strategy_val = normalized.get("active_strategy")
        if active_strategy_val is not None:
            active_strategy_json = (
                active_strategy_val
                if isinstance(active_strategy_val, str)
                else json.dumps(active_strategy_val or {}, ensure_ascii=False)
            )
        else:
            active_strategy_json = str(normalized.get("active_strategy_json") or "{}")

        disk_rules_val = normalized.get("disk_rules")
        if disk_rules_val is not None:
            disk_rules_json = (
                disk_rules_val
                if isinstance(disk_rules_val, str)
                else json.dumps(disk_rules_val or [], ensure_ascii=False)
            )
        else:
            disk_rules_json = str(normalized.get("disk_rules_json") or "[]")

        scalar_cols = (
            "volume_guid",
            "serial_number",
            "label",
            "fs_type",
            "total_bytes",
            "free_bytes",
            "last_mount_letter",
            "checkpoint_path",
            "last_seen_at",
            "default_archive_mode",
            "default_dest_relpath",
            "checkpoint_synced_at",
        )
        bool_cols = ("is_online", "default_rename_enabled", "preserve_ctime")
        update_cols: list[str] = []
        for col in scalar_cols:
            if col in normalized:
                update_cols.append(f"{col} = excluded.{col}")
        for col in bool_cols:
            if col in normalized:
                update_cols.append(f"{col} = excluded.{col}")
        if "active_strategy" in normalized or "active_strategy_json" in normalized:
            update_cols.append("active_strategy_json = excluded.active_strategy_json")
        if "disk_rules" in normalized or "disk_rules_json" in normalized:
            update_cols.append("disk_rules_json = excluded.disk_rules_json")
        update_cols.append("updated_at = excluded.updated_at")
        conflict_clause = ", ".join(update_cols)

        with self.session() as conn:
            conn.execute(
                f"""
                INSERT INTO volumes (
                    volume_id, volume_guid, serial_number, label, fs_type,
                    total_bytes, free_bytes, last_mount_letter, checkpoint_path,
                    is_online, last_seen_at, active_strategy_json, disk_rules_json,
                    default_archive_mode, default_dest_relpath, default_rename_enabled,
                    preserve_ctime, checkpoint_synced_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(volume_id) DO UPDATE SET {conflict_clause}
                """,
                (
                    volume_id,
                    str(normalized.get("volume_guid") or ""),
                    str(normalized.get("serial_number") or ""),
                    str(normalized.get("label") or ""),
                    str(normalized.get("fs_type") or ""),
                    int(normalized.get("total_bytes") or 0),
                    int(normalized.get("free_bytes") or 0),
                    str(normalized.get("last_mount_letter") or ""),
                    str(normalized.get("checkpoint_path") or ""),
                    int(bool(normalized.get("is_online", True))),
                    normalized.get("last_seen_at"),
                    active_strategy_json,
                    disk_rules_json,
                    str(normalized.get("default_archive_mode") or "in_place"),
                    str(normalized.get("default_dest_relpath") or ""),
                    int(bool(normalized.get("default_rename_enabled", False))),
                    int(bool(normalized.get("preserve_ctime", True))),
                    normalized.get("checkpoint_synced_at"),
                    now,
                    now,
                ),
            )
            row = conn.execute(
                self._select_volume_with_stats_sql("WHERE v.volume_id = ?"),
                (volume_id,),
            ).fetchone()
        return row_to_volume(row)

    def get_volume(self, volume_id: str) -> dict[str, Any] | None:
        if not volume_id:
            return None
        with self.session() as conn:
            row = conn.execute(
                self._select_volume_with_stats_sql("WHERE v.volume_id = ?"),
                (volume_id,),
            ).fetchone()
        return row_to_volume(row) if row else None

    def list_volumes(self) -> list[dict[str, Any]]:
        with self.session() as conn:
            rows = conn.execute(
                self._select_volume_with_stats_sql(
                    order_sql="ORDER BY v.is_online DESC, COALESCE(v.last_seen_at, v.updated_at) DESC, v.volume_id ASC"
                )
            ).fetchall()
        return [row_to_volume(r) for r in rows]

    def update_volume(self, volume_id: str, **fields: Any) -> dict[str, Any] | None:
        if not volume_id:
            return None
        allowed_scalars = {
            "volume_guid",
            "serial_number",
            "label",
            "fs_type",
            "total_bytes",
            "free_bytes",
            "last_mount_letter",
            "checkpoint_path",
            "last_seen_at",
            "default_archive_mode",
            "default_dest_relpath",
            "checkpoint_synced_at",
            "active_strategy_json",
            "disk_rules_json",
        }
        allowed_bools = {"is_online", "default_rename_enabled", "preserve_ctime"}

        patch: dict[str, Any] = {}
        for k, v in fields.items():
            if k == "mount_letter" and "last_mount_letter" not in fields:
                patch["last_mount_letter"] = str(v or "")
            elif k == "active_strategy":
                patch["active_strategy_json"] = (
                    v if isinstance(v, str) else json.dumps(v or {}, ensure_ascii=False)
                )
            elif k == "disk_rules":
                patch["disk_rules_json"] = (
                    v if isinstance(v, str) else json.dumps(v or [], ensure_ascii=False)
                )
            elif k in allowed_bools:
                patch[k] = int(bool(v))
            elif k in allowed_scalars:
                if k in ("total_bytes", "free_bytes"):
                    patch[k] = int(v or 0)
                else:
                    patch[k] = v

        with self.session() as conn:
            if patch:
                patch["updated_at"] = utc_now_iso()
                set_clause = ", ".join(f"{k} = ?" for k in patch)
                cur = conn.execute(
                    f"UPDATE volumes SET {set_clause} WHERE volume_id = ?",
                    [*patch.values(), volume_id],
                )
                if cur.rowcount == 0:
                    return None
            row = conn.execute(
                self._select_volume_with_stats_sql("WHERE v.volume_id = ?"),
                (volume_id,),
            ).fetchone()
        return row_to_volume(row) if row else None

    def mark_offline_volumes(self, online_ids: set[str]) -> int:
        now = utc_now_iso()
        with self.session() as conn:
            if online_ids:
                placeholders = ",".join("?" for _ in online_ids)
                cur = conn.execute(
                    f"UPDATE volumes SET is_online = 0, updated_at = ? "
                    f"WHERE is_online != 0 AND volume_id NOT IN ({placeholders})",
                    [now, *sorted(online_ids)],
                )
            else:
                cur = conn.execute(
                    "UPDATE volumes SET is_online = 0, updated_at = ? WHERE is_online != 0",
                    (now,),
                )
        return int(cur.rowcount)

    def find_item_by_volume_relpath(self, volume_id: str, rel_path: str) -> dict[str, Any] | None:
        norm_rel = (rel_path or "").strip().replace("\\", "/").lstrip("/")
        if not volume_id or not norm_rel:
            return None
        with self.session() as conn:
            row = conn.execute(
                """
                SELECT * FROM file_items
                WHERE volume_id = ? AND rel_path = ?
                ORDER BY updated_at DESC LIMIT 1
                """,
                (volume_id, norm_rel),
            ).fetchone()
            if row is None:
                row = conn.execute(
                    """
                    SELECT * FROM file_items
                    WHERE volume_id = ? AND rel_path = ? COLLATE NOCASE
                    ORDER BY updated_at DESC LIMIT 1
                    """,
                    (volume_id, norm_rel),
                ).fetchone()
        return row_to_file_item(row) if row else None

    def find_item_by_volume_partial(
        self,
        volume_id: str,
        size_bytes: int,
        partial_hash: str,
        exclude_source: str = "",
    ) -> dict[str, Any] | None:
        if not volume_id or not partial_hash or int(size_bytes) <= 0:
            return None
        with self.session() as conn:
            if exclude_source:
                row = conn.execute(
                    """
                    SELECT * FROM file_items
                    WHERE volume_id = ? AND size_bytes = ? AND partial_hash = ? AND source_path != ?
                    ORDER BY
                        CASE
                            WHEN classified_by = 'manual' THEN 0
                            WHEN classified_by NOT IN ('', 'pending', 'fallback') THEN 1
                            ELSE 2
                        END ASC,
                        updated_at DESC
                    LIMIT 1
                    """,
                    (volume_id, int(size_bytes), partial_hash, exclude_source),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT * FROM file_items
                    WHERE volume_id = ? AND size_bytes = ? AND partial_hash = ?
                    ORDER BY
                        CASE
                            WHEN classified_by = 'manual' THEN 0
                            WHEN classified_by NOT IN ('', 'pending', 'fallback') THEN 1
                            ELSE 2
                        END ASC,
                        updated_at DESC
                    LIMIT 1
                    """,
                    (volume_id, int(size_bytes), partial_hash),
                ).fetchone()
        return row_to_file_item(row) if row else None

    def remap_volume_mount_letter(self, volume_id: str, old_mount: str, new_mount: str) -> int:
        if not volume_id:
            return 0
        old_norm = _normalize_mount_root(old_mount)
        new_norm = _normalize_mount_root(new_mount)
        if not old_norm or not new_norm:
            return 0
        if old_norm.lower() == new_norm.lower():
            return 0

        now = utc_now_iso()
        remapped = 0
        with self.session() as conn:
            rows = conn.execute(
                """
                SELECT id, source_path, current_path, destination_path, sidecars_json
                FROM file_items
                WHERE volume_id = ?
                """,
                (volume_id,),
            ).fetchall()
            for r in rows:
                old_src = str(r["source_path"] or "")
                old_cur = str(r["current_path"] or "")
                old_dst = str(r["destination_path"] or "")
                old_sc = _decode_json(r["sidecars_json"], [])

                new_src = _remap_mount_path(old_src, old_norm, new_norm)
                new_cur = _remap_mount_path(old_cur, old_norm, new_norm)
                new_dst = _remap_mount_path(old_dst, old_norm, new_norm)
                new_sc = [
                    _remap_mount_path(str(s), old_norm, new_norm) for s in old_sc
                ] if isinstance(old_sc, list) else []

                if (
                    new_src == old_src
                    and new_cur == old_cur
                    and new_dst == old_dst
                    and new_sc == old_sc
                ):
                    continue

                # Avoid UNIQUE(source_path) collision with an already-existing different row
                effective_src = new_src
                if new_src != old_src:
                    clash = conn.execute(
                        "SELECT id FROM file_items WHERE source_path = ? AND id != ?",
                        (new_src, r["id"]),
                    ).fetchone()
                    if clash is not None:
                        effective_src = old_src

                conn.execute(
                    """
                    UPDATE file_items
                    SET source_path = ?, current_path = ?, destination_path = ?,
                        sidecars_json = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        effective_src,
                        new_cur,
                        new_dst,
                        json.dumps(new_sc, ensure_ascii=False),
                        now,
                        r["id"],
                    ),
                )
                remapped += 1

            conn.execute(
                "UPDATE volumes SET last_mount_letter = ?, updated_at = ? WHERE volume_id = ?",
                (new_norm, now, volume_id),
            )
        return remapped

    def list_items_by_volume(self, volume_id: str, limit: int = 50000) -> list[dict[str, Any]]:
        if not volume_id:
            return []
        with self.session() as conn:
            rows = conn.execute(
                "SELECT * FROM file_items WHERE volume_id = ? ORDER BY updated_at DESC LIMIT ?",
                (volume_id, int(limit)),
            ).fetchall()
        return [row_to_file_item(r) for r in rows]

    # ---- v0.8 Space Analytics, Dedup & Fast Pass Operations ----

    def rebuild_dir_stats(self, *, volume_id: str = "", root_path: str = "") -> dict[str, Any]:
        """Aggregate active file_items bottom-up into volume_dir_stats."""
        norm_root = _norm_fs_path(root_path) if root_path else ""
        norm_root_key = os.path.normcase(norm_root) if norm_root else ""
        now = utc_now_iso()

        where = ["status NOT IN ('trashed', 'quarantined')"]
        params: list[Any] = []
        if volume_id:
            where.append("volume_id = ?")
            params.append(volume_id)

        with self.session() as conn:
            rows = conn.execute(
                f"SELECT volume_id, current_path, size_bytes FROM file_items WHERE {' AND '.join(where)}",
                params,
            ).fetchall()

            dir_cache: dict[str, str] = {}
            dir_display_map: dict[tuple[str, str], str] = {}
            direct_counts: dict[tuple[str, str], int] = {}
            direct_bytes_map: dict[tuple[str, str], int] = {}
            direct_max_map: dict[tuple[str, str], int] = {}
            total_files = 0
            total_bytes = 0

            for r in rows:
                vid = str(r["volume_id"] or "")
                raw_path = str(r["current_path"] or "").strip()
                if not raw_path:
                    continue
                if norm_root_key and not _file_matches_prefix_cached(raw_path, norm_root_key, dir_cache):
                    continue
                sz = int(r["size_bytes"] or 0)
                parent_raw = os.path.dirname(raw_path)
                norm_parent = _norm_fs_path(parent_raw) if parent_raw else _norm_fs_path(raw_path)
                if not norm_parent:
                    continue
                parent_key = os.path.normcase(norm_parent)
                slot = (vid, parent_key)
                dir_display_map.setdefault(slot, norm_parent)
                direct_counts[slot] = direct_counts.get(slot, 0) + 1
                direct_bytes_map[slot] = direct_bytes_map.get(slot, 0) + sz
                if sz > direct_max_map.get(slot, 0):
                    direct_max_map[slot] = sz
                total_files += 1
                total_bytes += sz

            # Propagate direct stats upward to stop_root (norm_root or drive/fs root)
            agg: dict[tuple[str, str], dict[str, Any]] = {}
            for slot, d_count in direct_counts.items():
                vid, d_key = slot
                d_bytes = direct_bytes_map[slot]
                d_max = direct_max_map[slot]
                cur_display = dir_display_map[slot]
                cur_key = d_key

                # Walk upward collecting chain so depth can be assigned relative to stop_root
                chain: list[tuple[str, str]] = []
                while True:
                    chain.append((cur_key, cur_display))
                    if norm_root_key and cur_key == norm_root_key:
                        break
                    up_raw = os.path.dirname(cur_display)
                    if not up_raw:
                        break
                    norm_up = _norm_fs_path(up_raw)
                    up_key = os.path.normcase(norm_up)
                    if up_key == cur_key:
                        break
                    if norm_root_key and not _dir_matches_prefix_key(up_key, norm_root_key):
                        break
                    cur_display = norm_up
                    cur_key = up_key

                # chain[-1] is the top-most ancestor (depth 0), chain[0] is the direct parent dir
                top_idx = len(chain) - 1
                for idx_from_bottom, (c_key, c_display) in enumerate(chain):
                    c_slot = (vid, c_key)
                    depth = top_idx - idx_from_bottom
                    parent_dir = chain[idx_from_bottom + 1][1] if idx_from_bottom < top_idx else ""
                    entry = agg.get(c_slot)
                    if entry is None:
                        entry = {
                            "volume_id": vid,
                            "dir_path": c_display,
                            "parent_dir": parent_dir,
                            "depth": depth,
                            "file_count": 0,
                            "direct_file_count": 0,
                            "total_bytes": 0,
                            "direct_bytes": 0,
                            "max_file_bytes": 0,
                        }
                        agg[c_slot] = entry
                    entry["file_count"] += d_count
                    entry["total_bytes"] += d_bytes
                    if d_max > entry["max_file_bytes"]:
                        entry["max_file_bytes"] = d_max
                    if idx_from_bottom == 0:
                        entry["direct_file_count"] += d_count
                        entry["direct_bytes"] += d_bytes

            # Delete stale rows in scope
            if not volume_id and not norm_root_key:
                conn.execute("DELETE FROM volume_dir_stats")
            elif volume_id and not norm_root_key:
                conn.execute("DELETE FROM volume_dir_stats WHERE volume_id = ?", (volume_id,))
            else:
                if volume_id:
                    old_rows = conn.execute(
                        "SELECT volume_id, dir_path FROM volume_dir_stats WHERE volume_id = ?",
                        (volume_id,),
                    ).fetchall()
                else:
                    old_rows = conn.execute(
                        "SELECT volume_id, dir_path FROM volume_dir_stats"
                    ).fetchall()
                to_delete = [
                    (str(r["volume_id"]), str(r["dir_path"]))
                    for r in old_rows
                    if _dir_matches_prefix_key(_norm_fs_key(str(r["dir_path"])), norm_root_key)
                ]
                if to_delete:
                    conn.executemany(
                        "DELETE FROM volume_dir_stats WHERE volume_id = ? AND dir_path = ?",
                        to_delete,
                    )

            insert_rows = [
                (
                    e["volume_id"],
                    e["dir_path"],
                    e["parent_dir"],
                    e["depth"],
                    e["file_count"],
                    e["direct_file_count"],
                    e["total_bytes"],
                    e["direct_bytes"],
                    e["max_file_bytes"],
                    now,
                )
                for e in agg.values()
            ]
            if insert_rows:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO volume_dir_stats (
                        volume_id, dir_path, parent_dir, depth,
                        file_count, direct_file_count, total_bytes, direct_bytes,
                        max_file_bytes, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    insert_rows,
                )

        return {
            "dirs_indexed": len(insert_rows),
            "total_files": total_files,
            "total_bytes": total_bytes,
        }

    def query_dir_space_tree(
        self,
        *,
        parent_dir: str = "",
        root_path: str = "",
        volume_id: str = "",
        limit: int = 50,
    ) -> dict[str, Any]:
        """Return directory space breakdown children and top direct files for a folder."""
        norm_root = _norm_fs_path(root_path) if root_path else ""
        norm_parent = _norm_fs_path(parent_dir) if parent_dir else norm_root
        norm_parent_key = os.path.normcase(norm_parent) if norm_parent else ""
        norm_root_key = os.path.normcase(norm_root) if norm_root else ""

        with self.session() as conn:
            if volume_id:
                stat_rows = conn.execute(
                    "SELECT * FROM volume_dir_stats WHERE volume_id = ? ORDER BY total_bytes DESC",
                    (volume_id,),
                ).fetchall()
            else:
                stat_rows = conn.execute(
                    "SELECT * FROM volume_dir_stats ORDER BY total_bytes DESC"
                ).fetchall()

            if not norm_parent_key:
                if not stat_rows:
                    return {
                        "parent_dir": "",
                        "root_total_bytes": 0,
                        "children": [],
                        "direct_top_files": [],
                    }
                shallowest = min(
                    stat_rows,
                    key=lambda r: (int(r["depth"]), -int(r["total_bytes"])),
                )
                norm_parent = _norm_fs_path(str(shallowest["dir_path"]))
                norm_parent_key = os.path.normcase(norm_parent)

            # Aggregate matching rows cleanly in case volume_id is empty across multiple entries
            parent_total_bytes = 0
            root_row_bytes = 0
            children_agg: dict[str, dict[str, Any]] = {}
            for r in stat_rows:
                d_norm = _norm_fs_path(str(r["dir_path"]))
                d_key = os.path.normcase(d_norm)
                p_norm = _norm_fs_path(str(r["parent_dir"])) if r["parent_dir"] else ""
                p_key = os.path.normcase(p_norm) if p_norm else ""
                if d_key == norm_parent_key:
                    parent_total_bytes += int(r["total_bytes"] or 0)
                    norm_parent = d_norm
                if norm_root_key and d_key == norm_root_key:
                    root_row_bytes += int(r["total_bytes"] or 0)
                if p_key == norm_parent_key:
                    entry = children_agg.get(d_key)
                    if entry is None:
                        children_agg[d_key] = {
                            "dir_path": d_norm,
                            "name": os.path.basename(d_norm.rstrip("\\/")) or d_norm,
                            "parent_dir": norm_parent,
                            "depth": int(r["depth"] or 0),
                            "file_count": int(r["file_count"] or 0),
                            "direct_file_count": int(r["direct_file_count"] or 0),
                            "total_bytes": int(r["total_bytes"] or 0),
                            "direct_bytes": int(r["direct_bytes"] or 0),
                            "max_file_bytes": int(r["max_file_bytes"] or 0),
                        }
                    else:
                        entry["file_count"] += int(r["file_count"] or 0)
                        entry["direct_file_count"] += int(r["direct_file_count"] or 0)
                        entry["total_bytes"] += int(r["total_bytes"] or 0)
                        entry["direct_bytes"] += int(r["direct_bytes"] or 0)
                        entry["max_file_bytes"] = max(
                            entry["max_file_bytes"], int(r["max_file_bytes"] or 0)
                        )

            children_sorted = sorted(
                children_agg.values(),
                key=lambda c: (-c["total_bytes"], c["name"].lower()),
            )[: max(1, int(limit))]

            denom = parent_total_bytes or root_row_bytes or sum(c["total_bytes"] for c in children_sorted)
            for c in children_sorted:
                c["percent"] = round((c["total_bytes"] * 100.0) / denom, 2) if denom > 0 else 0.0

            root_total_bytes = parent_total_bytes or root_row_bytes or denom

            # Direct top files inside norm_parent
            f_where = ["status NOT IN ('trashed', 'quarantined')"]
            f_params: list[Any] = []
            if volume_id:
                f_where.append("volume_id = ?")
                f_params.append(volume_id)
            f_rows = conn.execute(
                f"SELECT * FROM file_items WHERE {' AND '.join(f_where)} ORDER BY size_bytes DESC",
                f_params,
            ).fetchall()

            dir_cache: dict[str, str] = {}
            direct_top_files: list[dict[str, Any]] = []
            top_cap = max(1, int(limit))
            for r in f_rows:
                raw_p = str(r["current_path"] or "")
                p_raw = os.path.dirname(raw_p)
                p_key = dir_cache.get(p_raw)
                if p_key is None:
                    p_key = _norm_fs_key(p_raw) if p_raw else ""
                    dir_cache[p_raw] = p_key
                if p_key == norm_parent_key:
                    direct_top_files.append(row_to_file_item(r))
                    if len(direct_top_files) >= top_cap:
                        break

        return {
            "parent_dir": norm_parent,
            "root_total_bytes": int(root_total_bytes),
            "children": children_sorted,
            "direct_top_files": direct_top_files,
        }

    def query_large_and_cold_files(
        self,
        *,
        volume_id: str = "",
        job_id: str = "",
        path_prefix: str = "",
        min_size_mb: float = 0.0,
        cold_days: int = 0,
        media_kind: str = "",
        ext: str = "",
        installers_only: bool = False,
        large_category: str = "",
        risk_level: str = "",
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        """SQL-pushed query for large, cold, or installer/archive files sorted by size DESC."""
        where = ["status NOT IN ('trashed', 'quarantined')"]
        params: list[Any] = []

        if volume_id:
            where.append("volume_id = ?")
            params.append(volume_id)
        if job_id:
            where.append("job_id = ?")
            params.append(job_id)
        if min_size_mb > 0:
            where.append("size_bytes >= ?")
            params.append(int(min_size_mb * 1024 * 1024))
        if cold_days > 0:
            cutoff_ns = int((time.time() - cold_days * 86400) * 1_000_000_000)
            where.append("mtime_ns > 0 AND mtime_ns <= ?")
            params.append(cutoff_ns)
        if media_kind:
            where.append("media_kind = ?")
            params.append(media_kind)
        if ext:
            norm_ext = ext.strip().lower()
            if not norm_ext.startswith("."):
                norm_ext = "." + norm_ext
            where.append("LOWER(ext) = ?")
            params.append(norm_ext)
        if installers_only:
            placeholders = ",".join("?" for _ in INSTALLER_EXTS)
            where.append(f"LOWER(ext) IN ({placeholders})")
            params.extend(sorted(INSTALLER_EXTS))

        where_sql = " AND ".join(where)
        norm_prefix_key = _norm_fs_key(path_prefix) if path_prefix else ""
        cat_filter = (large_category or "").strip().lower()
        risk_filter = (risk_level or "").strip().lower()
        lim = max(1, int(limit))
        off = max(0, int(offset))

        with self.session() as conn:
            if not norm_prefix_key and not cat_filter and not risk_filter:
                agg_row = conn.execute(
                    f"SELECT COUNT(*) AS cnt, COALESCE(SUM(size_bytes), 0) AS bytes FROM file_items WHERE {where_sql}",
                    params,
                ).fetchone()
                rows = conn.execute(
                    f"SELECT * FROM file_items WHERE {where_sql} ORDER BY size_bytes DESC, created_at ASC LIMIT ? OFFSET ?",
                    [*params, lim, off],
                ).fetchall()
                return {
                    "total": int(agg_row["cnt"] or 0),
                    "total_bytes": int(agg_row["bytes"] or 0),
                    "items": [row_to_file_item(r) for r in rows],
                }

            rows = conn.execute(
                f"SELECT * FROM file_items WHERE {where_sql} ORDER BY size_bytes DESC, created_at ASC",
                params,
            ).fetchall()

        dir_cache: dict[str, str] = {}
        matched_items: list[dict[str, Any]] = []
        now_ts = time.time()
        for r in rows:
            if norm_prefix_key and not _file_matches_prefix_cached(
                str(r["current_path"] or ""), norm_prefix_key, dir_cache
            ):
                continue
            item = row_to_file_item(r)
            if cat_filter or risk_filter:
                assessed = assess_large_file(item, now_ts=now_ts, probe_stat=False)
                if cat_filter and assessed["large_category"] != cat_filter:
                    continue
                if risk_filter and assessed["delete_risk"] != risk_filter:
                    continue
            matched_items.append(item)

        total_bytes = sum(int(it.get("size_bytes") or 0) for it in matched_items)
        return {
            "total": len(matched_items),
            "total_bytes": int(total_bytes),
            "items": matched_items[off : off + lim],
        }

    def query_size_collision_candidates(
        self,
        *,
        volume_id: str = "",
        job_id: str = "",
        path_prefix: str = "",
        min_size_bytes: int = 1,
    ) -> list[dict[str, Any]]:
        """Return active non-project items that share an exact byte size with at least one other item."""
        inner_where = ["status NOT IN ('trashed', 'quarantined')", "is_project_dir = 0", "size_bytes >= ?"]
        outer_where = ["f.status NOT IN ('trashed', 'quarantined')", "f.is_project_dir = 0", "f.size_bytes >= ?"]
        params: list[Any] = [int(min_size_bytes)]

        if volume_id:
            inner_where.append("volume_id = ?")
            outer_where.append("f.volume_id = ?")
            params.append(volume_id)
        if job_id:
            inner_where.append("job_id = ?")
            outer_where.append("f.job_id = ?")
            params.append(job_id)

        inner_sql = " AND ".join(inner_where)
        outer_sql = " AND ".join(outer_where)
        norm_prefix_key = _norm_fs_key(path_prefix) if path_prefix else ""

        with self.session() as conn:
            rows = conn.execute(
                f"""
                SELECT f.*
                FROM file_items f
                INNER JOIN (
                    SELECT size_bytes
                    FROM file_items
                    WHERE {inner_sql}
                    GROUP BY size_bytes
                    HAVING COUNT(*) > 1
                ) c ON c.size_bytes = f.size_bytes
                WHERE {outer_sql}
                ORDER BY f.size_bytes DESC, f.current_path ASC
                """,
                [*params, *params],
            ).fetchall()

        if not norm_prefix_key:
            return [row_to_file_item(r) for r in rows]

        dir_cache: dict[str, str] = {}
        filtered = [
            r for r in rows if _file_matches_prefix_cached(str(r["current_path"] or ""), norm_prefix_key, dir_cache)
        ]
        counts: dict[int, int] = {}
        for r in filtered:
            sz = int(r["size_bytes"] or 0)
            counts[sz] = counts.get(sz, 0) + 1
        return [row_to_file_item(r) for r in filtered if counts[int(r["size_bytes"] or 0)] > 1]

    def query_quarantined_batches(self, limit: int = 50) -> list[dict[str, Any]]:
        """List quarantine and quarantine_dir batches with active counts, bytes, roots, and undo flag."""
        with self.session() as conn:
            batch_rows = conn.execute(
                """
                SELECT * FROM execution_batches
                WHERE mode IN ('quarantine', 'quarantine_dir')
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()

            results: list[dict[str, Any]] = []
            for br in batch_rows:
                batch_id = str(br["id"])
                mode = str(br["mode"] or "quarantine")
                status = str(br["status"] or ("rolled_back" if br["rolled_back"] else "applied"))
                tx_rows = conn.execute(
                    "SELECT * FROM transactions WHERE batch_id = ? ORDER BY created_at DESC",
                    (batch_id,),
                ).fetchall()
                txs = [row_to_tx(t) for t in tx_rows]

                active_count = 0
                total_bytes = 0
                q_roots: list[str] = []
                q_roots_seen: set[str] = set()
                has_applied_tx = False

                for tx in txs:
                    if tx["status"] == "applied":
                        has_applied_tx = True
                    dst_path = str(tx.get("dst_path") or "").strip()
                    if dst_path:
                        parent = _norm_fs_path(os.path.dirname(dst_path))
                        parent_key = os.path.normcase(parent) if parent else ""
                        if parent and parent_key not in q_roots_seen:
                            q_roots_seen.add(parent_key)
                            q_roots.append(parent)
                    meta = tx.get("meta") if isinstance(tx.get("meta"), dict) else {}
                    if tx["status"] != "applied":
                        continue
                    if tx["action"] == "quarantine_dir":
                        item_ids = list(meta.get("item_ids") or [])
                        if item_ids:
                            placeholders = ",".join("?" for _ in item_ids)
                            q_row = conn.execute(
                                f"""
                                SELECT COUNT(*) AS cnt, COALESCE(SUM(size_bytes), 0) AS bytes
                                FROM file_items
                                WHERE id IN ({placeholders}) AND status = 'quarantined'
                                """,
                                item_ids,
                            ).fetchone()
                            cnt_i = int(q_row["cnt"] or 0)
                            bytes_i = int(q_row["bytes"] or 0)
                            active_count += cnt_i if cnt_i > 0 else int(meta.get("file_count") or 0)
                            total_bytes += bytes_i if cnt_i > 0 else int(meta.get("total_bytes") or 0)
                        else:
                            active_count += int(meta.get("file_count") or 1)
                            total_bytes += int(meta.get("total_bytes") or 0)
                    elif tx["action"] == "quarantine":
                        fi_id = str(tx.get("file_item_id") or "")
                        if fi_id:
                            fi_row = conn.execute(
                                "SELECT status, size_bytes FROM file_items WHERE id = ?",
                                (fi_id,),
                            ).fetchone()
                            if fi_row is not None and fi_row["status"] == "quarantined":
                                active_count += 1
                                total_bytes += int(fi_row["size_bytes"] or 0)
                            elif fi_row is None:
                                active_count += 1
                                total_bytes += int(meta.get("size_bytes") or 0)
                        else:
                            active_count += 1
                            total_bytes += int(meta.get("size_bytes") or 0)

                rolled_back = bool(br["rolled_back"])
                can_undo = (
                    (not rolled_back)
                    and status not in ("rolled_back", "trashed")
                    and has_applied_tx
                )
                results.append(
                    {
                        "id": batch_id,
                        "batch_id": batch_id,
                        "job_id": br["job_id"],
                        "source": br["source"],
                        "mode": mode,
                        "status": status,
                        "total_items": int(br["total_items"] or 0),
                        "succeeded_items": int(br["succeeded_items"] or 0),
                        "failed_items": int(br["failed_items"] or 0),
                        "rolled_back": rolled_back,
                        "created_at": br["created_at"],
                        "rolled_back_at": br["rolled_back_at"],
                        "active_quarantined_count": active_count,
                        "total_bytes": total_bytes,
                        "quarantine_roots": q_roots,
                        "can_undo": can_undo,
                    }
                )
        return results

    def get_disk_overview(
        self,
        *,
        volume_id: str = "",
        job_id: str = "",
        path_prefix: str = "",
    ) -> dict[str, Any]:
        """Return summary counts and bytes for the 4 disk governance branches."""
        large_threshold = 100 * 1024 * 1024
        cold_cutoff_ns = int((time.time() - 180 * 86400) * 1_000_000_000)

        scope_where: list[str] = []
        scope_params: list[Any] = []
        if volume_id:
            scope_where.append("volume_id = ?")
            scope_params.append(volume_id)
        if job_id:
            scope_where.append("job_id = ?")
            scope_params.append(job_id)

        norm_prefix_key = _norm_fs_key(path_prefix) if path_prefix else ""

        with self.session() as conn:
            if not norm_prefix_key:
                base_active = ["status NOT IN ('trashed', 'quarantined')", *scope_where]
                active_sql = " AND ".join(base_active)
                inst_ph = ",".join("?" for _ in INSTALLER_EXTS)
                fast_ph = ",".join("?" for _ in _FAST_TAG_SOURCES)
                ai_ph = ",".join("?" for _ in _AI_TAG_SOURCES)

                summary = conn.execute(
                    f"""
                    SELECT
                        COUNT(*) AS total_files,
                        COALESCE(SUM(size_bytes), 0) AS total_bytes,
                        SUM(CASE WHEN size_bytes >= ? THEN 1 ELSE 0 END) AS large_files_count,
                        COALESCE(SUM(CASE WHEN size_bytes >= ? THEN size_bytes ELSE 0 END), 0) AS large_files_bytes,
                        SUM(CASE WHEN size_bytes >= ? AND mtime_ns > 0 AND mtime_ns <= ? THEN 1 ELSE 0 END) AS cold_files_count,
                        COALESCE(SUM(CASE WHEN size_bytes >= ? AND mtime_ns > 0 AND mtime_ns <= ? THEN size_bytes ELSE 0 END), 0) AS cold_files_bytes,
                        SUM(CASE WHEN LOWER(ext) IN ({inst_ph}) THEN 1 ELSE 0 END) AS installer_count,
                        COALESCE(SUM(CASE WHEN LOWER(ext) IN ({inst_ph}) THEN size_bytes ELSE 0 END), 0) AS installer_bytes,
                        SUM(CASE WHEN classified_by IN ('', 'pending', 'fallback') AND status NOT IN ('executed', 'skipped') THEN 1 ELSE 0 END) AS unorganized_count,
                        SUM(CASE WHEN classified_by IN ({fast_ph}) THEN 1 ELSE 0 END) AS tagged_fast_count,
                        SUM(CASE WHEN classified_by IN ({ai_ph}) THEN 1 ELSE 0 END) AS tagged_ai_count,
                        SUM(CASE WHEN sensitive = 1 THEN 1 ELSE 0 END) AS sensitive_count
                    FROM file_items
                    WHERE {active_sql}
                    """,
                    [
                        large_threshold,
                        large_threshold,
                        large_threshold,
                        cold_cutoff_ns,
                        large_threshold,
                        cold_cutoff_ns,
                        *sorted(INSTALLER_EXTS),
                        *sorted(INSTALLER_EXTS),
                        *_FAST_TAG_SOURCES,
                        *_AI_TAG_SOURCES,
                        *scope_params,
                    ],
                ).fetchone()

                dup_row = conn.execute(
                    f"""
                    SELECT COUNT(*) AS grp_cnt, COALESCE(SUM(reclaim), 0) AS reclaim_bytes
                    FROM (
                        SELECT sha256, SUM(size_bytes) - MAX(size_bytes) AS reclaim
                        FROM file_items
                        WHERE sha256 != '' AND is_project_dir = 0 AND {active_sql}
                        GROUP BY sha256
                        HAVING COUNT(*) > 1
                    )
                    """,
                    scope_params,
                ).fetchone()

                q_where = ["status = 'quarantined'", *scope_where]
                q_row = conn.execute(
                    f"SELECT COUNT(*) AS cnt, COALESCE(SUM(size_bytes), 0) AS bytes FROM file_items WHERE {' AND '.join(q_where)}",
                    scope_params,
                ).fetchone()

                return {
                    "total_files": int(summary["total_files"] or 0),
                    "total_bytes": int(summary["total_bytes"] or 0),
                    "large_files_count": int(summary["large_files_count"] or 0),
                    "large_files_bytes": int(summary["large_files_bytes"] or 0),
                    "cold_files_count": int(summary["cold_files_count"] or 0),
                    "cold_files_bytes": int(summary["cold_files_bytes"] or 0),
                    "installer_count": int(summary["installer_count"] or 0),
                    "installer_bytes": int(summary["installer_bytes"] or 0),
                    "exact_dup_groups": int(dup_row["grp_cnt"] or 0),
                    "exact_dup_reclaimable_bytes": int(dup_row["reclaim_bytes"] or 0),
                    "unorganized_count": int(summary["unorganized_count"] or 0),
                    "tagged_fast_count": int(summary["tagged_fast_count"] or 0),
                    "tagged_ai_count": int(summary["tagged_ai_count"] or 0),
                    "sensitive_count": int(summary["sensitive_count"] or 0),
                    "quarantined_count": int(q_row["cnt"] or 0),
                    "quarantined_bytes": int(q_row["bytes"] or 0),
                }

            where_clause = f"WHERE {' AND '.join(scope_where)}" if scope_where else ""
            all_rows = conn.execute(
                f"""
                SELECT current_path, size_bytes, mtime_ns, ext, sha256,
                       is_project_dir, status, classified_by, sensitive
                FROM file_items
                {where_clause}
                """,
                scope_params,
            ).fetchall()

        dir_cache: dict[str, str] = {}
        total_files = 0
        total_bytes = 0
        large_files_count = 0
        large_files_bytes = 0
        cold_files_count = 0
        cold_files_bytes = 0
        installer_count = 0
        installer_bytes = 0
        unorganized_count = 0
        tagged_fast_count = 0
        tagged_ai_count = 0
        sensitive_count = 0
        quarantined_count = 0
        quarantined_bytes = 0
        sha_groups: dict[str, list[int]] = {}

        for r in all_rows:
            if not _file_matches_prefix_cached(str(r["current_path"] or ""), norm_prefix_key, dir_cache):
                continue
            status = str(r["status"] or "")
            sz = int(r["size_bytes"] or 0)
            if status == "trashed":
                continue
            if status == "quarantined":
                quarantined_count += 1
                quarantined_bytes += sz
                continue
            total_files += 1
            total_bytes += sz
            mtime_ns = int(r["mtime_ns"] or 0)
            if sz >= large_threshold:
                large_files_count += 1
                large_files_bytes += sz
                if 0 < mtime_ns <= cold_cutoff_ns:
                    cold_files_count += 1
                    cold_files_bytes += sz
            ext_low = str(r["ext"] or "").strip().lower()
            if ext_low in INSTALLER_EXTS:
                installer_count += 1
                installer_bytes += sz
            c_by = str(r["classified_by"] or "")
            if c_by in ("", "pending", "fallback") and status not in ("executed", "skipped"):
                unorganized_count += 1
            if c_by in _FAST_TAG_SOURCES:
                tagged_fast_count += 1
            if c_by in _AI_TAG_SOURCES:
                tagged_ai_count += 1
            if r["sensitive"]:
                sensitive_count += 1
            sha = str(r["sha256"] or "").strip()
            if sha and not r["is_project_dir"]:
                sha_groups.setdefault(sha, []).append(sz)

        exact_dup_groups = 0
        exact_dup_reclaimable_bytes = 0
        for sizes in sha_groups.values():
            if len(sizes) > 1:
                exact_dup_groups += 1
                exact_dup_reclaimable_bytes += sum(sizes) - max(sizes)

        return {
            "total_files": total_files,
            "total_bytes": total_bytes,
            "large_files_count": large_files_count,
            "large_files_bytes": large_files_bytes,
            "cold_files_count": cold_files_count,
            "cold_files_bytes": cold_files_bytes,
            "installer_count": installer_count,
            "installer_bytes": installer_bytes,
            "exact_dup_groups": exact_dup_groups,
            "exact_dup_reclaimable_bytes": exact_dup_reclaimable_bytes,
            "unorganized_count": unorganized_count,
            "tagged_fast_count": tagged_fast_count,
            "tagged_ai_count": tagged_ai_count,
            "sensitive_count": sensitive_count,
            "quarantined_count": quarantined_count,
            "quarantined_bytes": quarantined_bytes,
        }

    def batch_upsert_pass1_items(
        self,
        items: list[dict[str, Any]],
        chunk_size: int = 1000,
    ) -> int:
        """Fast chunked single-transaction upsert for Pass 1 metadata indexing.

        Preserves existing tags/hashes/classification when size_bytes and mtime_ns are unchanged.
        """
        if not items:
            return 0
        now = utc_now_iso()
        step = max(1, int(chunk_size))
        sql = """
            INSERT INTO file_items (
                id, source_path, current_path, original_name, ext, media_kind,
                is_project_dir, size_bytes, mtime_ns, atime_ns, partial_hash, sha256,
                category_id, subcategory_id, classified_by, status,
                job_id, volume_id, rel_path, created_at, updated_at
            ) VALUES (
                ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?, ?
            )
            ON CONFLICT(source_path) DO UPDATE SET
                current_path = excluded.current_path,
                original_name = excluded.original_name,
                ext = excluded.ext,
                media_kind = excluded.media_kind,
                is_project_dir = excluded.is_project_dir,
                size_bytes = excluded.size_bytes,
                mtime_ns = excluded.mtime_ns,
                atime_ns = CASE
                    WHEN excluded.atime_ns > 0 THEN excluded.atime_ns
                    ELSE file_items.atime_ns
                END,
                partial_hash = CASE
                    WHEN file_items.size_bytes != excluded.size_bytes OR file_items.mtime_ns != excluded.mtime_ns
                    THEN excluded.partial_hash
                    ELSE file_items.partial_hash
                END,
                sha256 = CASE
                    WHEN file_items.size_bytes != excluded.size_bytes OR file_items.mtime_ns != excluded.mtime_ns
                    THEN excluded.sha256
                    ELSE file_items.sha256
                END,
                job_id = COALESCE(excluded.job_id, file_items.job_id),
                volume_id = CASE WHEN excluded.volume_id != '' THEN excluded.volume_id ELSE file_items.volume_id END,
                rel_path = CASE WHEN excluded.rel_path != '' THEN excluded.rel_path ELSE file_items.rel_path END,
                updated_at = excluded.updated_at
        """
        total_processed = 0
        for start in range(0, len(items), step):
            chunk = items[start : start + step]
            rows = []
            for data in chunk:
                src_path = str(data["source_path"])
                ts_upd = str(data["updated_at"]) if data.get("updated_at") else now
                ts_cre = str(data["created_at"]) if data.get("created_at") else ts_upd
                rows.append(
                    (
                        data.get("id") or f"fi_{uuid.uuid4().hex[:14]}",
                        src_path,
                        str(data.get("current_path") or src_path),
                        str(data.get("original_name") or Path(src_path).name),
                        str(data.get("ext") or ""),
                        str(data.get("media_kind") or "other"),
                        int(bool(data.get("is_project_dir", False))),
                        int(data.get("size_bytes") or 0),
                        int(data.get("mtime_ns") or 0),
                        int(data.get("atime_ns") or 0),
                        str(data.get("partial_hash") or ""),
                        str(data.get("sha256") or ""),
                        str(data.get("category_id") or "other"),
                        str(data.get("subcategory_id") or "misc"),
                        str(data.get("classified_by") or "pending"),
                        str(data.get("status") or "pending"),
                        data.get("job_id"),
                        str(data.get("volume_id") or ""),
                        str(data.get("rel_path") or ""),
                        ts_cre,
                        ts_upd,
                    )
                )
            with self.session() as conn:
                conn.executemany(sql, rows)
            total_processed += len(rows)
        return total_processed

    def batch_update_hashes(self, updates: list[tuple[str, str, str]]) -> int:
        """Update (item_id, partial_hash, sha256) rows in a single transaction without clobbering."""
        if not updates:
            return 0
        now = utc_now_iso()
        sql = """
            UPDATE file_items
            SET partial_hash = CASE WHEN ? != '' THEN ? ELSE partial_hash END,
                sha256 = CASE WHEN ? != '' THEN ? ELSE sha256 END,
                updated_at = ?
            WHERE id = ?
        """
        params = [
            (str(ph or ""), str(ph or ""), str(sha or ""), str(sha or ""), now, str(iid))
            for iid, ph, sha in updates
        ]
        with self.session() as conn:
            cur = conn.executemany(sql, params)
            return int(cur.rowcount or 0)

    def batch_update_fast_tags(self, updates: list[dict[str, Any]]) -> int:
        """Update Pass 3A fast tagging fields for many items in a single SQLite transaction."""
        if not updates:
            return 0
        now = utc_now_iso()
        updated = 0
        with self.session() as conn:
            for raw in updates:
                item_id = str(raw.get("id") or raw.get("item_id") or "").strip()
                if not item_id:
                    continue
                patch: dict[str, Any] = {}
                if "tags" in raw:
                    tags_list = list(raw.get("tags") or [])
                    patch["tags_json"] = json.dumps(tags_list, ensure_ascii=False)
                    patch["tags_text"] = " ".join(str(t) for t in tags_list)
                elif "tags_json" in raw:
                    raw_tj = raw["tags_json"]
                    if isinstance(raw_tj, str):
                        patch["tags_json"] = raw_tj
                        decoded = _decode_json(raw_tj, [])
                        patch["tags_text"] = " ".join(str(t) for t in decoded) if isinstance(decoded, list) else ""
                    elif isinstance(raw_tj, list):
                        patch["tags_json"] = json.dumps(raw_tj, ensure_ascii=False)
                        patch["tags_text"] = " ".join(str(t) for t in raw_tj)
                for col in (
                    "category_id",
                    "subcategory_id",
                    "reasoning",
                    "sensitive_reason",
                    "classified_by",
                    "model_used",
                    "status",
                    "proposed_subcategory",
                    "caption",
                    "suggested_filename",
                    "destination_path",
                    "planned_action",
                ):
                    if col in raw:
                        patch[col] = str(raw[col] if raw[col] is not None else "")
                if "confidence" in raw:
                    patch["confidence"] = float(raw["confidence"] or 0.0)
                if "sensitive" in raw:
                    patch["sensitive"] = int(bool(raw["sensitive"]))
                if "rename_enabled" in raw:
                    patch["rename_enabled"] = (
                        None if raw["rename_enabled"] is None else int(bool(raw["rename_enabled"]))
                    )
                for opt_str_col in ("thumb_relpath", "captured_at"):
                    val_s = raw.get(opt_str_col)
                    if isinstance(val_s, str) and val_s.strip():
                        patch[opt_str_col] = val_s.strip()
                for opt_int_col in ("width", "height"):
                    if raw.get(opt_int_col) is not None:
                        try:
                            patch[opt_int_col] = int(raw[opt_int_col])
                        except (TypeError, ValueError):
                            pass
                if raw.get("duration_sec") is not None:
                    try:
                        patch["duration_sec"] = float(raw["duration_sec"])
                    except (TypeError, ValueError):
                        pass
                meta_patch = raw.get("metadata_patch")
                if isinstance(meta_patch, dict) and meta_patch:
                    row_meta = conn.execute(
                        "SELECT metadata_json FROM file_items WHERE id = ?",
                        (item_id,),
                    ).fetchone()
                    existing_meta = (
                        _decode_json(row_meta["metadata_json"], {})
                        if row_meta is not None
                        else {}
                    )
                    if not isinstance(existing_meta, dict):
                        existing_meta = {}
                    for mk, mv in meta_patch.items():
                        if mv is not None:
                            existing_meta[str(mk)] = mv
                    patch["metadata_json"] = json.dumps(existing_meta, ensure_ascii=False)
                if not patch:
                    continue
                patch["updated_at"] = now
                set_clause = ", ".join(f"{k} = ?" for k in patch)
                cur = conn.execute(
                    f"UPDATE file_items SET {set_clause} WHERE id = ?",
                    [*patch.values(), item_id],
                )
                updated += int(cur.rowcount or 0)
        return updated

    # ---- Stats ----

    def get_stats(self) -> dict[str, Any]:
        with self.session() as conn:
            total = conn.execute("SELECT COUNT(*) FROM file_items").fetchone()[0]
            total_bytes = conn.execute(
                "SELECT COALESCE(SUM(size_bytes), 0) FROM file_items WHERE status NOT IN ('trashed')"
            ).fetchone()[0]
            by_status = {
                r["status"]: r["cnt"]
                for r in conn.execute(
                    "SELECT status, COUNT(*) AS cnt FROM file_items GROUP BY status"
                ).fetchall()
            }
            by_category = {
                r["category_id"]: r["cnt"]
                for r in conn.execute(
                    "SELECT category_id, COUNT(*) AS cnt FROM file_items GROUP BY category_id ORDER BY cnt DESC"
                ).fetchall()
            }
            by_kind = {
                r["media_kind"]: r["cnt"]
                for r in conn.execute(
                    "SELECT media_kind, COUNT(*) AS cnt FROM file_items GROUP BY media_kind ORDER BY cnt DESC"
                ).fetchall()
            }
            sensitive_count = conn.execute(
                "SELECT COUNT(*) FROM file_items WHERE sensitive = 1 AND status != 'trashed'"
            ).fetchone()[0]
            pending_proposals = conn.execute(
                "SELECT COUNT(*) FROM proposed_subcategories WHERE status = 'pending'"
            ).fetchone()[0]
            active_watches = conn.execute(
                "SELECT COUNT(*) FROM watched_folders WHERE enabled = 1"
            ).fetchone()[0]
            exact_dup_files = conn.execute(
                """
                SELECT COALESCE(SUM(cnt - 1), 0) FROM (
                    SELECT sha256, COUNT(*) AS cnt FROM file_items
                    WHERE sha256 != '' AND status NOT IN ('trashed', 'quarantined', 'skipped')
                    GROUP BY sha256 HAVING cnt > 1
                )
                """
            ).fetchone()[0]
        return {
            "total_files": int(total),
            "total_bytes": int(total_bytes),
            "by_status": by_status,
            "by_category": by_category,
            "by_kind": by_kind,
            "needs_review": int(by_status.get("needs_review", 0)),
            "approved": int(by_status.get("approved", 0)),
            "executed": int(by_status.get("executed", 0)),
            "sensitive_count": int(sensitive_count),
            "pending_proposals": int(pending_proposals),
            "active_watches": int(active_watches),
            "exact_duplicate_extras": int(exact_dup_files),
            "fts_tokenizer": self._fts_tokenizer,
        }

    # ---- Agent Workspace Sessions, Messages & Proposals ----

    def create_agent_session(
        self,
        *,
        title: str = "",
        mode: str = "fast",
        scope: dict[str, Any] | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        sid = (session_id or "").strip() or f"ags_{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        clean_mode = "deep" if mode == "deep" else "fast"
        scope_obj = scope if isinstance(scope, dict) else {}
        with self.session() as conn:
            conn.execute(
                """
                INSERT INTO agent_sessions (
                    id, title, mode, scope_json, unlocked_sensitive_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, '[]', ?, ?)
                """,
                (
                    sid,
                    title.strip(),
                    clean_mode,
                    json.dumps(scope_obj, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM agent_sessions WHERE id = ?", (sid,)
            ).fetchone()
        return row_to_agent_session(row)

    def list_agent_sessions(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.session() as conn:
            rows = conn.execute(
                "SELECT * FROM agent_sessions ORDER BY updated_at DESC, created_at DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [row_to_agent_session(r) for r in rows]

    def get_agent_session(self, session_id: str) -> dict[str, Any] | None:
        if not session_id:
            return None
        with self.session() as conn:
            row = conn.execute(
                "SELECT * FROM agent_sessions WHERE id = ?", (session_id,)
            ).fetchone()
        return row_to_agent_session(row) if row else None

    def update_agent_session(
        self,
        session_id: str,
        *,
        title: str | None = None,
        mode: str | None = None,
        scope: dict[str, Any] | None = None,
        unlocked_sensitive: list[dict[str, Any]] | None = None,
        summary_text: str | None = None,
        compacted_before_msg_id: str | None = None,
    ) -> dict[str, Any] | None:
        sets: list[str] = ["updated_at = ?"]
        params: list[Any] = [utc_now_iso()]
        if title is not None:
            sets.append("title = ?")
            params.append(title.strip())
        if mode is not None:
            sets.append("mode = ?")
            params.append("deep" if mode == "deep" else "fast")
        if scope is not None:
            sets.append("scope_json = ?")
            params.append(json.dumps(scope, ensure_ascii=False))
        if unlocked_sensitive is not None:
            sets.append("unlocked_sensitive_json = ?")
            params.append(json.dumps(unlocked_sensitive, ensure_ascii=False))
        if summary_text is not None:
            sets.append("summary_text = ?")
            params.append(summary_text)
        if compacted_before_msg_id is not None:
            sets.append("compacted_before_msg_id = ?")
            params.append(compacted_before_msg_id)
        params.append(session_id)
        with self.session() as conn:
            conn.execute(
                f"UPDATE agent_sessions SET {', '.join(sets)} WHERE id = ?",
                params,
            )
            row = conn.execute(
                "SELECT * FROM agent_sessions WHERE id = ?", (session_id,)
            ).fetchone()
        return row_to_agent_session(row) if row else None

    def delete_agent_session(self, session_id: str) -> bool:
        with self.session() as conn:
            cur = conn.execute("DELETE FROM agent_sessions WHERE id = ?", (session_id,))
        return cur.rowcount > 0

    def add_agent_message(
        self,
        session_id: str,
        role: str,
        content: str,
        *,
        reasoning_content: str = "",
        trace: list[dict[str, Any]] | None = None,
        citations: list[dict[str, Any]] | None = None,
        usage: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        msg_id = f"agm_{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        with self.session() as conn:
            conn.execute(
                """
                INSERT INTO agent_messages (
                    id, session_id, role, content, reasoning_content,
                    trace_json, citations_json, usage_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    msg_id,
                    session_id,
                    role,
                    content,
                    reasoning_content,
                    json.dumps(trace or [], ensure_ascii=False),
                    json.dumps(citations or [], ensure_ascii=False),
                    json.dumps(usage or {}, ensure_ascii=False),
                    now,
                ),
            )
            conn.execute(
                "UPDATE agent_sessions SET updated_at = ? WHERE id = ?",
                (now, session_id),
            )
            row = conn.execute(
                "SELECT * FROM agent_messages WHERE id = ?", (msg_id,)
            ).fetchone()
        return row_to_agent_message(row)

    def list_agent_messages(self, session_id: str, limit: int = 200) -> list[dict[str, Any]]:
        with self.session() as conn:
            rows = conn.execute(
                """
                SELECT * FROM agent_messages
                WHERE session_id = ?
                ORDER BY created_at ASC, rowid ASC
                LIMIT ?
                """,
                (session_id, int(limit)),
            ).fetchall()
        return [row_to_agent_message(r) for r in rows]

    def get_agent_message(self, message_id: str) -> dict[str, Any] | None:
        if not message_id:
            return None
        with self.session() as conn:
            row = conn.execute(
                "SELECT * FROM agent_messages WHERE id = ?", (message_id,)
            ).fetchone()
        return row_to_agent_message(row) if row else None

    def create_agent_proposal(
        self,
        session_id: str,
        kind: str,
        title: str,
        summary: str,
        *,
        message_id: str = "",
        payload: dict[str, Any] | None = None,
        preview: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        prop_id = f"agp_{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        with self.session() as conn:
            conn.execute(
                """
                INSERT INTO agent_proposals (
                    id, session_id, message_id, kind, title, summary,
                    payload_json, preview_json, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (
                    prop_id,
                    session_id,
                    message_id,
                    kind,
                    title,
                    summary,
                    json.dumps(payload or {}, ensure_ascii=False),
                    json.dumps(preview or {}, ensure_ascii=False),
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM agent_proposals WHERE id = ?", (prop_id,)
            ).fetchone()
        return row_to_agent_proposal(row)

    def get_agent_proposal(self, proposal_id: str) -> dict[str, Any] | None:
        if not proposal_id:
            return None
        with self.session() as conn:
            row = conn.execute(
                "SELECT * FROM agent_proposals WHERE id = ?", (proposal_id,)
            ).fetchone()
        return row_to_agent_proposal(row) if row else None

    def list_agent_proposals(self, session_id: str, limit: int = 200) -> list[dict[str, Any]]:
        with self.session() as conn:
            rows = conn.execute(
                """
                SELECT * FROM agent_proposals
                WHERE session_id = ?
                ORDER BY created_at ASC, rowid ASC
                LIMIT ?
                """,
                (session_id, int(limit)),
            ).fetchall()
        return [row_to_agent_proposal(r) for r in rows]

    def update_agent_proposal(
        self,
        proposal_id: str,
        *,
        message_id: str | None = None,
        status: str | None = None,
        batch_id: str | None = None,
        result: dict[str, Any] | None = None,
        resolved_at: str | None = None,
    ) -> dict[str, Any] | None:
        sets: list[str] = []
        params: list[Any] = []
        if message_id is not None:
            sets.append("message_id = ?")
            params.append(message_id)
        if status is not None:
            sets.append("status = ?")
            params.append(status)
        if batch_id is not None:
            sets.append("batch_id = ?")
            params.append(batch_id)
        if result is not None:
            sets.append("result_json = ?")
            params.append(json.dumps(result, ensure_ascii=False))
        if resolved_at is not None:
            sets.append("resolved_at = ?")
            params.append(resolved_at)
        if not sets:
            return self.get_agent_proposal(proposal_id)
        params.append(proposal_id)
        with self.session() as conn:
            conn.execute(
                f"UPDATE agent_proposals SET {', '.join(sets)} WHERE id = ?",
                params,
            )
            row = conn.execute(
                "SELECT * FROM agent_proposals WHERE id = ?", (proposal_id,)
            ).fetchone()
        return row_to_agent_proposal(row) if row else None

    def mark_proposals_reverted_by_batch(self, batch_id: str) -> int:
        if not batch_id:
            return 0
        now = utc_now_iso()
        with self.session() as conn:
            cur = conn.execute(
                """
                UPDATE agent_proposals
                SET status = 'reverted', resolved_at = ?
                WHERE batch_id = ? AND status = 'applied'
                """,
                (now, batch_id),
            )
        return int(cur.rowcount or 0)

    def delete_agent_message(self, message_id: str) -> bool:
        if not message_id:
            return False
        with self.session() as conn:
            cur = conn.execute("DELETE FROM agent_messages WHERE id = ?", (message_id,))
        return cur.rowcount > 0

    def delete_pending_proposals_for_message(self, message_id: str) -> int:
        if not message_id:
            return 0
        with self.session() as conn:
            cur = conn.execute(
                "DELETE FROM agent_proposals WHERE message_id = ? AND status = 'pending'",
                (message_id,),
            )
        return int(cur.rowcount or 0)

    # ---- Agent Dynamic Long-Term Memory ----

    def list_agent_memories(self, limit: int = 30) -> list[dict[str, Any]]:
        with self.session() as conn:
            rows = conn.execute(
                "SELECT * FROM agent_memory ORDER BY updated_at DESC, rowid DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]

    def upsert_agent_memory(
        self,
        mem_key: str,
        content: str,
        *,
        category: str = "general",
        source_session_id: str = "",
        max_entries: int = 24,
    ) -> dict[str, Any]:
        clean_key = (mem_key or "").strip()[:80]
        clean_content = (content or "").strip()[:320]
        if not clean_key or not clean_content:
            raise ValueError("Memory key and content must be non-empty.")
        clean_cat = (category or "general").strip()[:40]
        now = utc_now_iso()
        with self.session() as conn:
            existing = conn.execute(
                "SELECT * FROM agent_memory WHERE mem_key = ?",
                (clean_key,),
            ).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE agent_memory
                    SET category = ?, content = ?, source_session_id = ?, updated_at = ?
                    WHERE mem_key = ?
                    """,
                    (clean_cat, clean_content, source_session_id, now, clean_key),
                )
            else:
                mem_id = f"mem_{uuid.uuid4().hex[:12]}"
                conn.execute(
                    """
                    INSERT INTO agent_memory (
                        id, mem_key, category, content, source_session_id, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (mem_id, clean_key, clean_cat, clean_content, source_session_id, now, now),
                )
            if max_entries > 0:
                conn.execute(
                    """
                    DELETE FROM agent_memory
                    WHERE id NOT IN (
                        SELECT id FROM agent_memory
                        ORDER BY updated_at DESC, rowid DESC
                        LIMIT ?
                    )
                    """,
                    (int(max_entries),),
                )
            row = conn.execute(
                "SELECT * FROM agent_memory WHERE mem_key = ?",
                (clean_key,),
            ).fetchone()
        return dict(row)

    def clear_agent_memories(self) -> int:
        with self.session() as conn:
            cur = conn.execute("DELETE FROM agent_memory")
        return int(cur.rowcount or 0)

    # ---- v0.9 Multimodal Semantic Vector Store (sqlite-vec + numpy fallback) ----

    def upsert_visual_vectors(self, rows: list[dict[str, Any]]) -> int:
        """Atomically upsert visual 768-d float32 vectors into vec_visual_map, vec_visual, and meta."""
        if not rows:
            return 0
        now = utc_now_iso()
        written = 0
        with self.session() as conn:
            for row in rows:
                item_id = str(row.get("item_id") or "").strip()
                emb = row.get("embedding")
                if not item_id or not isinstance(emb, (bytes, bytearray)) or len(emb) != 768 * 4:
                    continue
                emb_bytes = bytes(emb)
                volume_id = str(row.get("volume_id") or "")
                media_kind = str(row.get("media_kind") or "")
                content_sig = str(row.get("content_sig") or "")
                model_id = str(row.get("model_id") or "siglip2")

                existing = conn.execute(
                    "SELECT rowid FROM vec_visual_map WHERE item_id = ?",
                    (item_id,),
                ).fetchone()
                if existing is not None:
                    rid = int(existing["rowid"])
                    conn.execute(
                        """
                        UPDATE vec_visual_map
                        SET volume_id = ?, media_kind = ?, embedding_blob = ?
                        WHERE rowid = ?
                        """,
                        (volume_id, media_kind, emb_bytes, rid),
                    )
                else:
                    cur = conn.execute(
                        """
                        INSERT INTO vec_visual_map (item_id, volume_id, media_kind, embedding_blob)
                        VALUES (?, ?, ?, ?)
                        """,
                        (item_id, volume_id, media_kind, emb_bytes),
                    )
                    rid = int(cur.lastrowid)

                if self.vec_enabled:
                    conn.execute("DELETE FROM vec_visual WHERE rowid = ?", (rid,))
                    conn.execute(
                        "INSERT INTO vec_visual (rowid, embedding) VALUES (?, ?)",
                        (rid, emb_bytes),
                    )

                conn.execute(
                    """
                    INSERT INTO semantic_index_meta (item_id, modality, model_id, content_sig, chunk_count, indexed_at)
                    VALUES (?, 'visual', ?, ?, 1, ?)
                    ON CONFLICT(item_id, modality) DO UPDATE SET
                        model_id = excluded.model_id,
                        content_sig = excluded.content_sig,
                        chunk_count = 1,
                        indexed_at = excluded.indexed_at
                    """,
                    (item_id, model_id, content_sig, now),
                )
                written += 1
        return written

    def upsert_doc_chunk_vectors(
        self,
        item_id: str,
        volume_id: str,
        chunks: list[tuple[int, str, bytes]],
        *,
        content_sig: str = "",
        model_id: str = "bge_zh",
    ) -> int:
        """Replace all document chunk 512-d float32 vectors for `item_id`."""
        iid = (item_id or "").strip()
        if not iid:
            return 0
        now = utc_now_iso()
        valid = [
            (int(idx), str(txt), bytes(blob))
            for idx, txt, blob in (chunks or [])
            if isinstance(blob, (bytes, bytearray)) and len(blob) == 512 * 4 and str(txt).strip()
        ]
        with self.session() as conn:
            old_rows = conn.execute(
                "SELECT rowid FROM vec_doc_map WHERE item_id = ?",
                (iid,),
            ).fetchall()
            if old_rows:
                if self.vec_enabled:
                    for r in old_rows:
                        conn.execute("DELETE FROM vec_doc WHERE rowid = ?", (int(r["rowid"]),))
                conn.execute("DELETE FROM vec_doc_map WHERE item_id = ?", (iid,))

            for cidx, ctext, cblob in valid:
                cur = conn.execute(
                    """
                    INSERT INTO vec_doc_map (item_id, volume_id, chunk_idx, chunk_text, embedding_blob)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (iid, str(volume_id or ""), cidx, ctext, cblob),
                )
                rid = int(cur.lastrowid)
                if self.vec_enabled:
                    conn.execute(
                        "INSERT INTO vec_doc (rowid, embedding) VALUES (?, ?)",
                        (rid, cblob),
                    )

            conn.execute(
                """
                INSERT INTO semantic_index_meta (item_id, modality, model_id, content_sig, chunk_count, indexed_at)
                VALUES (?, 'document', ?, ?, ?, ?)
                ON CONFLICT(item_id, modality) DO UPDATE SET
                    model_id = excluded.model_id,
                    content_sig = excluded.content_sig,
                    chunk_count = excluded.chunk_count,
                    indexed_at = excluded.indexed_at
                """,
                (iid, model_id, content_sig, len(valid), now),
            )
        return len(valid)

    def delete_item_vectors(self, item_id: str) -> None:
        iid = (item_id or "").strip()
        if not iid:
            return
        with self.session() as conn:
            vrow = conn.execute("SELECT rowid FROM vec_visual_map WHERE item_id = ?", (iid,)).fetchone()
            if vrow is not None:
                if self.vec_enabled:
                    conn.execute("DELETE FROM vec_visual WHERE rowid = ?", (int(vrow["rowid"]),))
                conn.execute("DELETE FROM vec_visual_map WHERE rowid = ?", (int(vrow["rowid"]),))
            drows = conn.execute("SELECT rowid FROM vec_doc_map WHERE item_id = ?", (iid,)).fetchall()
            if drows:
                if self.vec_enabled:
                    for r in drows:
                        conn.execute("DELETE FROM vec_doc WHERE rowid = ?", (int(r["rowid"]),))
                conn.execute("DELETE FROM vec_doc_map WHERE item_id = ?", (iid,))
            conn.execute("DELETE FROM semantic_index_meta WHERE item_id = ?", (iid,))

    def get_semantic_meta_map(self, modality: str) -> dict[str, str]:
        with self.session() as conn:
            rows = conn.execute(
                "SELECT item_id, content_sig FROM semantic_index_meta WHERE modality = ?",
                (str(modality),),
            ).fetchall()
        return {str(r["item_id"]): str(r["content_sig"] or "") for r in rows}

    def get_visual_vector(self, item_id: str) -> bytes | None:
        iid = (item_id or "").strip()
        if not iid:
            return None
        with self.session() as conn:
            row = conn.execute(
                "SELECT embedding_blob FROM vec_visual_map WHERE item_id = ?",
                (iid,),
            ).fetchone()
        return bytes(row["embedding_blob"]) if row else None

    def search_visual_knn(self, query_blob: bytes, *, limit: int = 40) -> list[dict[str, Any]]:
        if not isinstance(query_blob, (bytes, bytearray)) or len(query_blob) != 768 * 4:
            return []
        qbytes = bytes(query_blob)
        k = max(1, int(limit))
        with self.session() as conn:
            if self.vec_enabled:
                rows = conn.execute(
                    """
                    SELECT m.item_id, m.volume_id, m.media_kind, v.distance
                    FROM vec_visual v
                    INNER JOIN vec_visual_map m ON m.rowid = v.rowid
                    WHERE v.embedding MATCH ? AND k = ?
                    ORDER BY v.distance ASC
                    """,
                    (qbytes, k),
                ).fetchall()
                return [
                    {
                        "item_id": str(r["item_id"]),
                        "volume_id": str(r["volume_id"] or ""),
                        "media_kind": str(r["media_kind"] or ""),
                        "score": round(max(0.0, min(1.0, 1.0 - float(r["distance"]))), 4),
                    }
                    for r in rows
                ]
            rows = conn.execute(
                "SELECT item_id, volume_id, media_kind, embedding_blob FROM vec_visual_map"
            ).fetchall()
        if not rows:
            return []
        import numpy as np

        qv = np.frombuffer(qbytes, dtype=np.float32)
        qv = qv / max(float(np.linalg.norm(qv)), 1e-12)
        mat = np.stack([np.frombuffer(r["embedding_blob"], dtype=np.float32) for r in rows], axis=0)
        norms = np.linalg.norm(mat, axis=1, keepdims=True)
        sims = (mat / np.maximum(norms, 1e-12)) @ qv
        order = np.argsort(sims)[::-1][:k]
        return [
            {
                "item_id": str(rows[int(i)]["item_id"]),
                "volume_id": str(rows[int(i)]["volume_id"] or ""),
                "media_kind": str(rows[int(i)]["media_kind"] or ""),
                "score": round(max(0.0, min(1.0, float(sims[int(i)]))), 4),
            }
            for i in order
        ]

    def search_doc_knn(self, query_blob: bytes, *, limit: int = 60) -> list[dict[str, Any]]:
        if not isinstance(query_blob, (bytes, bytearray)) or len(query_blob) != 512 * 4:
            return []
        qbytes = bytes(query_blob)
        k = max(1, int(limit))
        with self.session() as conn:
            if self.vec_enabled:
                rows = conn.execute(
                    """
                    SELECT c.item_id, c.volume_id, c.chunk_idx, c.chunk_text, v.distance
                    FROM vec_doc v
                    INNER JOIN vec_doc_map c ON c.rowid = v.rowid
                    WHERE v.embedding MATCH ? AND k = ?
                    ORDER BY v.distance ASC
                    """,
                    (qbytes, k),
                ).fetchall()
                return [
                    {
                        "item_id": str(r["item_id"]),
                        "volume_id": str(r["volume_id"] or ""),
                        "chunk_idx": int(r["chunk_idx"]),
                        "chunk_text": str(r["chunk_text"]),
                        "score": round(max(0.0, min(1.0, 1.0 - float(r["distance"]))), 4),
                    }
                    for r in rows
                ]
            rows = conn.execute(
                "SELECT item_id, volume_id, chunk_idx, chunk_text, embedding_blob FROM vec_doc_map"
            ).fetchall()
        if not rows:
            return []
        import numpy as np

        qv = np.frombuffer(qbytes, dtype=np.float32)
        qv = qv / max(float(np.linalg.norm(qv)), 1e-12)
        mat = np.stack([np.frombuffer(r["embedding_blob"], dtype=np.float32) for r in rows], axis=0)
        norms = np.linalg.norm(mat, axis=1, keepdims=True)
        sims = (mat / np.maximum(norms, 1e-12)) @ qv
        order = np.argsort(sims)[::-1][:k]
        return [
            {
                "item_id": str(rows[int(i)]["item_id"]),
                "volume_id": str(rows[int(i)]["volume_id"] or ""),
                "chunk_idx": int(rows[int(i)]["chunk_idx"]),
                "chunk_text": str(rows[int(i)]["chunk_text"]),
                "score": round(max(0.0, min(1.0, float(sims[int(i)]))), 4),
            }
            for i in order
        ]

    def list_visual_vectors_in_scope(
        self,
        *,
        volume_id: str = "",
        path_prefix: str = "",
    ) -> list[dict[str, Any]]:
        where = ["f.status NOT IN ('trashed', 'quarantined')"]
        params: list[Any] = []
        if volume_id:
            where.append("f.volume_id = ?")
            params.append(volume_id)
        with self.session() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    m.item_id, m.embedding_blob,
                    f.sha256, f.width, f.height, f.size_bytes, f.mtime_ns,
                    f.source_path, f.current_path, f.original_name, f.ext,
                    f.media_kind, f.thumb_relpath, f.category_id, f.subcategory_id,
                    f.sensitive, f.volume_id, f.status
                FROM vec_visual_map m
                INNER JOIN file_items f ON f.id = m.item_id
                WHERE {' AND '.join(where)}
                """,
                params,
            ).fetchall()
        if not path_prefix:
            return [dict(r) for r in rows]
        norm_prefix_key = _norm_fs_key(path_prefix)
        dir_cache: dict[str, str] = {}
        return [
            dict(r)
            for r in rows
            if _file_matches_prefix_cached(str(r["current_path"] or r["source_path"] or ""), norm_prefix_key, dir_cache)
        ]

    def get_semantic_index_stats(self) -> dict[str, Any]:
        with self.session() as conn:
            vis = int(conn.execute("SELECT COUNT(*) FROM vec_visual_map").fetchone()[0] or 0)
            chunks = int(conn.execute("SELECT COUNT(*) FROM vec_doc_map").fetchone()[0] or 0)
            docs = int(conn.execute("SELECT COUNT(DISTINCT item_id) FROM vec_doc_map").fetchone()[0] or 0)
            total_items = int(
                conn.execute("SELECT COUNT(DISTINCT item_id) FROM semantic_index_meta").fetchone()[0] or 0
            )
        return {
            "vec_enabled": bool(self.vec_enabled),
            "visual_vectors": vis,
            "doc_chunks": chunks,
            "indexed_docs": docs,
            "total_indexed_items": total_items,
        }
