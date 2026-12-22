# Zhengli (整理) — Design Specification

Agreed design specification for an offline, local-LLM-powered file organization and image content classification tool targeting `d:\zhengli`.

> [!NOTE]
> **Detected Host Environment**: Windows · NVIDIA GeForce RTX 3080 (**10 GB VRAM**) · 32 GB RAM · Pre-installed tooling: `python`, `uv`, `node`, `cargo`, `ollama` (daemon currently stopped), `ffmpeg`.

---

## 1. Agreed Decisions Summary

| Area | Decision |
| :--- | :--- |
| **Workflow Mode** | Hybrid: manual batch scan with dry-run preview + optional background folder watcher |
| **Interface** | Local web app in browser + CLI (`typer`) + optional Windows system tray launcher (`pystray`) |
| **Language & i18n** | Bilingual **ZH/EN** content analysis & OCR; switchable UI and output folder/tag language (**default: `简体中文`**) |
| **Target Scale** | 5,000 – 50,000 files (tens/hundreds of GB); resumable jobs, incremental caching, thumbnail cache, GPU throttling |
| **File Scope** | Photos, videos, documents + archives/installers, audio, design/creative (`PSD/AI/SVG/fonts/LUTs/Blender`), RAW camera, e-books, code/scripts/data |
| **Nested Folders** | Recursive scan (plus per-source top-level option); automatic **atomic project-folder protection** & **paired sidecars** (`RAW+JPG+XMP`, `video+SRT`) |
| **Taxonomy** | **Hybrid**: editable preset category tree + deterministic override rules + AI-proposed subcategories (require user approval) + freeform tags |
| **Destination Layout** | Central library root (optional in-place per source) + Category-first with per-category path templates (date folders for media, flat/topic for static assets) |
| **Image Classification** | Rich everyday + creative preset buckets + caption + OCR + freeform tags (**face clustering deferred to v2**) |
| **File Renaming** | Preserve original names by default; optional reversible AI semantic rename toggle per category |
| **Local AI Runtime** | **Strict offline-only**; Ollama default + generic OpenAI-compatible local adapter (LM Studio, `llama.cpp`, vLLM) |
| **Image Pipeline** | **VLM-first**: deterministic EXIF/rule hints + single quantized 7B–8B local VLM (e.g., Qwen-VL 7B/8B-class) with structured JSON output |
| **Video & Audio** | Videos: `ffprobe` metadata + `ffmpeg` 4–6 keyframe contact sheet → VLM (1 pass/video). Audio: ID3/metadata + filename → LLM (**Whisper deferred to v2**) |
| **Deep Inspection** | Non-destructive: scanned PDFs (first 1–2 pages → VLM), RAW/PSD/AI/SVG previews → VLM, archive (`ZIP/7Z/RAR`) file-list peek (no auto-extract) |
| **Disk Actions & Undo** | **Move** by default (atomic same-drive; copy → checksum verify → delete cross-drive) + SQLite transaction log & 1-click Undo; optional **Copy** mode per job |
| **Watcher Policy** | Per-folder configurable: wait for write stability, auto-move above confidence threshold (e.g., `>= 0.85`) or rule match; hold uncertain items in Review Queue |
| **Duplicates & Collisions** | Detect **exact (`SHA-256`)** + **visually similar images (`dHash`/`pHash`)**; flag side-by-side in Review UI (Keep / `_Duplicates` / Recycle Bin); never auto-delete; numeric suffix on name collision |
| **Catalog & Search** | Full-text catalog (**SQLite FTS5** with CJK trigram support) across captions, OCR, tags, filenames, and doc snippets + virtualized thumbnail grid & facet filters |
| **Metadata Storage** | **SQLite only** — never alter original file bytes (preserves SHA-256 integrity); JSON/CSV metadata export |
| **Sensitive / Private** | Flag sensitive content (IDs, passports, bank cards, tax/medical docs, private media); **never auto-move**, hold in Review Queue, click-to-reveal blurred thumbnails, server bound strictly to `127.0.0.1` |
| **Tech Stack** | **Python** (`uv` + FastAPI + SQLite/WAL/FTS5 + `watchdog` + `typer` + `pystray` + `httpx`) + **React / TypeScript / Vite / Tailwind CSS** (served by FastAPI) |

