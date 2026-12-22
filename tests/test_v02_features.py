"""Tests covering v0.2 features: Office/scanned-PDF extractors, recovery, watcher sidecars, reclassify, rules apply, batch quarantine, preview, collision, and maintenance."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import patch

import docx
import openpyxl
import pptx
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from zhengli.ai.prompts import ClassificationOutput
from zhengli.config import AppSettings, ConfigStore
from zhengli.db.database import Database
from zhengli.engine import EventBus, ZhengliEngine
from zhengli.extractors.pipeline import extract_unit
from zhengli.main import create_app
from zhengli.scanner.walker import resolve_unit_with_sidecars, scan_directory


def _save_jpeg(path: Path, color: tuple[int, int, int], size: tuple[int, int] = (320, 240)) -> None:
    img = Image.new("RGB", size, color)
    draw = ImageDraw.Draw(img)
    draw.rectangle([16, 16, size[0] - 16, size[1] - 16], outline=(255, 255, 255), width=4)
    img.save(path, format="JPEG", quality=90)


def test_office_and_scanned_pdf_extractors(tmp_path: Path) -> None:
    src = tmp_path / "docs"
    thumbs = tmp_path / "thumbs"
    src.mkdir()
    thumbs.mkdir()
    settings = AppSettings()

    # DOCX
    d = docx.Document()
    d.core_properties.title = "年度汇报"
    d.add_paragraph("2026 年 Q4 本地文件整理系统交付总结。")
    tbl = d.add_table(rows=1, cols=2)
    tbl.cell(0, 0).text = "模块"
    tbl.cell(0, 1).text = "状态"
    d.save(str(src / "summary.docx"))

    # XLSX
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "预算表"
    ws.append(["项目", "金额"])
    ws.append(["显卡", 5999])
    wb.save(str(src / "budget.xlsx"))

    # PPTX
    prs = pptx.Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "产品架构演示"
    slide.placeholders[1].text = "严格离线多模态分类"
    prs.save(str(src / "deck.pptx"))

    # Image-only (scanned) PDF created via Pillow
    scan_img = Image.new("RGB", (600, 400), (250, 250, 245))
    draw = ImageDraw.Draw(scan_img)
    draw.rectangle([40, 40, 560, 360], outline=(30, 60, 120), width=6)
    scan_img.save(str(src / "scanned_invoice.pdf"), format="PDF")

    scan = scan_directory(src, settings, recursive=False)
    units = {u.original_name: u for u in scan.units}

    ex_docx = extract_unit(units["summary.docx"], settings, thumbs)
    assert "本地文件整理系统交付总结" in ex_docx.doc_snippet
    assert ex_docx.metadata.get("title") == "年度汇报"

    ex_xlsx = extract_unit(units["budget.xlsx"], settings, thumbs)
    assert "预算表" in ex_xlsx.doc_snippet and "5999" in ex_xlsx.doc_snippet

    ex_pptx = extract_unit(units["deck.pptx"], settings, thumbs)
    assert "产品架构演示" in ex_pptx.doc_snippet

    ex_pdf = extract_unit(units["scanned_invoice.pdf"], settings, thumbs)
    assert ex_pdf.metadata.get("is_scanned_pdf") is True
    assert len(ex_pdf.vlm_images_b64) == 1
    assert (thumbs / ex_pdf.thumb_relpath).exists()


def test_db_migration_and_interrupted_job_recovery(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    # Simulate an older v0.1 jobs table missing skipped_projects_json
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE jobs (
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
            failed_files INTEGER NOT NULL DEFAULT 0,
            current_file TEXT NOT NULL DEFAULT '',
            error_message TEXT NOT NULL DEFAULT '',
            started_at TEXT,
            finished_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        INSERT INTO jobs (id, source_dir, dest_root, status, current_file, created_at, updated_at)
        VALUES ('job_old_run', 'D:/a', 'D:/b', 'running', 'big.mp4', '2026-01-01', '2026-01-01'),
               ('job_old_done', 'D:/a', 'D:/b', 'completed', '', '2026-01-01', '2026-01-01')
        """
    )
    conn.commit()
    conn.close()

    db = Database(db_path)
    recovered = db.recover_interrupted_jobs()
    assert recovered == 1

    j_run = db.get_job("job_old_run")
    j_done = db.get_job("job_old_done")
    assert j_run is not None and j_run["status"] == "paused"
    assert j_run["skipped_project_list"] == []
    assert j_done is not None and j_done["status"] == "completed"


