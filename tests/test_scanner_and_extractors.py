"""Tests for recursive project-safe scanner, sidecar pairing, and multimodal extractors."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
import zipfile
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from zhengli.config import AppSettings
from zhengli.extractors.fast_ocr import get_local_ocr_status, normalize_ocr_text, run_local_ocr
from zhengli.extractors.pipeline import check_extractor_capabilities, extract_unit
from zhengli.scanner.walker import audit_directory, scan_directory


def _make_image(path: Path, color: tuple[int, int, int], size: tuple[int, int] = (320, 240)) -> None:
    img = Image.new("RGB", size, color)
    draw = ImageDraw.Draw(img)
    draw.rectangle([20, 20, size[0] - 20, size[1] - 20], outline=(255, 255, 255), width=6)
    draw.line([0, 0, size[0], size[1]], fill=(30, 30, 30), width=4)
    img.save(path)


def test_scanner_protects_projects_and_pairs_sidecars(tmp_path: Path) -> None:
    src = tmp_path / "messy"
    src.mkdir()

    # Protected git repo & Premiere project
    repo = src / "my_app"
    (repo / ".git").mkdir(parents=True)
    (repo / "main.py").write_text("print('hi')", encoding="utf-8")

    pr_proj = src / "edit_session"
    pr_proj.mkdir()
    (pr_proj / "wedding.prproj").write_bytes(b"fake")
    (pr_proj / "clip.mp4").write_bytes(b"fake")

    # Ignored temp download
    (src / "movie.mp4.crdownload").write_bytes(b"partial")
    (src / "~$draft.docx").write_bytes(b"lock")

    # Paired RAW + JPG + double-extension XMP
    cam = src / "camera"
    cam.mkdir()
    (cam / "IMG_1001.CR3").write_bytes(b"rawbytes")
    _make_image(cam / "IMG_1001.JPG", (80, 120, 200))
    (cam / "IMG_1001.CR3.xmp").write_text("<xmp/>", encoding="utf-8")

    # Paired video + language subtitle
    (cam / "lecture.mp4").write_bytes(b"videobytes")
    (cam / "lecture.zh.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\n你好\n", encoding="utf-8")

    # Apple Live Photo (HEIC + small MOV)
    (cam / "IMG_2002.HEIC").write_bytes(b"heic")
    (cam / "IMG_2002.MOV").write_bytes(b"smallmov")

    # Standalone photo + loose script
    _make_image(src / "cat.png", (210, 150, 90))
    (src / "helper.py").write_text("x = 1\n", encoding="utf-8")

    settings = AppSettings(project_policy="skip")
    res = scan_directory(src, settings, recursive=True)

    assert len(res.skipped_projects) == 2
    by_name = {u.original_name: u for u in res.units}
    assert "main.py" not in by_name
    assert "wedding.prproj" not in by_name
    assert "movie.mp4.crdownload" not in by_name
    assert "~$draft.docx" not in by_name

    assert "IMG_1001.CR3" in by_name
    assert len(by_name["IMG_1001.CR3"].sidecars) == 2
    assert "IMG_1001.JPG" not in by_name

    assert "lecture.mp4" in by_name
    assert any(s.endswith("lecture.zh.srt") for s in by_name["lecture.mp4"].sidecars)

    assert "IMG_2002.HEIC" in by_name
    assert any(s.endswith("IMG_2002.MOV") for s in by_name["IMG_2002.HEIC"].sidecars)

    # Atomic move_whole policy returns project dirs as single units
    settings_whole = AppSettings(project_policy="move_whole")
    res_whole = scan_directory(src, settings_whole, recursive=True)
    proj_units = [u for u in res_whole.units if u.is_project_dir]
    assert {u.original_name for u in proj_units} == {"my_app", "edit_session"}


def test_extractors_photo_svg_zip_gb18030_and_video(tmp_path: Path) -> None:
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir()
    src = tmp_path / "samples"
    src.mkdir()
    settings = AppSettings()

    # 1. Photo
    img_path = src / "sunset.jpg"
    _make_image(img_path, (230, 110, 60), size=(640, 480))

    # 2. SVG
    svg_path = src / "logo.svg"
    svg_path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="128" height="128">'
        '<rect width="128" height="128" rx="16" fill="#2563eb"/>'
        '<circle cx="64" cy="64" r="36" fill="#ffffff"/></svg>',
        encoding="utf-8",
    )

    # 3. ZIP archive (must NOT extract to disk)
    zip_path = src / "font_pack.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("Inter-Regular.ttf", b"fontdata1")
        zf.writestr("Inter-Bold.ttf", b"fontdata2")
        zf.writestr("README.txt", "Font license")

    # 4. GB18030 Chinese text file
    txt_path = src / "notes_cn.txt"
    txt_path.write_bytes("项目周报：完成本地多模态文件整理工具测试。".encode("gb18030"))

    # 5. Real synthetic video via ffmpeg (if installed)
    vid_path = src / "demo.mp4"
    has_ffmpeg = bool(shutil.which("ffmpeg"))
    if has_ffmpeg:
        subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc=duration=2:size=320x240:rate=10",
                "-pix_fmt",
                "yuv420p",
                "-y",
                str(vid_path),
            ],
            check=True,
            timeout=20,
        )

    scan = scan_directory(src, settings, recursive=False)
    units = {u.original_name: u for u in scan.units}

    ex_img = extract_unit(units["sunset.jpg"], settings, thumbs)
    assert ex_img.width == 640 and ex_img.height == 480
    assert ex_img.phash and ex_img.dhash
    assert len(ex_img.vlm_images_b64) == 1
    assert (thumbs / ex_img.thumb_relpath).exists()

    ex_svg = extract_unit(units["logo.svg"], settings, thumbs)
    assert ex_svg.doc_snippet.startswith("<svg")
    assert len(ex_svg.vlm_images_b64) == 1

    ex_zip = extract_unit(units["font_pack.zip"], settings, thumbs)
    assert ex_zip.metadata["member_count"] == 3
    assert ".ttf" in ex_zip.doc_snippet
    assert not (src / "Inter-Regular.ttf").exists()

    ex_txt = extract_unit(units["notes_cn.txt"], settings, thumbs)
    assert "本地多模态文件整理工具" in ex_txt.doc_snippet

    if has_ffmpeg:
        ex_vid = extract_unit(units["demo.mp4"], settings, thumbs)
        assert ex_vid.width == 320 and ex_vid.height == 240
        assert ex_vid.duration_sec is not None and ex_vid.duration_sec >= 1.5
        assert len(ex_vid.vlm_images_b64) == 1
        assert ex_vid.metadata.get("video_extract_mode") == "single_pass"
        assert (thumbs / ex_vid.thumb_relpath).exists()

        # skip_vlm_encode skips JPEG-b64 while preserving thumbnail & pHash
        ex_vid_skip = extract_unit(units["demo.mp4"], settings, thumbs, skip_vlm_encode=True)
        assert ex_vid_skip.vlm_images_b64 == []
        assert ex_vid_skip.phash and (thumbs / ex_vid_skip.thumb_relpath).exists()


def test_audit_directory_metrics_stale_dups_and_projects(tmp_path: Path) -> None:
    root = tmp_path / "disk_root"
    root.mkdir()
    (root / "loose.txt").write_bytes(b"a" * 500)

    # Protected git project must be skipped from loose counts
    repo = root / "my_repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "big_inside_repo.bin").write_bytes(b"z" * 10000)

    # Ignored temp download
    (root / "temp.crdownload").write_bytes(b"t" * 2000)

    # Exact-size duplicate pair (2 x 4096 bytes -> 1 dup group, 4096 potential dup bytes)
    docs = root / "Docs"
    docs.mkdir()
    (docs / "dup_a.pdf").write_bytes(b"x" * 4096)
    (docs / "dup_b.pdf").write_bytes(b"y" * 4096)

    # Stale >90d large file
    media = root / "Media"
    media.mkdir()
    stale = media / "old_clip.mp4"
    stale.write_bytes(b"v" * 20000)
    old_ts = time.time() - 120 * 86400
    os.utime(stale, (old_ts, old_ts))

    # Excluded subtree
    excluded_dir = root / "_Excluded"
    excluded_dir.mkdir()
    (excluded_dir / "ignored.zip").write_bytes(b"q" * 9999)

    report = audit_directory(root, AppSettings(), recursive=True, exclude_roots=[excluded_dir])
    assert report["total_files"] == 4
    assert report["total_bytes"] == 500 + 4096 + 4096 + 20000
    assert report["exact_size_dup_groups"] == 1
    assert report["potential_dup_bytes"] == 4096
    assert report["stale_90d_files"] == 1
    assert report["stale_90d_bytes"] == 20000
    assert len(report["skipped_projects"]) == 1
    assert report["skipped_projects"][0]["marker"] == ".git"
    assert report["largest_files"][0]["name"] == "old_clip.mp4"
    assert report["top_folders"][0]["name"] == "Media"
    assert {b["bucket"] for b in report["by_age"]} == {"<7d", "7-30d", "30-90d", "90-365d", ">365d"}
    assert report["elapsed_ms"] >= 0

    with pytest.raises(FileNotFoundError):
        audit_directory(tmp_path / "does_not_exist", AppSettings())


def test_fast_ocr_normalization_capabilities_and_skip_vlm_encode(tmp_path: Path) -> None:
    # CJK inter-glyph spacing & fullwidth digit/punctuation normalization
    norm = normalize_ocr_text("电 子 发 票\n合 计 金 额 ： １２８ · ５０ 元\n日 期 ： 2026 一 03 一 15")
    assert "电子发票" in norm
    assert "128.50" in norm
    assert "2026-03-15" in norm

    ocr_status = get_local_ocr_status()
    caps = check_extractor_capabilities()
    assert caps["local_ocr"] == ocr_status
    assert set(ocr_status.keys()) == {"available", "backend", "languages"}

    # Build a crisp invoice screenshot PNG and verify skip_vlm_encode + local OCR extraction
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir()
    src = tmp_path / "ocr_samples"
    src.mkdir()
    inv_path = src / "invoice_receipt_2026.png"
    img = Image.new("RGB", (900, 420), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    font = None
    for fp in ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf", "C:/Windows/Fonts/arial.ttf"):
        if Path(fp).exists():
            font = ImageFont.truetype(fp, 34)
            break
    draw.text((40, 40), "增值税电子普通发票", fill=(0, 0, 0), font=font)
    draw.text((40, 120), "购买方：星辰科技有限公司", fill=(0, 0, 0), font=font)
    draw.text((40, 200), "金额 128.50 元  2026-03-15", fill=(0, 0, 0), font=font)
    img.save(inv_path, format="PNG")

    scan = scan_directory(src, AppSettings(), recursive=False)
    unit = scan.units[0]

    ex_skip = extract_unit(unit, AppSettings(enable_local_ocr=True), thumbs, skip_vlm_encode=True)
    assert ex_skip.vlm_images_b64 == []
    assert ex_skip.phash and (thumbs / ex_skip.thumb_relpath).exists()
    if ocr_status["available"]:
        direct = run_local_ocr(inv_path)
        assert direct and ("发票" in direct or "2026" in direct or "128" in direct)
        assert ex_skip.ocr_text

