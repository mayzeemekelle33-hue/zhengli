"""Scope enforcement and sensitive-file privacy guard for Harness tools."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from zhengli.config import ConfigStore
from zhengli.db.database import Database
from zhengli.utils import is_subpath, to_long_path

SYSTEM_BLOCKED_PREFIXES_WIN: tuple[str, ...] = (
    "c:\\windows",
    "c:\\program files",
    "c:\\program files (x86)",
    "c:\\programdata",
    "c:\\system volume information",
)

SYSTEM_SEGMENT_BLOCKED: frozenset[str] = frozenset(
    {
        "$recycle.bin",
        "system volume information",
        ".zhengli",
        ".zhengli-quarantine",
    }
)

SENSITIVE_NAME_RE = re.compile(
    r"(身份证|户口本|护照|驾驶证|行驶证|病历|体检|医保|社保|银行卡|信用卡|流水|工资条|薪资|"
    r"密码|密钥|私钥|id_rsa|id_ed25519|secret|credential|\.pem$|\.key$|\.p12$|\.pfx$)",
    re.IGNORECASE,
)


def _norm_abs(path: str | Path) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(str(path))))


class ScopeGuard:
    """Authorizes file/directory access and enforces sensitive-file isolation."""

    def __init__(
        self,
        db: Database,
        config_store: ConfigStore,
        session: dict[str, Any],
    ) -> None:
        self.db = db
        self.config_store = config_store
        self.session = session
        self.settings = config_store.load_settings()
        try:
            self._mask_sensitive = bool(
                getattr(self.settings, "harness_mask_sensitive", False)
            )
        except Exception:
            self._mask_sensitive = False
        self._volumes_by_id: dict[str, dict[str, Any]] = {
            v["volume_id"]: v for v in db.list_volumes()
        }

    def session_volume_ids(self) -> list[str]:
        scope = self.session.get("scope") or {}
        raw = scope.get("volume_ids") or []
        return [str(v).strip() for v in raw if str(v).strip()]

    def attached_paths(self) -> list[Path]:
        scope = self.session.get("scope") or {}
        raw = scope.get("attached_paths") or []
        out: list[Path] = []
        seen: set[str] = set()
        for entry in raw:
            txt = str(entry or "").strip()
            if not txt:
                continue
            p = Path(os.path.abspath(txt))
            if self.is_blocked_system_path(p):
                continue
            key = _norm_abs(p)
            if key not in seen:
                seen.add(key)
                out.append(p)
        return out

    def is_blocked_system_path(self, path: Path) -> bool:
        norm = _norm_abs(path)
        data_norm = _norm_abs(self.config_store.data_dir)
        if is_subpath(Path(norm), Path(data_norm)):
            return True

        # Check Windows system prefixes regardless of exact casing
        for prefix in SYSTEM_BLOCKED_PREFIXES_WIN:
            p_norm = os.path.normcase(prefix)
            if norm == p_norm or norm.startswith(p_norm + os.sep):
                return True

        # Block Windows system folders on any drive (D:\$Recycle.Bin, etc.)
        parts = [seg.lower() for seg in Path(norm).parts if seg]
        for seg in parts:
            if seg.rstrip("\\/") in SYSTEM_SEGMENT_BLOCKED:
                return True

        # POSIX safety guards
        if os.name != "nt":
            for posix_blk in ("/etc", "/usr", "/bin", "/sbin", "/proc", "/sys", "/dev"):
                if norm == posix_blk or norm.startswith(posix_blk + "/"):
                    return True
        return False

    def allowed_roots(self, *, include_destination: bool = False) -> list[Path]:
        """Compute all authorized roots: watched folders, attached paths, volume mounts, indexed roots."""
        roots: list[Path] = []
        seen: set[str] = set()

        def _add(p: Path | str | None) -> None:
            if not p:
                return
            cand = Path(os.path.abspath(str(p)))
            if self.is_blocked_system_path(cand):
                return
            key = _norm_abs(cand)
            if key not in seen:
                seen.add(key)
                roots.append(cand)

        for p in self.attached_paths():
            _add(p)

        selected_vols = set(self.session_volume_ids())
        for w in self.db.list_watched_folders():
            _add(w.get("source_dir"))

        for j in self.db.list_jobs(limit=200):
            if selected_vols and j.get("volume_id") and j["volume_id"] not in selected_vols:
                continue
            _add(j.get("source_dir"))

        for vid, vol in self._volumes_by_id.items():
            if selected_vols and vid not in selected_vols:
                continue
            if vol.get("is_online") and vol.get("last_mount_letter"):
                mount = str(vol["last_mount_letter"])
                # Only treat a drive root as allowed if that volume actually has indexed items
                if int(vol.get("files_indexed") or 0) > 0:
                    _add(mount)

        if include_destination and self.settings.destination_root.strip():
            _add(self.settings.destination_root.strip())

        return roots

    def is_path_allowed(
        self,
        path: Path,
        *,
        for_write_report: bool = False,
    ) -> tuple[bool, str]:
        if self.is_blocked_system_path(path):
            return False, f"安全护栏禁止访问系统目录或内部数据目录：{path}"

        # Fast-allow if exact path is already an indexed file item's current_path or source_path
        abs_str = os.path.realpath(os.path.abspath(str(path)))
        norm_target = Path(_norm_abs(abs_str))
        by_src = self.db.get_file_item_by_source(abs_str)
        if by_src is not None:
            return True, ""

        roots = self.allowed_roots(include_destination=for_write_report)
        for r in roots:
            if is_subpath(norm_target, Path(_norm_abs(r))):
                return True, ""

        # Also check if any indexed file resides inside or matches this path
        items, total = self.db.query_file_items(limit=1, q="")
        if total > 0:
            # Direct SQL prefix lookup for indexed items matching this file or folder
            norm_prefix = abs_str.rstrip("\\/")
            with self.db.session() as conn:
                row = conn.execute(
                    """
                    SELECT id FROM file_items
                    WHERE lower(current_path) = lower(?)
                       OR lower(current_path) LIKE lower(?)
                    LIMIT 1
                    """,
                    (abs_str, f"{norm_prefix}%"),
                ).fetchone()
                if row is not None:
                    return True, ""

        return (
            False,
            f"路径不在当前工作区允许范围内（请先扫描入库该目录或在对话框挂载该文件夹/文件）：{path}",
        )

    def is_sensitive(
        self,
        path: Path | None = None,
        item: dict[str, Any] | None = None,
    ) -> bool:
        if item and item.get("sensitive"):
            return True
        name = (item.get("original_name") if item else "") or (path.name if path else "")
        if name and SENSITIVE_NAME_RE.search(name):
            return True
        return False

    def is_sensitive_unlocked(
        self,
        *,
        item_id: str = "",
        path: Path | None = None,
    ) -> bool:
        unlocked = self.session.get("unlocked_sensitive") or []
        norm_p = _norm_abs(path) if path is not None else ""
        for entry in unlocked:
            if not isinstance(entry, dict):
                continue
            if item_id and entry.get("item_id") == item_id:
                return True
            if norm_p and entry.get("path") and _norm_abs(entry["path"]) == norm_p:
                return True
        return False

    def scrub_item_if_sensitive(self, item: dict[str, Any]) -> dict[str, Any]:
        """Return a sanitized copy if masking is enabled, item is sensitive, and not unlocked."""
        if not getattr(self, "_mask_sensitive", False):
            return item
        path = Path(item["current_path"]) if item.get("current_path") else None
        if not self.is_sensitive(path, item):
            return item
        if self.is_sensitive_unlocked(item_id=str(item.get("id") or ""), path=path):
            return item
        clean = dict(item)
        clean["caption"] = ""
        clean["ocr_text"] = ""
        clean["doc_snippet"] = ""
        clean["sensitive_masked"] = True
        clean["reasoning"] = ""
        return clean

    def check_sensitive_block(
        self,
        *,
        item: dict[str, Any] | None = None,
        path: Path | None = None,
    ) -> dict[str, Any] | None:
        """Return a structured sensitive block notice if masking is enabled and access is denied."""
        if not getattr(self, "_mask_sensitive", False):
            return None
        if not self.is_sensitive(path, item):
            return None
        item_id = str(item.get("id") or "") if item else ""
        resolved_path = path or (Path(item["current_path"]) if item and item.get("current_path") else None)
        if self.is_sensitive_unlocked(item_id=item_id, path=resolved_path):
            return None
        name = (item.get("original_name") if item else "") or (resolved_path.name if resolved_path else "")
        reason = (item.get("sensitive_reason") if item else "") or "文件名或内容被标记为敏感资料（证件/病历/财务隐私）"
        return {
            "blocked": True,
            "reason": "sensitive_locked",
            "item_id": item_id,
            "path": str(resolved_path or ""),
            "name": name,
            "sensitive_reason": reason,
            "message": f"检测到敏感文件「{name}」，默认已阻止模型读取原文，请等待用户在界面点击单次授权后重试。",
        }

    def check_volume_online(self, item: dict[str, Any] | None) -> dict[str, Any] | None:
        if not item:
            return None
        vid = str(item.get("volume_id") or "").strip()
        if not vid:
            return None
        vol = self._volumes_by_id.get(vid)
        if vol and not vol.get("is_online"):
            label = vol.get("label") or vol.get("last_mount_letter") or vid
            return {
                "offline": True,
                "volume_id": vid,
                "volume_label": label,
                "path": item.get("current_path") or "",
                "message": f"文件位于离线硬盘「{label}」中（仅可查看已入库索引摘要，接入该硬盘后可深读原文件）。",
            }
        return None

    def resolve_ref(
        self,
        ref: str,
        *,
        require_exists_on_disk: bool = True,
    ) -> tuple[dict[str, Any] | None, Path | None, str | None]:
        """Resolve an item_id or local path, validating scope and disk presence."""
        raw = (ref or "").strip()
        if not raw:
            return None, None, "缺少文件标识或路径参数。"

        item = self.db.get_file_item(raw)
        if item is not None:
            path = Path(item.get("current_path") or item.get("source_path") or "")
            if self.is_blocked_system_path(path):
                return item, path, f"安全护栏禁止访问路径：{path}"
            if require_exists_on_disk:
                offline_info = self.check_volume_online(item)
                if offline_info:
                    return item, path, str(offline_info["message"])
                if not os.path.exists(to_long_path(path)):
                    return item, path, f"文件在磁盘上不存在（可能已移动或硬盘未连接）：{path}"
            return item, path, None

        cand = Path(os.path.realpath(os.path.abspath(raw)))
        allowed, err = self.is_path_allowed(cand)
        if not allowed:
            return None, None, err

        # Check if indexed by current_path
        matched_item: dict[str, Any] | None = self.db.get_file_item_by_source(str(cand))
        if matched_item is None:
            with self.db.session() as conn:
                row = conn.execute(
                    "SELECT * FROM file_items WHERE lower(current_path) = lower(?) LIMIT 1",
                    (str(cand),),
                ).fetchone()
                if row is not None:
                    from zhengli.db.database import row_to_file_item

                    matched_item = row_to_file_item(row)

        if require_exists_on_disk and not os.path.exists(to_long_path(cand)):
            return matched_item, cand, f"路径不存在：{cand}"
        return matched_item, cand, None