---

## 2. System Architecture & Pipeline

```mermaid
flowchart TD
    A["Manual Scan / CLI / Folder Watcher"] --> B["Scanner & Guardrails"]
    B -->|"Skip or atomic unit"| P["Protected Project Folders (.git, package.json, .prproj, etc.)"]
    B -->|"Group sidecars"| G["File Unit (Primary + Paired Sidecars)"]
    G --> C["Incremental Cache Check (size, mtime, partial/full SHA-256)"]
    C -->|"Cache hit"| Q["Planner & Rule Engine"]
    C -->|"New or changed"| D["Extractor Pipeline (Non-destructive)"]
    D --> D1["Images / RAW / PSD / AI / SVG -> Downscaled JPEG + EXIF + pHash"]
    D --> D2["Videos -> ffprobe + ffmpeg Keyframe Contact Sheet"]
    D --> D3["Docs / Scanned PDF / EPUB / Code -> Text Sample or Page Images"]
    D --> D4["Audio / Archives / Installers -> Metadata Tags or File List Peek"]
    D1 & D2 & D3 & D4 --> E["Deterministic Rules Pre-check"]
    E -->|"Exact rule match"| Q
    E -->|"Needs semantic classification"| F["Local Model Queue (Pause/Resume + GPU Throttle)"]
    F -->|"Ollama / OpenAI-compat localhost"| V["7B-8B Quantized VLM (Structured JSON)"]
    V --> Q
    Q --> R["SQLite Catalog + FTS5 + Duplicate Detector"]
    R -->|"Batch OR low confidence OR sensitive"| UI["Review Queue (Approve / Edit / Quarantine / Recycle Bin)"]
    R -->|"Watcher high confidence + non-sensitive"| EX["Transactional Executor"]
    UI --> EX
    EX --> J["Undo Transaction Ledger (1-click Rollback)"]
```

---

## 3. Core Design Details

### 3.1 Supported Formats & Non-Destructive Extractors

| Type | Extensions | Inspection Strategy |
| :--- | :--- | :--- |
| **Photos** | `jpg`, `jpeg`, `png`, `webp`, `heic`, `heif`, `gif`, `bmp`, `tiff` | EXIF/dimensions + `dHash`/`pHash` + downscaled thumbnail (max `1024px`) → VLM |
| **RAW Camera** | `cr2`, `cr3`, `nef`, `arw`, `dng`, `orf`, `raf`, `rw2` | Extract embedded JPEG preview (`rawpy` / EXIF thumb fallback) → VLM |
| **Videos** | `mp4`, `mov`, `mkv`, `avi`, `webm`, `m4v`, `flv`, `wmv` | `ffprobe` metadata + `ffmpeg` 4–6 evenly sampled timestamped frames tiled into a single contact sheet → VLM |
| **Documents** | `pdf`, `docx`, `xlsx`, `pptx`, `txt`, `md`, `rtf`, `csv` | Text sample (first ~3–4k chars) + metadata → LLM. **Image-only / scanned PDFs**: render pages 1–2 via `pypdfium2` → VLM |
| **Design / Creative** | `psd`, `ai`, `svg`, `ttf`, `otf`, `woff2`, `cube`, `3dl`, `blend`, `fig` | `PSD` composite preview (`psd-tools`), `AI` PDF-compatible preview (`pypdfium2`), `SVG` raster preview (`resvg-py` or safe fallback) → VLM; fonts/LUTs/Blender via metadata & rules |
| **Audio** | `mp3`, `wav`, `flac`, `m4a`, `ogg`, `aac`, `opus` | Duration, bitrate, channels, ID3/Vorbis tags (`mutagen`) + filename → LLM |
| **Archives & Installers** | `zip`, `7z`, `rar`, `tar`, `gz`, `exe`, `msi`, `iso`, `dmg` | Peek at internal directory listing (`zipfile`, `py7zr`, `rarfile` using Windows `bsdtar`/`7z`/`UnRAR` if present) **without extracting**; skip encrypted listings gracefully |
| **E-books & Reading** | `epub`, `mobi`, `azw3`, `cbz`, `cbr` | Metadata + excerpt (`ebooklib`) or comic cover image → VLM/LLM |
| **Code & Data** | `py`, `js`, `ts`, `tsx`, `java`, `go`, `rs`, `cpp`, `sql`, `json`, `yaml`, `ipynb`, `sqlite` | Header/docstring sample + language/shebang metadata (loose files only; repos remain protected) |