def test_watcher_pairs_sibling_sidecars_and_promotes_sidecar_event(tmp_path: Path) -> None:
    store = ConfigStore(tmp_path / "data")
    db = Database(store.db_path)
    engine = ZhengliEngine(store, db, EventBus())

    inbox = tmp_path / "inbox"
    inbox.mkdir()
    dest = tmp_path / "lib"

    raw_f = inbox / "IMG_777.CR3"
    jpg_f = inbox / "IMG_777.JPG"
    xmp_f = inbox / "IMG_777.xmp"
    raw_f.write_bytes(b"RAWBYTES")
    _save_jpeg(jpg_f, (90, 140, 210))
    xmp_f.write_text("<xmp/>", encoding="utf-8")

    # Even when event arrives for the .xmp sidecar, it resolves to primary IMG_777.CR3
    resolved = resolve_unit_with_sidecars(xmp_f, store.load_settings().ignore_file_globs)
    assert resolved is not None
    assert resolved.original_name == "IMG_777.CR3"
    assert len(resolved.sidecars) == 2

    db.create_rule(
        {
            "name": "RAW Travel",
            "priority": 1,
            "ext_pattern": ".cr3",
            "category_id": "photos",
            "subcategory_id": "travel_landscapes",
        }
    )
    wf = db.upsert_watched_folder(
        {
            "source_dir": str(inbox),
            "dest_root": str(dest),
            "auto_move": True,
            "use_ai": False,
        }
    )

    moved_item = engine.process_watched_file(xmp_f, wf)
    assert moved_item is not None and moved_item["status"] == "executed"
    assert not raw_f.exists() and not jpg_f.exists() and not xmp_f.exists()
    dst_primary = Path(moved_item["current_path"])
    assert dst_primary.exists()
    assert (dst_primary.parent / "IMG_777.JPG").exists()
    assert (dst_primary.parent / "IMG_777.xmp").exists()


