"""End-to-end FastAPI TestClient verification."""

from __future__ import annotations

import time
from pathlib import Path

from fastapi.testclient import TestClient

from zhengli.main import create_app


def test_api_lifecycle_and_offline_guard(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path / "data", auto_start_watcher=False)
    client = TestClient(app)

    # Health & stats
    h = client.get("/api/health").json()
    assert h["ok"] is True
    assert h["fts_tokenizer"] in ("trigram", "unicode61")

    # Strict offline rejection on PUT /api/settings
    settings = client.get("/api/settings").json()
    assert settings["ui_language"] == "zh-CN"
    assert settings["output_language"] == "zh-CN"

    bad = {**settings, "ai_base_url": "https://api.openai.com/v1"}
    resp_bad = client.put("/api/settings", json=bad)
    assert resp_bad.status_code == 400

    # Create sample files & run scan job
    src = tmp_path / "inbox"
    src.mkdir()
    (src / "星巴克发票.txt").write_text("电子发票 金额 42.00 元", encoding="utf-8")
    (src / "Inter.ttf").write_bytes(b"font")

    # Seed preset static rules
    seed = client.post("/api/rules/seed-presets").json()
    assert seed["created"] >= 4

    job = client.post(
        "/api/jobs/scan",
        json={
            "source_dir": str(src),
            "dest_root": str(tmp_path / "organized"),
            "in_place": False,
            "recursive": True,
            "action_mode": "move",
            "use_ai": False,
        },
    ).json()

    # Wait briefly for background scan thread
    for _ in range(50):
        j = client.get(f"/api/jobs/{job['id']}").json()
        if j["status"] in ("completed", "failed"):
            break
        time.sleep(0.05)
    assert j["status"] == "completed"
    assert j["total_files"] == 2

    # Search with short Chinese query
    listed = client.get("/api/items", params={"q": "发票"}).json()
    assert listed["total"] == 1
    inv = listed["items"][0]

    # Patch item category & save rule from correction
    patched = client.patch(
        f"/api/items/{inv['id']}",
        json={"category_id": "documents", "subcategory_id": "finance_invoices", "status": "approved"},
    ).json()
    assert patched["status"] == "approved"
    assert "财务发票" in patched["destination_path"]

    saved_rule = client.post(
        f"/api/items/{inv['id']}/save-rule",
        json={"match_by": "keyword", "keyword": "星巴克"},
    ).json()
    assert saved_rule["keyword"] == "星巴克"

    # Execute all approved & undo batch
    exec_res = client.post("/api/items/execute", json={"include_all_approved": True}).json()
    assert exec_res["succeeded"] == 1
    assert not (src / "星巴克发票.txt").exists()

    batches = client.get("/api/batches").json()
    assert len(batches) == 1
    undo = client.post(f"/api/batches/{exec_res['batch_id']}/undo").json()
    assert undo["reverted"] == 1
    assert (src / "星巴克发票.txt").exists()

    # Export CSV includes UTF-8 BOM + Chinese
    csv_resp = client.get("/api/export", params={"format": "csv"})
    assert csv_resp.status_code == 200
    assert csv_resp.content.startswith(b"\xef\xbb\xbf")
    assert "星巴克发票.txt" in csv_resp.content.decode("utf-8-sig")

    # Local directory browser
    fs = client.get("/api/fs/list", params={"path": str(tmp_path)}).json()
    assert any(d["name"] == "inbox" for d in fs["dirs"])