### 3.2 Atomic Project & Sidecar Protection

- **Project folder markers** (configurable list): `.git`, `.hg`, `.svn`, `package.json`, `pyproject.toml`, `Cargo.toml`, `go.mod`, `*.sln`, `*.xcodeproj`, `*.prproj`, `*.aep`, `*.drp`, `*.unity`, `node_modules`, `.venv`, plus Steam/app directories and system paths (`Windows`, `Program Files`, `AppData`, `$RECYCLE.BIN`).
- **Behavior**: Detected project folders are never dismantled. Policy per source or marker: **skip in place** (default) or **move whole folder as one atomic unit**.
- **Sidecar pairing**: Same directory + shared stem groups move/rename together:
  - Camera pairs: `IMG_0001.CR3` + `IMG_0001.JPG` + `IMG_0001.xmp`
  - Video subtitles/metadata: `clip.mp4` + `clip.srt` / `.ass` / `.vtt` / `.nfo`
  - Live Photos / Apple pairs: `IMG_0001.HEIC` + `IMG_0001.MOV`

### 3.3 Default Taxonomy & Path Templates (Bilingual ZH/EN)

Every category has a canonical immutable `id` plus localized labels (`zh-CN` default, `en` switchable), optional description/prompt hints, per-category **AI rename toggle** (off by default), and editable path template:

- **照片 / Photos** (`{Category}/{Subcategory}/{YYYY}/{YYYY-MM}/`, date from EXIF `DateTimeOriginal` → fallback file `mtime`):
  - 人像人物 (`Portraits`), 风景旅行 (`Travel_Landscapes`), 美食 (`Food`), 宠物动物 (`Pets_Animals`), 建筑街拍 (`Architecture_Street`), 物品产品 (`Products_Objects`), 活动聚会 (`Events`), 截图 (`Screenshots`), 票据发票 (`Receipts_Invoices`), 证件证书 (`IDs_Certificates` — *sensitive*), 笔记白板PPT (`Notes_Whiteboards_Slides`), 表情包 (`Memes_Stickers`), 壁纸 (`Wallpapers`), 插画艺术 (`Art_Illustrations`), 设计灵感 (`Design_Inspiration`), 贴图素材 (`Textures_Stock`)
- **视频 / Videos** (`{Category}/{Subcategory}/{YYYY}/{YYYY-MM}/`):
  - 日常拍摄 (`Personal_Clips`), 旅行风光 (`Travel`), 录屏教程 (`Screen_Recordings`), 会议演讲 (`Meetings_Talks`), 影视动漫 (`Movies_Shows`), 短视频 (`Short_Videos`), 剪辑素材 (`B_Roll_Footage`), 游戏录像 (`Gaming`)
- **文档 / Documents** (`{Category}/{Subcategory}/`):
  - 工作汇报 (`Work_Reports`), 合同协议 (`Contracts`), 财务发票 (`Finance_Invoices`), 学习资料 (`Study_Notes`), 简历求职 (`Resumes`), 说明书 (`Manuals`), 个人证件医疗 (`Personal_Sensitive` — *sensitive*), 表格数据 (`Spreadsheets`)