def test_v02_api_reclassify_rules_apply_batch_quarantine_preview_collision_maintenance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ZHENGLI_QUARANTINE_DIR", str(tmp_path / "quarantine"))
    app = create_app(data_dir=tmp_path / "data", auto_start_watcher=False)
    client = TestClient(app)

    src = tmp_path / "messy"
    (src / "a").mkdir(parents=True)
    (src / "b").mkdir(parents=True)
    (src / "proj" / ".git").mkdir(parents=True)
    (src / "proj" / "secret.py").write_text("x=1", encoding="utf-8")

    # Two distinct files sharing the same filename -> destination collision preview!
    (src / "a" / "report.txt").write_text("report alpha", encoding="utf-8")
    (src / "b" / "report.txt").write_text("report beta different bytes", encoding="utf-8")

    # Two exact duplicates
    img1 = src / "photo1.jpg"
    img2 = src / "photo1_dup.jpg"
    _save_jpeg(img1, (200, 100, 60))
    img2.write_bytes(img1.read_bytes())

    # Run synchronous scan offline (use_ai=False -> fallback)
    job = app.state.engine.start_scan_job(
        str(src), dest_root=str(tmp_path / "out"), use_ai=False, sync=True
    )
    assert job["skipped_projects"] == 1
    assert len(job["skipped_project_list"]) == 1
    assert job["skipped_project_list"][0]["marker"] == ".git"

    # Collision flag set for both report.txt entries
    reports = client.get("/api/items", params={"q": "report.txt"}).json()["items"]
    assert len(reports) == 2
    assert all(r["collision"] is True for r in reports)

    # High-res preview returns valid JPEG bytes
    photo_item = client.get("/api/items", params={"q": "photo1.jpg"}).json()["items"][0]
    prev = client.get(f"/api/items/{photo_item['id']}/preview")
    assert prev.status_code == 200
    assert prev.content[:3] == b"\xff\xd8\xff"

    # Reclassify fallback photo with mocked VLM + record AI proposal, then merge proposal
    def fake_classify(self, unit, extracted, tax):
        return (
            ClassificationOutput(
                category_id="photos",
                subcategory_id="food",
                proposed_subcategory="下午茶",
                confidence=0.96,
                caption="橙色甜点与咖啡",
                ocr_text="CAFE MENU",
                tags=["美食", "咖啡"],
            ),
            "mock-qwen-vl",
            "vlm",
        )

    with (
        patch("zhengli.ai.client.LocalAIClient.health_check", return_value={"reachable": True}),
        patch("zhengli.ai.client.LocalAIClient.classify", new=fake_classify),
    ):
        rc = client.post(
            "/api/items/reclassify",
            json={"item_ids": [photo_item["id"]], "use_ai": True, "skip_rules": True},
        ).json()
    assert rc["ai_reachable"] is True and rc["updated"] == 1
    assert rc["items"][0]["classified_by"] == "vlm"
    assert rc["items"][0]["ocr_text"] == "CAFE MENU"

    # Merge AI proposal into existing 'food' subcategory without creating a new subcategory
    props = client.get("/api/proposals").json()
    assert len(props) == 1
    merged = client.post(
        f"/api/proposals/{props[0]['id']}/approve",
        json={"merge_into_sub_id": "food"},
    ).json()
    assert merged["proposal"]["status"] == "merged"
    assert merged["reassigned_items"] == 1

    # Add deterministic rule AFTER scan and apply immediately to pending queue
    # First mark one report.txt as manual to verify manual items are untouched
    client.patch(
        f"/api/items/{reports[0]['id']}",
        json={"category_id": "documents", "subcategory_id": "contracts"},
    )
    client.post(
        "/api/rules",
        json={
            "name": "Txt reports -> study_notes",
            "priority": 10,
            "ext_pattern": ".txt",
            "category_id": "documents",
            "subcategory_id": "study_notes",
        },
    )
    applied = client.post("/api/rules/apply").json()
    assert applied["matched"] == 1  # only the non-manual report.txt updated!

    # One-click approve high confidence approves photo1 (0.96) + rule-matched report (1.0)
    app_res = client.post("/api/items/approve-high-conf", json={"min_confidence": 0.85}).json()
    assert app_res["approved"] == 2

    # Batch quarantine all exact duplicates -> single undoable batch
    q_res = client.post("/api/duplicates/quarantine-all-exact").json()
    assert q_res["succeeded"] == 1 and q_res["batch_id"]
    assert not (img1.exists() and img2.exists())
    assert img1.exists() or img2.exists()

    # Undo batch quarantine restores duplicate back
    undo_q = client.post(f"/api/batches/{q_res['batch_id']}/undo").json()
    assert undo_q["reverted"] == 1
    assert img1.exists() and img2.exists()

    # Maintenance prunes orphan thumbnail while preserving active ones
    orphan = app.state.config_store.thumbs_dir / "zz" / "orphan_test.jpg"
    orphan.parent.mkdir(parents=True, exist_ok=True)
    orphan.write_bytes(b"fakejpg" * 100)
    maint = client.post("/api/maintenance/cleanup").json()
    assert maint["orphan_thumbs_removed"] == 1
    assert not orphan.exists()


