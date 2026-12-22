"""Transactional execution and unified Undo for confirmed Harness proposals."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from zhengli.ai.strategy import ClassificationStrategy
from zhengli.config import ConfigStore
from zhengli.db.database import Database
from zhengli.engine.executor import (
    _copy_file_verified,
    _move_file_safe,
    _resolve_volume_binding,
    execute_items,
    preserve_file_timestamps,
    undo_batch,
)
from zhengli.engine.rulebook import _validate_and_normalize_rule
from zhengli.harness.scope import ScopeGuard
from zhengli.utils import compute_sha256, to_long_path, unique_destination_path, utc_now_iso


def execute_proposal(
    db: Database,
    config_store: ConfigStore,
    engine: Any,
    proposal_id: str,
    *,
    mcp_manager: Any = None,
) -> dict[str, Any]:
    """Execute a pending Agent proposal inside a tracked execution batch with full Undo."""
    prop = db.get_agent_proposal(proposal_id)
    if not prop:
        raise FileNotFoundError(f"Proposal not found: {proposal_id}")
    if prop["status"] != "pending":
        raise ValueError(f"提案当前状态为 '{prop['status']}'，不能重复执行。")

    session = db.get_agent_session(prop["session_id"])
    if not session:
        raise ValueError(f"所属会话不存在：{prop['session_id']}")

    scope = ScopeGuard(db, config_store, session)
    kind = prop["kind"]
    payload = prop.get("payload") or {}

    if kind == "organize_strategy":
        strat = ClassificationStrategy.model_validate(payload.get("strategy") or {})
        item_ids = [str(i) for i in (payload.get("item_ids") or []) if str(i).strip()]
        source_dir = str(payload.get("source_dir") or "")
        archive_mode = str(payload.get("archive_mode") or "in_place")
        rename_enabled = bool(payload.get("rename_enabled", False))
        volume_id = str(payload.get("volume_id") or "") or None
        settings = config_store.load_settings()
        dest_root = str(settings.destination_root or "")
        engine.apply_strategy(
            strat,
            item_ids or None,
            volume_id=volume_id,
            source_dir=source_dir,
            dest_root=dest_root,
            archive_mode=archive_mode,
            rename_enabled=rename_enabled,
            preserve_mtime=True,
            preserve_ctime=True,
            save_to_volume=bool(volume_id),
        )
        # Execute approved/tagged items under engine's batch engine
        exec_items = db.list_items_by_ids(item_ids) if item_ids else []
        for it in exec_items:
            db.update_file_item(it["id"], status="approved")
        exec_res = execute_items(
            db,
            config_store,
            item_ids,
            source="ai_workspace",
            preserve_mtime=True,
            preserve_ctime=True,
            archive_mode=archive_mode,
        )
        batch_id = str(exec_res.get("batch_id") or "")
        updated = db.update_agent_proposal(
            proposal_id,
            status="applied",
            batch_id=batch_id,
            result=exec_res,
            resolved_at=utc_now_iso(),
        )
        if engine is not None:
            engine.events.publish("batch_executed", exec_res)
        return {"ok": True, "proposal": updated, "batch_id": batch_id, "result": exec_res}

    if kind == "file_ops":
        total_ops = max(1, len(payload.get("operations") or []))
    elif kind == "metadata_update":
        total_ops = max(1, len(payload.get("updates") or []))
    else:
        total_ops = 1

    batch_id = db.create_batch(total_ops, source="ai_workspace")
    succeeded = 0
    failed = 0
    details: list[dict[str, Any]] = []

    if kind == "file_ops":
        ops = list(payload.get("operations") or [])
        preserve_mtime = bool(payload.get("preserve_mtime", True))
        preserve_ctime = bool(payload.get("preserve_ctime", True))
        for op in ops:
            action = str(op.get("action") or "")
            item_id = str(op.get("item_id") or "")
            src_raw = str(op.get("src_path") or "")
            dst_raw = str(op.get("dst_path") or "")
            try:
                if action == "mkdir":
                    dst_p = Path(os.path.abspath(dst_raw))
                    ok, err = scope.is_path_allowed(dst_p, for_write_report=True)
                    if not ok:
                        raise PermissionError(err)
                    created_dirs: list[str] = []
                    for parent_cand in [*reversed(dst_p.parents), dst_p]:
                        if not os.path.exists(to_long_path(parent_cand)):
                            os.makedirs(to_long_path(parent_cand), exist_ok=True)
                            created_dirs.append(str(parent_cand))
                    db.record_transaction(
                        batch_id,
                        "",
                        "",
                        str(dst_p),
                        "mkdir",
                        meta={"created_dirs": created_dirs or [str(dst_p)]},
                    )
                    succeeded += 1
                    details.append({"action": "mkdir", "dst_path": str(dst_p), "ok": True})
                    continue

                src_p = Path(os.path.abspath(src_raw))
                dst_p = Path(os.path.abspath(dst_raw))
                ok_src, err_src = scope.is_path_allowed(src_p)
                if not ok_src:
                    raise PermissionError(err_src)
                if action != "quarantine":
                    ok_dst, err_dst = scope.is_path_allowed(dst_p, for_write_report=True)
                    if not ok_dst:
                        raise PermissionError(err_dst)

                if not os.path.exists(to_long_path(src_p)):
                    raise FileNotFoundError(f"源文件不存在：{src_p}")

                src_stat = os.stat(to_long_path(src_p))
                sha = compute_sha256(src_p) if os.path.isfile(to_long_path(src_p)) else ""
                final_dst = (
                    unique_destination_path(dst_p)
                    if os.path.normcase(str(src_p)) != os.path.normcase(str(dst_p))
                    and os.path.exists(to_long_path(dst_p))
                    else dst_p
                )
                final_dst.parent.mkdir(parents=True, exist_ok=True)

                if action == "copy":
                    _copy_file_verified(src_p, final_dst, expected_sha256=sha or None)
                else:
                    _move_file_safe(src_p, final_dst, expected_sha256=sha or None)

                preserve_file_timestamps(
                    src_stat,
                    final_dst,
                    preserve_mtime=preserve_mtime,
                    preserve_ctime=preserve_ctime,
                )

                db.record_transaction(
                    batch_id,
                    item_id,
                    str(src_p),
                    str(final_dst),
                    "quarantine" if action == "quarantine" else ("copy" if action == "copy" else "move"),
                    sha256=sha,
                    original_name=src_p.name,
                )
                if item_id and action != "copy":
                    new_status = "quarantined" if action == "quarantine" else "executed"
                    fields: dict[str, Any] = {
                        "current_path": str(final_dst),
                        "original_name": final_dst.name,
                        "status": new_status,
                    }
                    vid, rel = _resolve_volume_binding(db, final_dst)
                    if vid:
                        fields["volume_id"] = vid
                    if rel:
                        fields["rel_path"] = rel
                    db.update_file_item(item_id, **fields)
                succeeded += 1
                details.append({"action": action, "src_path": str(src_p), "dst_path": str(final_dst), "ok": True})
            except Exception as exc:
                failed += 1
                details.append({"action": action, "src_path": src_raw, "dst_path": dst_raw, "ok": False, "error": str(exc)})

    elif kind == "metadata_update":
        for u in list(payload.get("updates") or []):
            item_id = str(u.get("item_id") or "")
            patch = dict(u.get("patch") or {})
            try:
                existing = db.get_file_item(item_id)
                if not existing:
                    raise FileNotFoundError(f"文件记录不存在：{item_id}")
                before = {k: existing.get(k) for k in patch}
                db.update_file_item(item_id, **patch)
                db.record_transaction(
                    batch_id,
                    item_id,
                    existing.get("current_path", ""),
                    existing.get("current_path", ""),
                    "metadata_update",
                    original_name=existing.get("original_name", ""),
                    meta={"before": before, "after": patch},
                )
                succeeded += 1
                details.append({"item_id": item_id, "ok": True})
            except Exception as exc:
                failed += 1
                details.append({"item_id": item_id, "ok": False, "error": str(exc)})

    elif kind == "write_report":
        out_raw = str(payload.get("output_path") or "")
        fmt = str(payload.get("format") or "md").lower()
        content = str(payload.get("content") or "")
        try:
            out_path = Path(os.path.abspath(out_raw))
            ok, err = scope.is_path_allowed(out_path, for_write_report=True)
            if not ok:
                raise PermissionError(err)
            out_path = unique_destination_path(out_path) if os.path.exists(to_long_path(out_path)) else out_path
            out_path.parent.mkdir(parents=True, exist_ok=True)
            encoding = "utf-8-sig" if fmt == "csv" else "utf-8"
            raw_bytes = content.encode(encoding)
            tmp_p = out_path.with_name(f".zhengli_rep_{proposal_id}.tmp")
            with open(to_long_path(tmp_p), "wb") as f:
                f.write(raw_bytes)
            os.replace(to_long_path(tmp_p), to_long_path(out_path))
            sha = compute_sha256(out_path)
            db.record_transaction(
                batch_id,
                "",
                "",
                str(out_path),
                "create_file",
                sha256=sha,
                original_name=out_path.name,
                meta={"backup_dir": str(config_store.backups_dir)},
            )
            succeeded += 1
            details.append({"output_path": str(out_path), "ok": True})
        except Exception as exc:
            failed += 1
            details.append({"output_path": out_raw, "ok": False, "error": str(exc)})

    elif kind == "edit_text":
        path_raw = str(payload.get("path") or "")
        item_id = str(payload.get("item_id") or "")
        new_content = str(payload.get("new_content") or "")
        try:
            target = Path(os.path.abspath(path_raw))
            ok, err = scope.is_path_allowed(target)
            if not ok:
                raise PermissionError(err)
            lp = to_long_path(target)
            if not os.path.isfile(lp):
                raise FileNotFoundError(f"目标文件不存在：{target}")
            st = os.stat(lp)
            orig_bytes = Path(lp).read_bytes()
            backup_path = config_store.backups_dir / f"{proposal_id}_{batch_id}.bak"
            backup_path.parent.mkdir(parents=True, exist_ok=True)
            backup_path.write_bytes(orig_bytes)

            tmp_p = target.with_name(f".zhengli_edit_{proposal_id}.tmp")
            with open(to_long_path(tmp_p), "wb") as f:
                f.write(new_content.encode("utf-8"))
            os.replace(to_long_path(tmp_p), lp)
            # Preserve creation time on Windows (while mtime naturally reflects edit unless preserved)
            if os.name == "nt":
                from zhengli.engine.executor import _set_windows_file_times, _stat_ctime_ns

                _set_windows_file_times(lp, ctime_ns=_stat_ctime_ns(st), atime_ns=None, mtime_ns=None)
            sha_after = compute_sha256(target)
            orig_ctime_ns = int(getattr(st, "st_ctime_ns", st.st_mtime_ns))
            if hasattr(st, "st_birthtime_ns"):
                orig_ctime_ns = int(st.st_birthtime_ns)
            db.record_transaction(
                batch_id,
                item_id,
                str(target),
                str(target),
                "edit_text",
                sha256=sha_after,
                original_name=target.name,
                meta={
                    "backup_path": str(backup_path),
                    "orig_mtime_ns": int(st.st_mtime_ns),
                    "orig_atime_ns": int(st.st_atime_ns),
                    "orig_ctime_ns": orig_ctime_ns,
                },
            )
            succeeded += 1
            details.append({"path": str(target), "ok": True})
        except Exception as exc:
            failed += 1
            details.append({"path": path_raw, "ok": False, "error": str(exc)})

    elif kind == "create_rule":
        raw_rule = payload.get("rule") or {}
        try:
            normalized = _validate_and_normalize_rule(raw_rule, 0)
            created = db.create_rule(normalized)
            db.record_transaction(
                batch_id,
                "",
                "",
                created["id"],
                "create_rule",
                original_name=created["name"],
                meta={"rule_id": created["id"]},
            )
            succeeded += 1
            details.append({"rule_id": created["id"], "name": created["name"], "ok": True})
        except Exception as exc:
            failed += 1
            details.append({"ok": False, "error": str(exc)})

    elif kind == "mcp_call":
        server_id = str(payload.get("server_id") or "")
        tool_name = str(payload.get("tool_name") or "")
        arguments = payload.get("arguments") if isinstance(payload.get("arguments"), dict) else {}
        try:
            if mcp_manager is None:
                raise RuntimeError("MCP 客户端管理器未初始化，无法执行外部工具。")
            mcp_res = mcp_manager.call_external_tool(server_id, tool_name, arguments)
            if mcp_res.get("ok") is False and mcp_res.get("error"):
                raise RuntimeError(str(mcp_res["error"]))
            db.record_transaction(
                batch_id,
                "",
                server_id,
                tool_name,
                "mcp_call",
                original_name=f"{server_id}/{tool_name}",
                meta={"server_id": server_id, "tool_name": tool_name},
            )
            succeeded += 1
            details.append({"server_id": server_id, "tool_name": tool_name, "mcp_result": mcp_res, "ok": True})
        except Exception as exc:
            failed += 1
            details.append({"server_id": server_id, "tool_name": tool_name, "ok": False, "error": str(exc)})

    else:
        db.finalize_batch(batch_id, 0, 1)
        raise ValueError(f"未知提案类型：{kind}")

    db.finalize_batch(batch_id, succeeded, failed)
    status = "applied" if succeeded > 0 and failed == 0 else ("applied" if succeeded > 0 else "failed")
    res_obj = {"batch_id": batch_id, "succeeded": succeeded, "failed": failed, "details": details}
    updated = db.update_agent_proposal(
        proposal_id,
        status=status,
        batch_id=batch_id,
        result=res_obj,
        resolved_at=utc_now_iso(),
    )
    if engine is not None and succeeded > 0:
        engine.events.publish("batch_executed", res_obj)
    return {"ok": failed == 0, "proposal": updated, "batch_id": batch_id, "result": res_obj}


def undo_proposal(
    db: Database,
    engine: Any,
    proposal_id: str,
) -> dict[str, Any]:
    """Roll back every transaction produced by an applied Agent proposal."""
    prop = db.get_agent_proposal(proposal_id)
    if not prop:
        raise FileNotFoundError(f"Proposal not found: {proposal_id}")
    batch_id = str(prop.get("batch_id") or "").strip()
    if not batch_id:
        raise ValueError("该提案尚未关联可执行批次，无法撤销。")
    res = undo_batch(db, batch_id)
    updated = db.get_agent_proposal(proposal_id)
    if engine is not None and res.get("reverted", 0) > 0:
        engine.events.publish("batch_undone", res)
    return {"ok": res.get("failed", 0) == 0, "proposal": updated, "undo": res}