- **设计素材 / Design** (`{Category}/{Subcategory}/`): 源文件 (`Source_Files`), 矢量图标 (`Vectors_Icons`), 字体 (`Fonts`), 调色LUT (`LUTs`), 3D模型 (`3D_Models`)
- **音频 / Audio** (`{Category}/{Subcategory}/`): 音乐 (`Music`), 音效 (`SFX`), 播客语音 (`Voice_Podcasts`)
- **电子书 / Ebooks** (`{Category}/{Subcategory}/`): 书籍 (`Books`), 漫画 (`Comics`)
- **代码数据 / Code_Data** (`{Category}/{Subcategory}/`): 脚本源码 (`Scripts`), 笔记本 (`Notebooks`), 数据集 (`Datasets`)
- **压缩包与安装包 / Archives_Installers** (`{Category}/{Subcategory}/`): 压缩包 (`Archives`), 安装包 (`Installers`), 系统镜像 (`Disk_Images`)
- **特殊目录 / Special**: `_待确认` (`_NeedsReview`), `_重复文件` (`_Duplicates`), `其他` (`Other`)

> [!TIP]
> **AI-Proposed Subcategories**: When the model suggests a new subcategory outside the preset tree, it is stored as a `proposed_subcategory` in the Review Queue. It only becomes a real category/folder after the user approves (or maps it to an existing category).

### 3.4 Local VLM Integration & Strict Offline Guarantees

- **VRAM Budget (RTX 3080 10 GB)**: Defaults to a single quantized **7B–8B multimodal model** (e.g., `qwen2.5vl:7b` or `qwen3-vl:8b` in Ollama) with sequential/configurable concurrency (`default: 1` active inference worker) and thumbnail downscaling (`<= 1024px`) so KV cache stays within VRAM with zero CPU offload thrashing.
- **Provider Abstraction**: `LLMProvider` interface supporting:
  1. `ollama` (default, `http://127.0.0.1:11434`, supports model listing & `keep_alive` hints)
  2. `openai_compat` (LM Studio, `llama.cpp` server, vLLM)