def test_v2_taxonomy_presets_and_disk_audit(tmp_path: Path) -> None:
    src = tmp_path / "workspace"
    (src / "docs").mkdir(parents=True)
    (src / "photos").mkdir(parents=True)
    (src / "code_proj" / ".git").mkdir(parents=True)
    (src / "code_proj" / "main.py").write_text("print('hi')", encoding="utf-8")
    (src / "docs" / "invoice_a.txt").write_text("invoice payload 1234", encoding="utf-8")
    (src / "docs" / "invoice_b.txt").write_text("invoice payload 1234", encoding="utf-8")
    (src / "photos" / "shot.jpg").write_bytes(b"\xff\xd8\xff" + b"0" * 512)

    # Nest data_dir inside src to ensure /api/audit/disk excludes data_dir
    data_dir = src / ".zhengli_internal"
    app = create_app(data_dir=data_dir, auto_start_watcher=False)
    client = TestClient(app)

    # Health exposes local_ocr capability
    health = client.get("/api/health").json()
    assert "local_ocr" in health["capabilities"]
    assert "available" in health["capabilities"]["local_ocr"]

    # List taxonomy presets
    presets_resp = client.get("/api/taxonomy/presets")
    assert presets_resp.status_code == 200
    presets = presets_resp.json()
    preset_ids = {p["id"] for p in presets}
    assert {"para_jd", "asset_library", "johnny_decimal", "general"}.issubset(preset_ids)

    # Apply preset & verify unknown preset fails cleanly
    applied = client.post("/api/taxonomy/preset/para_jd")
    assert applied.status_code == 200
    assert applied.json()["preset"] == "para_jd"
    assert client.post("/api/taxonomy/preset/nonexistent_preset").status_code == 400

    # Disk audit: missing directory -> 400
    assert client.post("/api/audit/disk", json={"source_dir": str(tmp_path / "does_not_exist")}).status_code == 400

    # Disk audit: valid directory excludes .zhengli_internal and skips .git project
    audit_resp = client.post("/api/audit/disk", json={"source_dir": str(src), "recursive": True})
    assert audit_resp.status_code == 200
    audit = audit_resp.json()
    assert audit["total_files"] == 3
    assert audit["total_bytes"] > 0
    assert audit["exact_size_dup_groups"] >= 1
    assert any(p["marker"] == ".git" for p in audit["skipped_projects"])
    assert len(audit["by_kind"]) >= 1
    assert len(audit["by_ext"]) >= 1
    assert len(audit["top_folders"]) >= 1
    assert len(audit["largest_files"]) >= 1

    # Non-recursive audit sees 0 files at root (all files are in subdirs)
    nonrec = client.post("/api/audit/disk", json={"source_dir": str(src), "recursive": False}).json()
    assert nonrec["total_files"] == 0


def test_v2_plan_tree_and_folder_actions(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path / "data", auto_start_watcher=False)
    client = TestClient(app)

    src = tmp_path / "inbox"
    (src / "a").mkdir(parents=True)
    (src / "b").mkdir(parents=True)
    (src / "a" / "dup_name.txt").write_text("alpha report", encoding="utf-8")
    (src / "b" / "dup_name.txt").write_text("beta report longer", encoding="utf-8")
    (src / "notes.md").write_text("# Design Notes\nArchitecture summary", encoding="utf-8")

    out_dir = tmp_path / "organized"
    job = app.state.engine.start_scan_job(str(src), dest_root=str(out_dir), use_ai=False, sync=True)
    assert job["status"] == "completed"
    assert job["total_files"] == 3

    tree_resp = client.get("/api/plan/tree", params={"job_id": job["id"]})
    assert tree_resp.status_code == 200
    tree_data = tree_resp.json()
    assert tree_data["total_files"] == 3
    assert tree_data["collision_count"] >= 2
    assert "tree" in tree_data and tree_data["tree"]["file_count"] == 3

    all_ids = tree_data["tree"]["item_ids"]
    assert len(all_ids) == 3

    # Approve via plan tree action
    r_app = client.post("/api/plan/tree/action", json={"item_ids": all_ids[:2], "action": "approve"})
    assert r_app.status_code == 200
    assert r_app.json()["updated"] == 2
    assert r_app.json()["action"] == "approve"
    assert client.get(f"/api/items/{all_ids[0]}").json()["status"] == "approved"

    # Skip via plan tree action
    r_skip = client.post("/api/plan/tree/action", json={"item_ids": [all_ids[2]], "action": "skip"})
    assert r_skip.status_code == 200
    assert r_skip.json()["updated"] == 1
    assert client.get(f"/api/items/{all_ids[2]}").json()["status"] == "skipped"

    # Needs review resets status
    r_rev = client.post("/api/plan/tree/action", json={"item_ids": [all_ids[2]], "action": "needs_review"})
    assert r_rev.status_code == 200
    assert client.get(f"/api/items/{all_ids[2]}").json()["status"] == "needs_review"

    # Reassign without category_id -> 400
    assert client.post("/api/plan/tree/action", json={"item_ids": [all_ids[0]], "action": "reassign"}).status_code == 400

    # Reassign updates category, classified_by, and recomputes destination_path
    r_re = client.post(
        "/api/plan/tree/action",
        json={
            "item_ids": [all_ids[0]],
            "action": "reassign",
            "category_id": "documents",
            "subcategory_id": "finance_invoices",
        },
    )
    assert r_re.status_code == 200
    assert r_re.json()["updated"] == 1
    reassigned = client.get(f"/api/items/{all_ids[0]}").json()
    assert reassigned["category_id"] == "documents"
    assert reassigned["subcategory_id"] == "finance_invoices"
    assert reassigned["classified_by"] == "manual"
    assert "财务发票" in reassigned["destination_path"]

    # Preset change recomputes pending destinations in bulk cleanly
    r_preset = client.post("/api/taxonomy/preset/para_jd")
    assert r_preset.status_code == 200
    reassigned_after = client.get(f"/api/items/{all_ids[0]}").json()
    assert reassigned_after["destination_path"] != ""