def test_strata_migration_and_start_endpoint_guards(tmp_path: Path) -> None:
    # Legacy v0.2 Ollama settings.json auto-migrates smoothly to Strata (127.0.0.1:8080/v1)
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    (data_dir / "settings.json").write_text(
        '{"ai_provider": "ollama", "ai_base_url": "http://127.0.0.1:11434", "ai_model": "qwen3-vl:8b", "ai_keep_alive": "10m"}',
        encoding="utf-8",
    )

    app = create_app(data_dir=data_dir, auto_start_watcher=False)
    client = TestClient(app)
    base = client.get("/api/settings").json()
    assert base["ai_provider"] == "strata"
    assert base["ai_base_url"] == "http://127.0.0.1:8080/v1"
    assert base["ai_model"] == "Qwen4-35B-A3B"
    assert base["ai_thinking"] is False

    # Rejects non-strata provider
    r_bad_prov = client.post(
        "/api/ai/start-strata",
        json={**base, "ai_provider": "openai_compat", "ai_base_url": "http://127.0.0.1:1234/v1"},
    )
    assert r_bad_prov.status_code == 400

    # Rejects non-loopback LAN IP even if allow_lan=True (never spawn local daemon for remote host)
    r_bad_lan = client.post(
        "/api/ai/start-strata",
        json={**base, "ai_provider": "strata", "ai_base_url": "http://192.168.1.50:8080/v1", "ai_allow_lan": True},
    )
    assert r_bad_lan.status_code == 400

    # Short-circuits cleanly when already running
    with patch(
        "zhengli.ai.client.LocalAIClient.health_check",
        return_value={"reachable": True, "models": ["Qwen3.6-35B-A3B"], "vision_enabled": True},
    ):
        r_ok = client.post("/api/ai/start-strata", json=base).json()
    assert r_ok["ok"] is True and r_ok["already_running"] is True and r_ok["started"] is False

    # Refuses unprompted 22.9 GB download when no local profile exists yet
    with (
        patch("zhengli.ai.client.LocalAIClient.health_check", return_value={"reachable": False, "models": [], "error": "refused"}),
        patch("zhengli.ai.client.find_strata_executable", return_value="C:/Strata/strata.cmd"),
        patch("zhengli.ai.client.list_strata_profiles", return_value=[]),
    ):
        r_nomodel = client.post("/api/ai/start-strata", json=base).json()
    assert r_nomodel["ok"] is False and r_nomodel["needs_model_install"] is True
    assert "strata launch" in r_nomodel["install_command"]

    # Launches headless `strata serve --profile ... --offline` detached when profile exists
    health_seq = [
        {"reachable": False, "models": [], "error": "refused"},
        {"reachable": True, "models": ["Qwen3.6-35B-A3B"], "vision_enabled": True, "error": ""},
    ]

    class _DummyProc:
        pid = 51515
        returncode = None

        def poll(self):
            return None

    with (
        patch("zhengli.ai.client.LocalAIClient.health_check", side_effect=health_seq),
        patch("zhengli.ai.client.find_strata_executable", return_value="C:/Strata/strata.exe"),
        patch(
            "zhengli.ai.client.list_strata_profiles",
            return_value=[{"name": "Qwen3.6-35B-A3B", "path": "C:/Strata/install/strata-q36.json"}],
        ),
        patch("zhengli.ai.client.subprocess.Popen", return_value=_DummyProc()) as mock_popen,
        patch("zhengli.ai.client.time.sleep", return_value=None),
    ):
        r_start = client.post("/api/ai/start-strata", json=base).json()
    assert r_start["ok"] is True and r_start["started"] is True and r_start["pid"] == 51515
    argv = mock_popen.call_args[0][0]
    assert argv[:4] == ["C:/Strata/strata.exe", "serve", "--profile", "C:/Strata/install/strata-q36.json"]
    assert "--offline" in argv

    # Inventory endpoint works
    inv = client.get("/api/ai/strata/info").json()
    assert "install_command" in inv and "recommended_models" in inv