- **Offline Guardrail**: Rejects non-loopback endpoint URLs by default (optional explicit config switch if connecting to a user's own LAN GPU box).
- **Structured JSON Output**: Enforced schema with validation + single retry on malformed JSON:
  `{ category_id, subcategory_id, proposed_subcategory?, confidence, caption, ocr_text, tags[], suggested_filename?, sensitive, sensitive_reason?, reasoning }`
- **Feedback / Rule Learning**: When the user overrides a file's classification in the Review Queue, offer a one-click option to save a reusable rule (by extension, filename pattern, source folder, or keyword).

### 3.5 Safety, Watcher, Deduplication & Windows Specifics

- **Transactional Moves**:
  - Same volume: `os.replace` / atomic move (after verifying target doesn't exist).
  - Cross volume: copy to temp `.zhengli_tmp` file → verify `SHA-256` → atomic rename → remove source.
  - Every executed batch writes `(batch_id, unit_id, src_path, dst_path, action, sha256, original_name, sidecars_json, status, created_at)` to SQLite.
  - **1-click Undo**: Reverses a single file or entire batch, recreating any source folders that were cleaned up.
  - **Empty folder cleanup**: Optional toggle (off by default or safe-only); only removes subdirectories emptied by our move, never removes a configured source root.
- **Watcher Stability**: Ignores `.crdownload`, `.part`, `.tmp`, `~$*`, `.zhengli_tmp`; waits until file size + `mtime` remain unchanged across a debounce window (default `3s`) and file handle is not exclusively locked before queuing.
- **Filename Sanitization (Windows)**: Strips illegal characters (`<>:"/\|?*`), trailing spaces/dots, avoids reserved names (`CON`, `PRN`, `AUX`, `NUL`, `COM1`–`9`, `LPT1`–`9`), handles long paths safely (`\\?\` prefix when needed).
- **Duplicates**:
  - Exact: size grouping → 64 KB head/tail partial hash → full `SHA-256`.
  - Near-duplicate images: `dHash` / `pHash` Hamming distance threshold (configurable slider in UI).
  - Actions: Keep Both, Move Extra to `_Duplicates` (reversible), or Send to Windows Recycle Bin (`send2trash`). Never permanently `unlink`.
- **Sensitive Privacy**: Items marked `sensitive: true` or routed to sensitive categories are **never auto-moved** by the watcher, show blurred thumbnails by default (click-to-reveal), and the FastAPI server listens strictly on `127.0.0.1:<port>`.

---

## 4. Proposed Repository Layout (`d:\zhengli`)

```text
d:\zhengli\
├── pyproject.toml              # uv-managed Python backend & CLI (`zhengli`)
├── src\zhengli\
│   ├── main.py                 # FastAPI app factory + static SPA serving
│   ├── cli.py                  # Typer CLI (serve, scan, watch, undo, tray, doctor)
│   ├── tray.py                 # Optional Windows system tray (pystray)
│   ├── config.py               # Settings, taxonomy loader, offline URL validator
│   ├── db\                     # SQLite WAL engine, migrations, FTS5 trigram index
│   ├── scanner\                # Walker, project detector, sidecar grouper, watcher
│   ├── extractors\             # Image/RAW, video (ffmpeg), docs/PDF, design, audio, archive
│   ├── ai\                     # Ollama + OpenAI-compat adapter, prompts, JSON validator, queue
│   ├── engine\                 # Rules engine, path template renderer, dedup, transactional executor, undo
│   └── api\                    # REST endpoints + SSE live progress stream
├── web\                        # React + TypeScript + Vite + Tailwind CSS frontend
│   └── src\
│       ├── i18n\               # zh-CN (default) & en translations
│       ├── pages\              # Dashboard/Scan, Review Queue, Library Search, Duplicates, Rules/Taxonomy, Watcher, History/Undo, Settings
│       └── components\         # Virtualized thumbnail grid, blur-guarded preview, side-by-side diff
└── tests\                      # Pytest suite (unit + temp-dir filesystem transaction/undo tests)
```

---

## 5. Phased Implementation Plan

1. **Phase 1 — Core Foundation & Safe Engine**: `uv` project setup, SQLite WAL + FTS5 schema, config/i18n taxonomy loader, recursive scanner with project-folder & sidecar protection, incremental hash cache, path template renderer, Windows filename sanitizer, transactional executor + 1-click Undo ledger, `zhengli doctor` (checks Ollama, `ffmpeg`, archive tools).
2. **Phase 2 — Multimodal Extractors & Local VLM Queue**: Image/EXIF/HEIC/RAW/PSD/AI/SVG previews + `pHash`, `ffmpeg`/`ffprobe` keyframe contact sheet generator, PDF/scanned-PDF/Office/EPUB/code text extractors, audio metadata & non-destructive archive listing, Ollama + OpenAI-compatible strict-offline adapter, structured JSON prompts (ZH/EN), resumable throttled job queue.
3. **Phase 3 — Rules, Dedup & Background Watcher**: Deterministic rule engine, AI-proposed subcategory workflow, exact + perceptual duplicate clustering, `watchdog` folder monitor with write-stability debounce and confidence-gated auto-move + sensitive holdback.
4. **Phase 4 — Web UI, CLI & Windows Tray**: React/TS/Vite/Tailwind app (ZH/EN switchable, default `简体中文`): live scan monitor (SSE), thumbnail Review Queue with bulk approve/edit & blurred sensitive preview, FTS5 searchable Library browser, side-by-side Duplicate inspector, Taxonomy/Rules editor, Watcher config, Undo History timeline, plus optional `pystray` tray launcher.
5. **Phase 5 — Verification & Hardening**: Automated tests for project protection, sidecar moves, cross-drive verification logic, collision handling, rollback fidelity, Windows edge filenames, and end-to-end smoke test against a live local Ollama VLM on sample files.

---

## 6. Deferred to v2 (Explicit Non-Goals for v1)

- Local face recognition / person clustering (InsightFace / ONNX).
- Local speech-to-text transcription (`faster-whisper`) for videos & voice memos.
- Vector / semantic embedding search (`bge-m3` / CLIP).
- Writing tags into file EXIF / IPTC / `.xmp` sidecars.
- Tauri native desktop wrapper (can wrap the built React frontend later if desired).
