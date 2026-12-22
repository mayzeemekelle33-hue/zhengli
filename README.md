# Zhengli (整理)

Offline, local-LLM-powered computer file organizer and image content classifier for Windows.

See [DESIGN.md](./DESIGN.md) for the full architecture and agreed design specification.

## Quick Start

```powershell
# 1. Install backend dependencies (Python 3.12 via uv)
uv sync

# 2. Check environment (Ollama, ffmpeg, archive tools, extractors)
uv run zhengli doctor

# 3. Build frontend (first time or after UI edits)
Push-Location web; npm install; npm run build; Pop-Location

# 4. Launch local web UI (binds strictly to 127.0.0.1:8765)
uv run zhengli serve
```

## Local Model Setup (Niko1221/Strata · RTX 3080 10 GB VRAM + 32 GB RAM)

Zhengli defaults to **[Niko1221/Strata](https://github.com/Niko1221/Strata)** (`http://127.0.0.1:8080/v1` + `strata-vision`), which tiers MoE expert weights across GPU VRAM, system RAM, and SSD:

```powershell
# 1. Install Strata Terminal CLI (Windows, no admin required)
irm -TimeoutSec 120 https://github.com/Niko1221/Strata/releases/latest/download/install.ps1 | iex

# 2. Install q4_lite CUDA engine + download & serve Qwen4-35B-A3B UD-IQ3_XXS with vision (33.3 GB)
strata launch --family qwen4-35b-a3b --model UD-IQ3_XXS --data-dir "D:\Strata-data" --context 32k --vision on --effort off --access local --port 8080 --tune skip --no-tui --yes
```

*(You can also pass `--data-dir E:\Strata-data` to store weights on another drive, or connect any other local OpenAI-compatible server in **Settings** — 严格离线：默认仅允许本机回环地址。)*

## CLI Commands

- `uv run zhengli doctor` — inspect Python extractors, `ffmpeg`, `ffprobe`, archive tools, Strata CLI/engine/profiles, and `127.0.0.1:8080` status
- `uv run zhengli serve [--port 8765] [--no-browser]` — start the local web app (`127.0.0.1` only)
- `uv run zhengli tray [--port 8765]` — run the local server with a Windows system tray icon
- `uv run zhengli scan <source> [--dest <root>] [--in-place] [--top-level] [--no-ai]` — run a dry-run scan and print proposed moves
- `uv run zhengli reclassify [--limit 500]` — upgrade heuristic `fallback` items using your local VLM without re-scanning
- `uv run zhengli watch` — start watching configured folders from the CLI
- `uv run zhengli undo <batch_id>` — roll back an executed organization batch
- `uv run zhengli maintain` — prune orphaned cached thumbnails and optimize/VACUUM the SQLite FTS5 database

Windows users can also double-click `start-zhengli.bat` (browser UI) or `start-tray.bat` (system tray) — both automatically check `127.0.0.1:8080` and launch headless `strata serve --offline` if an installed Strata model profile is present. You can also start/stop Strata with one click inside the web UI's **Settings** or **Dashboard** banner.

## Key Features (v0.11)

- **Full-Disk Progressive Analysis**: Pass 1 space census, Pass 2 exact deduplication (Size-First + 3-point `blake2b` + SHA-256 + Merkle duplicate folders), Pass 3A fast tagging, Pass 3S lightweight ONNX semantic indexing, and Pass 3B `2×2` VLM visual grid batching.
- **Dual Lightweight ONNX Semantic Engine**: `SigLIP2` + `BGE-small-zh-v1.5` with `sqlite-vec` hybrid RRF search, image-to-image lookup, burst clustering, and automatic DirectML/CPU VRAM yielding.
- **Multi-Frame Video Content Tagging (`Pass 3V`)**: Fast 4-frame `SigLIP2` temporal tagging and deep 6-frame timestamped storyboard VLM analysis (`Strata 35B`), automatic camera-prefix stripping, content-first date-last renaming, and 7 canonical video theme buckets.
- **Safe Archive & Built-in Previewer**: Same-volume `.zhengli-quarantine` zero-copy quarantine, one-click undo, `send2trash` recycling, `mtime`/`ctime` preservation, and built-in preview for images, video (HTTP Range 206), audio, PDF, Office docs, text, and archives.

## 社区共创计划 / Roadmap & Contributing

Zhengli is now open source and welcoming collaborators!

- 🗺️ **[ROADMAP.md](./ROADMAP.md)** — 当前已完成里程碑与开放共创方向（跨平台打包、视频 ASR 字幕、分类预设生态、UI/A11y 与超大盘性能调优）
- 🤝 **[CONTRIBUTING.md](./CONTRIBUTING.md)** — 本地开发环境、离线安全原则、测试命令与 PR 提交流程