def test_v2_rules_crud_simulate_export_import_and_packs(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path / "data", auto_start_watcher=False)
    client = TestClient(app)

    src = tmp_path / "files"
    src.mkdir()
    (src / "2026_ACME_invoice.txt").write_text("ACME Corp Invoice Total 500", encoding="utf-8")
    (src / "draft_temp.tmp").write_bytes(b"temp")
    (src / "banner.png").write_bytes(b"not_an_image")

    job = app.state.engine.start_scan_job(
        str(src), dest_root=str(tmp_path / "out"), use_ai=False, sync=True
    )
    assert job["status"] == "completed"

    # Create v2 rule with nested spec, actions, stop_on_match, conflict_policy
    v2_payload = {
        "name": "ACME Invoice Capture",
        "priority": 10,
        "category_id": "documents",
        "subcategory_id": "finance_invoices",
        "spec": {
            "when": {
                "op": "all",
                "conditions": [
                    {"field": "ext", "op": "eq", "value": ".txt"},
                    {"field": "name", "op": "regex", "value": r"(?P<year>\d{4})_(?P<vendor>[A-Z]+)_invoice"},
                ],
            }
        },
        "actions": {
            "add_tags": ["acme", "billing"],
            "dest_template": "{Category}/{Subcategory}/{Regex.vendor}",
            "action_mode": "move",
        },
        "stop_on_match": False,
        "conflict_policy": "keep_newer",
    }
    created_resp = client.post("/api/rules", json=v2_payload)
    assert created_resp.status_code == 200
    created = created_resp.json()
    assert created["stop_on_match"] is False
    assert created["conflict_policy"] == "keep_newer"
    assert created["spec"]["when"]["op"] == "all"
    assert created["actions"]["add_tags"] == ["acme", "billing"]

    # Invalid conflict_policy rejected on create (422) and patch (400)
    assert client.post("/api/rules", json={**v2_payload, "name": "Bad", "conflict_policy": "nuke"}).status_code == 422
    assert client.patch(f"/api/rules/{created['id']}", json={"conflict_policy": "nuke"}).status_code == 400

    # Patch v2 fields cleanly
    patched = client.patch(
        f"/api/rules/{created['id']}",
        json={"stop_on_match": True, "conflict_policy": "skip", "actions": {"add_tags": ["acme-v2"]}},
    )
    assert patched.status_code == 200
    assert patched.json()["stop_on_match"] is True
    assert patched.json()["conflict_policy"] == "skip"
    assert patched.json()["actions"]["add_tags"] == ["acme-v2"]

    # Non-categorizing v2 skip rule works with empty category/subcategory
    skip_rule = client.post(
        "/api/rules",
        json={
            "name": "Skip Temp Files",
            "priority": 5,
            "spec": {"when": {"op": "any", "conditions": [{"field": "ext", "op": "in", "value": [".tmp"]}]}},
            "actions": {"action_mode": "skip"},
        },
    )
    assert skip_rule.status_code == 200
    assert skip_rule.json()["actions"]["action_mode"] == "skip"

    # Simulate single rule
    sim_single = client.post("/api/rules/simulate", json={"rule": v2_payload, "limit": 50})
    assert sim_single.status_code == 200
    sim_data = sim_single.json()
    assert sim_data["total_tested"] >= 1
    assert sim_data["matched_count"] == 1
    assert sim_data["matches"][0]["captures"].get("vendor") == "ACME"
    assert "ACME" in sim_data["matches"][0]["destination_path"]

    # Simulate all active DB rules
    sim_all = client.post("/api/rules/simulate", json={"use_all_rules": True, "limit": 50})
    assert sim_all.status_code == 200
    assert sim_all.json()["matched_count"] >= 1

    # Simulate with neither rule nor use_all_rules -> 400
    assert client.post("/api/rules/simulate", json={"use_all_rules": False}).status_code == 400

    # Export YAML & JSON
    exp_yaml = client.get("/api/rules/export", params={"format": "yaml"})
    assert exp_yaml.status_code == 200
    yaml_body = exp_yaml.json()
    assert yaml_body["format"] == "yaml"
    assert yaml_body["count"] == 2
    assert "ACME Invoice Capture" in yaml_body["content"]

    exp_json = client.get("/api/rules/export", params={"format": "json"})
    assert exp_json.status_code == 200
    json_body = exp_json.json()
    assert json_body["format"] == "json"
    assert json_body["count"] == 2

    # Import duplicate without replace -> skipped
    imp_dup = client.post(
        "/api/rules/import",
        json={"content": yaml_body["content"], "format": "yaml", "replace": False},
    )
    assert imp_dup.status_code == 200
    assert imp_dup.json() == {"imported": 0, "skipped": 2}

    # Invalid import with replace=True returns 400 and preserves existing rules!
    imp_bad = client.post(
        "/api/rules/import",
        json={"content": ":::not valid yaml: [{{{", "format": "yaml", "replace": True},
    )
    assert imp_bad.status_code == 400
    assert len(client.get("/api/rules").json()) == 2

    # Valid replace import from JSON with format='auto' preserves v2 fields
    imp_rep = client.post(
        "/api/rules/import",
        json={"content": json_body["content"], "format": "auto", "replace": True},
    )
    assert imp_rep.status_code == 200
    assert imp_rep.json() == {"imported": 2, "skipped": 0}
    reloaded = {r["name"]: r for r in client.get("/api/rules").json()}
    assert reloaded["ACME Invoice Capture"]["conflict_policy"] == "skip"
    assert reloaded["ACME Invoice Capture"]["actions"]["add_tags"] == ["acme-v2"]

    # Starter rule packs
    packs_resp = client.get("/api/rules/packs")
    assert packs_resp.status_code == 200
    pack_ids = {p["id"] for p in packs_resp.json()}
    assert {"systematic_disk", "creative_assets", "documents_ocr", "downloads_cleanup"}.issubset(pack_ids)

    seed1 = client.post("/api/rules/seed-pack/systematic_disk")
    assert seed1.status_code == 200
    assert seed1.json()["pack_id"] == "systematic_disk"
    assert seed1.json()["created"] > 0

    # Second seed deduplicates by name
    seed2 = client.post("/api/rules/seed-pack/systematic_disk")
    assert seed2.status_code == 200
    assert seed2.json()["created"] == 0

    # Unknown pack returns 400
    assert client.post("/api/rules/seed-pack/does_not_exist").status_code == 400
