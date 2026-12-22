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
