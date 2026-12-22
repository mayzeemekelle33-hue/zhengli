"""End-to-end FastAPI TestClient verification for v0.5 disk memory & dynamic strategy REST APIs."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

from zhengli.main import create_app


def _make_vol_info(
    mount_dir: Path,
    volume_id: str,
    *,
    label: str = "MediaDisk-2T",
    serial: str = "ABCD-1234",
) -> dict[str, Any]:
    mount_str = str(mount_dir.resolve())
    return {
        "volume_id": volume_id,
        "volume_guid": f"\\\\?\\Volume{{{volume_id}}}\\",
        "serial_number": serial,
        "label": label,
        "fs_type": "NTFS",
        "total_bytes": 2_000_000_000_000,
        "free_bytes": 1_200_000_000_000,
        "mount_letter": mount_str,
        "is_online": True,
    }


def _make_identify_fn(volumes_by_root: list[tuple[Path, dict[str, Any]]]):
    resolved_pairs = [(root.resolve(), info) for root, info in volumes_by_root]

    def _identify(path: Path) -> dict[str, Any] | None:
        target = Path(path).resolve()
        for root, info in resolved_pairs:
            try:
                rel = target.relative_to(root)
            except ValueError:
                continue
            rel_posix = "" if str(rel) == "." else rel.as_posix()
            return {**info, "rel_path": rel_posix}
        return None

    return _identify


def _save_png(path: Path, color: tuple[int, int, int, int] = (20, 120, 220, 255)) -> None:
    img = Image.new("RGBA", (128, 128), color)
    img.save(path, format="PNG")


def test_v3_volumes_lifecycle_refresh_inspect_patch_and_sync(tmp_path: Path) -> None:
    disk_old = tmp_path / "disk_old"
    disk_new = tmp_path / "disk_new"
    (disk_old / "clips").mkdir(parents=True)
    (disk_new / "clips").mkdir(parents=True)
    (disk_new / "clips" / "sample.txt").write_text("clip notes", encoding="utf-8")

    app = create_app(data_dir=tmp_path / "data", auto_start_watcher=False)
    client = TestClient(app)

    vol_id = "vol_test_disk_001"
    vol_old = _make_vol_info(disk_old, vol_id, label="Scratch-2T")
    vol_new = _make_vol_info(disk_new, vol_id, label="Scratch-2T")

    # Seed DB volume at old mount point + 1 item referencing old mount path
    app.state.db.upsert_volume(
        {
            **vol_old,
            "last_mount_letter": str(disk_old.resolve()),
        }
    )
    app.state.db.upsert_file_item(
        {
            "id": "item_remap_1",
            "job_id": "",
            "source_path": str((disk_old / "clips" / "sample.txt").resolve()),
            "current_path": str((disk_old / "clips" / "sample.txt").resolve()),
            "destination_path": str((disk_old / "clips" / "sample.txt").resolve()),
            "original_name": "sample.txt",
            "ext": ".txt",
            "media_kind": "document",
            "size_bytes": 10,
            "mtime_ns": 1000,
            "volume_id": vol_id,
            "rel_path": "clips/sample.txt",
            "status": "needs_review",
        }
    )

    # GET /api/volumes?refresh=false returns seeded volume
    r_list = client.get("/api/volumes", params={"refresh": "false"})
    assert r_list.status_code == 200
    vols = r_list.json()
    assert any(v["volume_id"] == vol_id for v in vols)

    # POST /api/volumes/refresh detects mount-letter change and remaps item paths
    with patch("zhengli.storage.volumes.list_mounted_volumes", return_value=[vol_new]):
        r_refresh = client.post("/api/volumes/refresh")
    assert r_refresh.status_code == 200
    ref_body = r_refresh.json()
    assert ref_body["remapped_items"] >= 1
    assert isinstance(ref_body["imported_checkpoints"], int)
    assert any(v["volume_id"] == vol_id and v["is_online"] is True for v in ref_body["volumes"])

    remapped_item = client.get("/api/items/item_remap_1").json()
    assert str(disk_new.resolve()).lower() in remapped_item["current_path"].lower()

    # GET /api/volumes?refresh=true works cleanly
    with patch("zhengli.storage.volumes.list_mounted_volumes", return_value=[vol_new]):
        r_list_ref = client.get("/api/volumes", params={"refresh": "true"})
    assert r_list_ref.status_code == 200
    assert any(v["volume_id"] == vol_id for v in r_list_ref.json())

    # PATCH /api/volumes/{volume_id} updates user preferences (and 404 for unknown)
    assert client.patch("/api/volumes/nonexistent_vol", json={"label": "Nope"}).status_code == 404
    r_patch = client.patch(
        f"/api/volumes/{vol_id}",
        json={
            "label": "素材盘-重命名",
            "default_archive_mode": "copy_new",
            "default_rename_enabled": True,
            "preserve_ctime": False,
        },
    )
    assert r_patch.status_code == 200
    patched = r_patch.json()
    assert patched["label"] == "素材盘-重命名"
    assert patched["default_archive_mode"] == "copy_new"
    assert patched["default_rename_enabled"] is True
    assert patched["preserve_ctime"] is False

    # POST /api/volumes/inspect validates missing path -> 400
    assert client.post("/api/volumes/inspect", json={"path": str(tmp_path / "missing_dir")}).status_code == 400

    # Inspect before checkpoint export
    identify_fn = _make_identify_fn([(disk_new, vol_new)])
    with patch("zhengli.api.routes_v3.identify_volume_for_path", side_effect=identify_fn):
        r_insp_before = client.post("/api/volumes/inspect", json={"path": str(disk_new / "clips")})
    assert r_insp_before.status_code == 200
    insp_before = r_insp_before.json()
    assert insp_before["volume"]["volume_id"] == vol_id
    assert insp_before["rel_path"] == "clips"
    assert insp_before["memory_items"] == 1
    assert insp_before["has_saved_strategy"] is False
    assert insp_before["checkpoint_exists"] is False

    # POST /api/volumes/{volume_id}/sync exports `.zhengli-disk` checkpoint (404 on unknown)
    assert client.post("/api/volumes/nonexistent_vol/sync", json={"direction": "both"}).status_code == 404
    r_sync_exp = client.post(
        f"/api/volumes/{vol_id}/sync",
        json={"direction": "export", "fallback_dir": str(disk_new)},
    )
    assert r_sync_exp.status_code == 200
    sync_exp = r_sync_exp.json()
    assert sync_exp["ok"] is True
    assert sync_exp["exported_items"] == 1
    assert (disk_new / ".zhengli-disk" / "disk_manifest.json").is_file()

    # Inspect after checkpoint export shows checkpoint_exists == True
    with patch("zhengli.api.routes_v3.identify_volume_for_path", side_effect=identify_fn):
        r_insp_after = client.post("/api/volumes/inspect", json={"path": str(disk_new / "clips")})
    assert r_insp_after.status_code == 200
    assert r_insp_after.json()["checkpoint_exists"] is True

    # Sync direction='both' & 'import' succeed cleanly
    r_sync_both = client.post(f"/api/volumes/{vol_id}/sync", json={"direction": "both"})
    assert r_sync_both.status_code == 200
    r_sync_imp = client.post(f"/api/volumes/{vol_id}/sync", json={"direction": "import"})
    assert r_sync_imp.status_code == 200


def test_v3_strategy_propose_refine_apply_and_memory_reuse(tmp_path: Path) -> None:
    disk_root = tmp_path / "disk_e"
    src = disk_root / "inbox"
    src.mkdir(parents=True)
    dest_alt = tmp_path / "dest_archive"
    dest_alt.mkdir()

    (src / "2026_星巴克发票.txt").write_text("电子发票 金额 42.00 元", encoding="utf-8")
    _save_png(src / "logo_alpha.png", color=(10, 200, 150, 128))
    (src / "drone_clip.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 4096)

    vol_id = "vol_strategy_001"
    vol_info = _make_vol_info(disk_root, vol_id, label="创作素材盘")
    identify_fn = _make_identify_fn([(disk_root, vol_info)])

    app = create_app(data_dir=tmp_path / "data", auto_start_watcher=False)
    client = TestClient(app)

    with patch("zhengli.storage.volumes.identify_volume_for_path", side_effect=identify_fn):
        job = app.state.engine.start_scan_job(str(src), dest_root="", in_place=True, use_ai=False, sync=True)
    assert job["status"] == "completed"
    assert job["total_files"] == 3

    # 1) Propose strategy (offline heuristic fallback)
    r_prop = client.post(
        "/api/strategy/propose",
        json={"job_id": job["id"], "volume_id": vol_id, "use_ai": False, "force_new": False},
    )
    assert r_prop.status_code == 200
    prop = r_prop.json()
    assert prop["item_count"] == 3
    strategy = prop["strategy"]
    assert strategy["source"] == "heuristic"
    assert len(strategy["rules"]) >= 1
    assert len(strategy["groups"]) >= 1

    # 2) Refine strategy validation + offline NL refinement
    assert (
        client.post(
            "/api/strategy/refine",
            json={"strategy": {"bad": True}, "instruction": "按大小分", "use_ai": False},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/strategy/refine",
            json={"strategy": strategy, "instruction": "   ", "use_ai": False},
        ).status_code
        == 400
    )

    r_ref = client.post(
        "/api/strategy/refine",
        json={
            "strategy": strategy,
            "instruction": "把所有发票和合同合并到财务夹，不要按年份",
            "job_id": job["id"],
            "use_ai": False,
        },
    )
    assert r_ref.status_code == 200
    refined_body = r_ref.json()
    assert refined_body["item_count"] == 3
    refined = refined_body["strategy"]
    assert "把所有发票和合同合并到财务夹，不要按年份" in refined["user_instructions"]

    # Invalid strategy payload on /api/strategy/apply -> 400
    assert (
        client.post(
            "/api/strategy/apply",
            json={"strategy": {"invalid": 1}, "archive_mode": "in_place"},
        ).status_code
        == 400
    )

    # 3) Apply strategy across all 4 archive modes
    # 3a. in_place + save_to_volume=True
    r_in_place = client.post(
        "/api/strategy/apply",
        json={
            "strategy": refined,
            "job_id": job["id"],
            "volume_id": vol_id,
            "source_dir": str(src),
            "archive_mode": "in_place",
            "rename_enabled": False,
            "preserve_mtime": True,
            "preserve_ctime": True,
            "save_to_volume": True,
        },
    )
    assert r_in_place.status_code == 200
    ap_ip = r_in_place.json()
    assert ap_ip["updated"] == 3
    assert ap_ip["plan_tree"]["total_files"] == 3
    assert isinstance(ap_ip["rename_previews"], list)
    for it in client.get("/api/items", params={"job_id": job["id"]}).json()["items"]:
        assert it["planned_action"] == "move"
        assert str(src.resolve()).lower() in it["destination_path"].lower()

    # Memory reuse: inspect shows has_saved_strategy=True and propose returns source='memory'
    with patch("zhengli.api.routes_v3.identify_volume_for_path", side_effect=identify_fn):
        r_insp_saved = client.post("/api/volumes/inspect", json={"path": str(src)})
    assert r_insp_saved.status_code == 200
    assert r_insp_saved.json()["has_saved_strategy"] is True

    r_mem = client.post(
        "/api/strategy/propose",
        json={"job_id": job["id"], "volume_id": vol_id, "use_ai": False, "force_new": False},
    )
    assert r_mem.status_code == 200
    assert r_mem.json()["strategy"]["source"] == "memory"

    # force_new=True bypasses memory
    r_force = client.post(
        "/api/strategy/propose",
        json={"job_id": job["id"], "volume_id": vol_id, "use_ai": False, "force_new": True},
    )
    assert r_force.status_code == 200
    assert r_force.json()["strategy"]["source"] == "heuristic"

    # 3b. move_new + rename_enabled=True
    r_move_new = client.post(
        "/api/strategy/apply",
        json={
            "strategy": refined,
            "job_id": job["id"],
            "volume_id": vol_id,
            "source_dir": str(src),
            "archive_mode": "move_new",
            "dest_root": str(dest_alt),
            "rename_enabled": True,
            "save_to_volume": False,
        },
    )
    assert r_move_new.status_code == 200
    ap_mn = r_move_new.json()
    assert ap_mn["updated"] == 3
    assert ap_mn["plan_tree"]["total_files"] == 3
    assert len(ap_mn["rename_previews"]) == 3
    for prev in ap_mn["rename_previews"]:
        assert {"id", "original_name", "new_name", "source_path", "destination_path"}.issubset(prev.keys())
        assert str(dest_alt.resolve()).lower() in prev["destination_path"].lower()

    # Regression (#38): GET /api/plan/tree must NOT wrap move_new items under _External
    # when the original scan job was in_place=True (job.dest_root == src).
    tree_mn = client.get("/api/plan/tree", params={"job_id": job["id"]}).json()
    assert tree_mn["total_files"] == 3
    assert "_External" not in [c["name"] for c in tree_mn["tree"]["children"]]
    assert str(dest_alt.resolve()).lower() in tree_mn["tree"]["path"].lower()

    # 3c. copy_new
    r_copy_new = client.post(
        "/api/strategy/apply",
        json={
            "strategy": refined,
            "job_id": job["id"],
            "volume_id": vol_id,
            "source_dir": str(src),
            "archive_mode": "copy_new",
            "dest_root": str(dest_alt),
            "rename_enabled": False,
            "save_to_volume": False,
        },
    )
    assert r_copy_new.status_code == 200
    for it in client.get("/api/items", params={"job_id": job["id"]}).json()["items"]:
        assert it["planned_action"] == "copy"
        assert str(dest_alt.resolve()).lower() in it["destination_path"].lower()
    tree_cn = client.get("/api/plan/tree", params={"job_id": job["id"]}).json()
    assert tree_cn["total_files"] == 3
    assert "_External" not in [c["name"] for c in tree_cn["tree"]["children"]]
    assert str(dest_alt.resolve()).lower() in tree_cn["tree"]["path"].lower()

    # 3d. tag_only
    r_tag_only = client.post(
        "/api/strategy/apply",
        json={
            "strategy": refined,
            "job_id": job["id"],
            "volume_id": vol_id,
            "source_dir": str(src),
            "archive_mode": "tag_only",
            "rename_enabled": False,
            "save_to_volume": False,
        },
    )
    assert r_tag_only.status_code == 200
    for it in client.get("/api/items", params={"job_id": job["id"]}).json()["items"]:
        assert it["planned_action"] == "tag_only"
        assert os.path.normcase(os.path.abspath(it["destination_path"])) == os.path.normcase(
            os.path.abspath(it["current_path"])
        )


def test_v3_volume_filters_on_items_and_plan_tree(tmp_path: Path) -> None:
    disk_a = tmp_path / "disk_a"
    disk_b = tmp_path / "disk_b"
    disk_a.mkdir()
    disk_b.mkdir()
    (disk_a / "alpha_1.txt").write_text("alpha one", encoding="utf-8")
    (disk_a / "alpha_2.txt").write_text("alpha two", encoding="utf-8")
    (disk_b / "beta_1.txt").write_text("beta one", encoding="utf-8")

    vol_a = _make_vol_info(disk_a, "vol_filter_a", label="Disk-A")
    vol_b = _make_vol_info(disk_b, "vol_filter_b", label="Disk-B")
    identify_fn = _make_identify_fn([(disk_a, vol_a), (disk_b, vol_b)])

    app = create_app(data_dir=tmp_path / "data", auto_start_watcher=False)
    client = TestClient(app)

    with patch("zhengli.storage.volumes.identify_volume_for_path", side_effect=identify_fn):
        app.state.engine.start_scan_job(str(disk_a), dest_root=str(tmp_path / "out_a"), use_ai=False, sync=True)
        app.state.engine.start_scan_job(str(disk_b), dest_root=str(tmp_path / "out_b"), use_ai=False, sync=True)

    # /api/items?volume_id=...
    items_a = client.get("/api/items", params={"volume_id": "vol_filter_a"}).json()
    items_b = client.get("/api/items", params={"volume_id": "vol_filter_b"}).json()
    assert items_a["total"] == 2
    assert {it["original_name"] for it in items_a["items"]} == {"alpha_1.txt", "alpha_2.txt"}
    assert items_b["total"] == 1
    assert items_b["items"][0]["original_name"] == "beta_1.txt"

    # /api/plan/tree?volume_id=...
    tree_a = client.get("/api/plan/tree", params={"volume_id": "vol_filter_a"}).json()
    tree_b = client.get("/api/plan/tree", params={"volume_id": "vol_filter_b"}).json()
    assert tree_a["total_files"] == 2
    assert tree_b["total_files"] == 1


def test_v3_execute_preserves_timestamps_and_supports_tag_only(tmp_path: Path) -> None:
    disk_root = tmp_path / "disk_exec"
    src = disk_root / "raw"
    dest = disk_root / "organized"
    src.mkdir(parents=True)
    dest.mkdir(parents=True)

    f_tag = src / "keep_in_place.txt"
    f_copy = src / "preserve_copy_ts.txt"
    f_move = src / "preserve_move_ts.txt"
    f_tag.write_text("tag only content", encoding="utf-8")
    f_copy.write_text("copy content with old timestamp", encoding="utf-8")
    f_move.write_text("move content with old timestamp", encoding="utf-8")

    # Set distinct historical mtimes before scanning/executing
    old_mtime = 1_682_899_200  # 2023-05-01 00:00:00 UTC
    os.utime(f_copy, (old_mtime, old_mtime))
    os.utime(f_move, (old_mtime + 3600, old_mtime + 3600))
    copy_stat_before = os.stat(f_copy)
    move_stat_before = os.stat(f_move)

    vol_id = "vol_exec_001"
    vol_info = _make_vol_info(disk_root, vol_id, label="ExecDisk")
    identify_fn = _make_identify_fn([(disk_root, vol_info)])

    app = create_app(data_dir=tmp_path / "data", auto_start_watcher=False)
    client = TestClient(app)

    with patch("zhengli.storage.volumes.identify_volume_for_path", side_effect=identify_fn):
        job = app.state.engine.start_scan_job(str(src), dest_root=str(dest), use_ai=False, sync=True)
    assert job["status"] == "completed"

    items = client.get("/api/items", params={"job_id": job["id"]}).json()["items"]
    by_name = {it["original_name"]: it for it in items}
    tag_item = by_name["keep_in_place.txt"]
    copy_item = by_name["preserve_copy_ts.txt"]
    move_item = by_name["preserve_move_ts.txt"]

    # 1) Execute with archive_mode='tag_only': file stays untouched on disk
    r_tag = client.post(
        "/api/items/execute",
        json={
            "item_ids": [tag_item["id"]],
            "archive_mode": "tag_only",
            "preserve_mtime": True,
            "preserve_ctime": True,
            "sync_disk_memory": True,
        },
    )
    assert r_tag.status_code == 200
    tag_res = r_tag.json()
    assert tag_res["succeeded"] == 1
    assert tag_res["timestamps_preserved"] >= 1
    assert tag_res["checkpoint_synced"] is not None
    assert f_tag.exists()
    assert client.get(f"/api/items/{tag_item['id']}").json()["status"] == "executed"

    # 2) Execute with copy_new + preserve_mtime + preserve_ctime
    r_copy = client.post(
        "/api/items/execute",
        json={
            "item_ids": [copy_item["id"]],
            "archive_mode": "copy_new",
            "preserve_mtime": True,
            "preserve_ctime": True,
            "sync_disk_memory": True,
        },
    )
    assert r_copy.status_code == 200
    copy_res = r_copy.json()
    assert copy_res["succeeded"] == 1
    assert copy_res["timestamps_preserved"] >= 1
    assert "skipped" in copy_res
    assert copy_res["checkpoint_synced"] and copy_res["checkpoint_synced"]["ok"] is True

    updated_copy = client.get(f"/api/items/{copy_item['id']}").json()
    copy_dst = Path(updated_copy["destination_path"])
    assert copy_dst != f_copy
    assert copy_dst.exists()
    assert f_copy.exists()  # copy_new preserves source
    copy_dst_stat = os.stat(copy_dst)
    assert abs(copy_dst_stat.st_mtime_ns - copy_stat_before.st_mtime_ns) <= 2_000_000
    if os.name == "nt":
        assert abs(copy_dst_stat.st_ctime_ns - copy_stat_before.st_ctime_ns) <= 2_000_000

    # 3) Execute with move_new + preserve_mtime + preserve_ctime (and checkpoint stays in tmp_path)
    with patch("zhengli.storage.volumes.identify_volume_for_path", side_effect=identify_fn):
        r_move = client.post(
            "/api/items/execute",
            json={
                "item_ids": [move_item["id"]],
                "archive_mode": "move_new",
                "preserve_mtime": True,
                "preserve_ctime": True,
                "sync_disk_memory": True,
            },
        )
    assert r_move.status_code == 200
    move_res = r_move.json()
    assert move_res["succeeded"] == 1
    assert move_res["timestamps_preserved"] >= 1
    assert move_res["checkpoint_synced"] and move_res["checkpoint_synced"]["ok"] is True
    assert str(disk_root.resolve()).lower() in str(move_res["checkpoint_synced"].get("checkpoint_dir", "")).lower()

    updated_move = client.get(f"/api/items/{move_item['id']}").json()
    move_dst = Path(updated_move["current_path"])
    assert move_dst.exists()
    assert not f_move.exists()
    move_dst_stat = os.stat(move_dst)
    assert abs(move_dst_stat.st_mtime_ns - move_stat_before.st_mtime_ns) <= 2_000_000
    if os.name == "nt":
        assert abs(move_dst_stat.st_ctime_ns - move_stat_before.st_ctime_ns) <= 2_000_000
