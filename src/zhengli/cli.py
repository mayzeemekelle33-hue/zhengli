"""Typer CLI entry point for Zhengli (整理)."""

from __future__ import annotations

import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Optional

import typer
import uvicorn
from rich.console import Console
from rich.table import Table

from zhengli import __version__
from zhengli.ai.client import LocalAIClient, get_strata_inventory
from zhengli.config import ConfigStore
from zhengli.db.database import Database
from zhengli.engine import EventBus, FolderWatcher, ZhengliEngine, execute_items, undo_batch
from zhengli.extractors.pipeline import check_extractor_capabilities
from zhengli.main import create_app

app = typer.Typer(
    name="zhengli",
    help="Zhengli (整理) — offline local-LLM file organizer & image content classifier.",
    no_args_is_help=True,
)
console = Console()


@app.command()
def doctor(
    data_dir: Optional[Path] = typer.Option(None, "--data-dir", help="Custom data directory"),
) -> None:
    """Check Python version, extractors, ffmpeg, archive tools, SQLite FTS5, and local AI server."""
    cfg_store = ConfigStore(data_dir=data_dir)
    settings = cfg_store.load_settings()
    db = Database(cfg_store.db_path)
    caps = check_extractor_capabilities()
    ai_info = LocalAIClient(settings).health_check(timeout_sec=3.0)

    table = Table(title=f"Zhengli v{__version__} Environment Check")
    table.add_column("Component", style="cyan")
    table.add_column("Status", style="bold")
    table.add_column("Details")

    table.add_row("Python", "[green]OK[/green]", sys.version.split()[0])
    table.add_row("Data Dir", "[green]OK[/green]", str(cfg_store.data_dir))
    table.add_row("SQLite FTS5", "[green]OK[/green]", f"tokenizer={db.fts_tokenizer}")

    for cli_key, label in (
        ("ffmpeg", "ffmpeg (video keyframes)"),
        ("ffprobe", "ffprobe (video metadata)"),
        ("tar_bsdtar", "tar / bsdtar (RAR/TAR peek)"),
        ("seven_zip_cli", "7z CLI (optional)"),
        ("unrar_cli", "unrar CLI (optional)"),
    ):
        val = caps.get(cli_key)
        status = "[green]OK[/green]" if val else "[yellow]MISSING[/yellow]"
        table.add_row(label, status, val or "not on PATH")

    py_libs = [
        "pillow_heif",
        "imagehash",
        "rawpy",
        "pypdf",
        "pypdfium2",
        "psd_tools",
        "resvg_py",
        "python_docx",
        "openpyxl",
        "python_pptx",
        "mutagen",
        "py7zr",
        "ebooklib",
    ]
    missing_libs = [k for k in py_libs if not caps.get(k)]
    table.add_row(
        "Python Extractors",
        "[green]OK[/green]" if not missing_libs else "[yellow]PARTIAL[/yellow]",
        f"{len(py_libs) - len(missing_libs)}/{len(py_libs)} active"
        + (f" (missing: {', '.join(missing_libs)})" if missing_libs else ""),
    )

    if settings.ai_provider == "strata":
        inv = get_strata_inventory(settings)
        table.add_row(
            "Strata CLI",
            "[green]OK[/green]" if inv["cli_installed"] else "[red]MISSING[/red]",
            inv["executable"] or "not installed (run Niko1221/Strata install.ps1)",
        )
        table.add_row(
            "Strata CUDA Engine",
            "[green]OK[/green]" if inv["engine_installed"] else "[yellow]NOT INSTALLED[/yellow]",
            (
                ", ".join(inv["engine_binaries"][:5])
                + (
                    " (vision reader ready)"
                    if inv["vision_reader_installed"]
                    else " (no vision reader)"
                )
            )
            if inv["engine_installed"]
            else "run: strata update --want-engine --yes",
        )
        table.add_row(
            "Strata Local Models",
            "[green]OK[/green]" if inv["profiles_count"] else "[yellow]NONE[/yellow]",
            ", ".join(p["name"] for p in inv["profiles"][:5])
            if inv["profiles"]
            else f"0 profiles in {inv['home']}\\install",
        )

    if ai_info["reachable"]:
        models_str = ", ".join(ai_info["models"][:6]) or "(loaded)"
        vis = ai_info.get("vision_enabled")
        vis_str = " | vision=ON" if vis is True else (" | vision=OFF" if vis is False else "")
        eng_str = f" | engine={ai_info['engine_version']}" if ai_info.get("engine_version") else ""
        table.add_row(
            f"Local AI ({ai_info['provider']})",
            "[green]ONLINE[/green]",
            f"{ai_info['base_url']} | model={models_str}{vis_str}{eng_str}",
        )
    else:
        table.add_row(
            f"Local AI ({ai_info['provider']})",
            "[red]OFFLINE[/red]",
            f"{ai_info['base_url']} ({ai_info['error']})",
        )

    console.print(table)
    if settings.ai_provider == "strata" and not ai_info["reachable"]:
        cmd_hint = ai_info.get("strata_install_command", "")
        console.print(
            "\n[bold yellow]Tip (Strata MoE on RTX 3080 10 GB + 32 GB RAM):[/bold yellow]\n"
            f"  [cyan]{cmd_hint}[/cyan]"
        )


@app.command()
def serve(
    port: int = typer.Option(8765, "--port", "-p", help="Local port (always bound to 127.0.0.1)"),
    no_browser: bool = typer.Option(False, "--no-browser", help="Do not auto-open browser"),
    watch: bool = typer.Option(True, "--watch/--no-watch", help="Auto-start enabled folder watches"),
    data_dir: Optional[Path] = typer.Option(None, "--data-dir", help="Custom data directory"),
) -> None:
    """Start the local Zhengli web app bound strictly to 127.0.0.1."""
    url = f"http://127.0.0.1:{port}"
    console.print(f"[bold green]Zhengli (整理) v{__version__}[/bold green] listening on [cyan]{url}[/cyan] (localhost-only)")
    if not no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    fastapi_app = create_app(data_dir=data_dir, auto_start_watcher=watch)
    uvicorn.run(fastapi_app, host="127.0.0.1", port=port, log_level="info")


@app.command()
def tray(
    port: int = typer.Option(8765, "--port", "-p", help="Local port (127.0.0.1)"),
    no_browser: bool = typer.Option(False, "--no-browser", help="Do not open browser on launch"),
    data_dir: Optional[Path] = typer.Option(None, "--data-dir", help="Custom data directory"),
) -> None:
    """Launch Zhengli in the Windows system tray."""
    from zhengli.tray import run_tray

    run_tray(port=port, data_dir=data_dir, open_browser=not no_browser)


@app.command()
def scan(
    source: Path = typer.Argument(..., exists=True, file_okay=False, dir_okay=True, help="Folder to scan"),
    dest: Optional[Path] = typer.Option(None, "--dest", "-d", help="Destination library root"),
    in_place: bool = typer.Option(False, "--in-place", help="Organize inside source folder"),
    top_level: bool = typer.Option(False, "--top-level", help="Only scan loose top-level files"),
    copy_mode: bool = typer.Option(False, "--copy", help="Copy instead of move"),
    no_ai: bool = typer.Option(False, "--no-ai", help="Use rules & heuristic fallback only"),
    execute: bool = typer.Option(False, "--execute", help="Execute proposed moves immediately (default: dry-run)"),
    data_dir: Optional[Path] = typer.Option(None, "--data-dir", help="Custom data directory"),
) -> None:
    """Scan and classify a folder (dry-run preview by default; pass --execute to apply)."""
    cfg_store = ConfigStore(data_dir=data_dir)
    db = Database(cfg_store.db_path)
    engine = ZhengliEngine(cfg_store, db, EventBus())
    action = "copy" if copy_mode else "move"

    with console.status(f"Scanning {source} ..."):
        job = engine.start_scan_job(
            str(source),
            dest_root=str(dest) if dest else "",
            in_place=in_place,
            recursive=not top_level,
            action_mode=action,
            use_ai=not no_ai,
            sync=True,
        )

    console.print(
        f"Job [cyan]{job['id']}[/cyan] -> [bold]{job['status']}[/bold] | "
        f"total={job['total_files']} classified={job['classified_files']} "
        f"cached={job['cached_files']} skipped_projects={job['skipped_projects']} failed={job['failed_files']}"
    )
    if job.get("error_message"):
        console.print(f"[yellow]{job['error_message']}[/yellow]")

    items, _ = db.query_file_items(job_id=job["id"], limit=200)
    tbl = Table(title="Dry-Run Plan Preview" if not execute else "Scan Plan")
    tbl.add_column("File", overflow="fold")
    tbl.add_column("Category")
    tbl.add_column("Conf", justify="right")
    tbl.add_column("By")
    tbl.add_column("Sens")
    tbl.add_column("Destination", overflow="fold")

    for it in items[:60]:
        tbl.add_row(
            it["original_name"],
            f"{it['category_id']}/{it['subcategory_id']}",
            f"{it['confidence']:.0%}",
            it["classified_by"],
            "[red]YES[/red]" if it["sensitive"] else "",
            it["destination_path"],
        )
    console.print(tbl)
    if len(items) > 60:
        console.print(f"... showing 60 of {len(items)} items. Open web UI (`zhengli serve`) to review all.")

    if execute and items:
        ids = [it["id"] for it in items if it["status"] in ("needs_review", "approved")]
        res = execute_items(db, cfg_store, ids, source="cli", action_override=action, job_id=job["id"])
        console.print(
            f"[bold green]Executed batch {res['batch_id']}[/bold green]: "
            f"succeeded={res['succeeded']} failed={res['failed']}. "
            f"Undo with: [cyan]zhengli undo {res['batch_id']}[/cyan]"
        )


@app.command()
def watch(
    data_dir: Optional[Path] = typer.Option(None, "--data-dir", help="Custom data directory"),
) -> None:
    """Run the background folder watcher in the terminal until Ctrl+C."""
    cfg_store = ConfigStore(data_dir=data_dir)
    db = Database(cfg_store.db_path)
    engine = ZhengliEngine(cfg_store, db, EventBus())
    watcher = FolderWatcher(engine)
    watches = [w for w in db.list_watched_folders() if w["enabled"]]
    if not watches:
        console.print("[yellow]No enabled watched folders configured yet. Add them in `zhengli serve`.[/yellow]")
        raise typer.Exit(code=0)

    for w in watches:
        mode = f"auto-move (>={w['confidence_threshold']:.0%})" if w["auto_move"] else "stage-for-review"
        console.print(f"Watching [cyan]{w['source_dir']}[/cyan] [{mode}]")
    watcher.start()
    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        console.print("\nStopping watcher...")
    finally:
        watcher.stop()


@app.command()
def undo(
    batch_id: str = typer.Argument(..., help="Batch ID to roll back"),
    data_dir: Optional[Path] = typer.Option(None, "--data-dir", help="Custom data directory"),
) -> None:
    """Roll back an executed organization batch using the SQLite undo ledger."""
    cfg_store = ConfigStore(data_dir=data_dir)
    db = Database(cfg_store.db_path)
    try:
        res = undo_batch(db, batch_id)
    except FileNotFoundError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(
        f"Batch [cyan]{batch_id}[/cyan] rolled back: "
        f"[green]reverted={res['reverted']}[/green] failed={res['failed']}"
    )
    for d in res["details"]:
        if not d.get("ok"):
            console.print(f"  [yellow]{d['tx_id']}: {d.get('reason')}[/yellow]")


@app.command()
def reclassify(
    limit: int = typer.Option(500, "--limit", "-n", help="Max fallback items to upgrade with AI"),
    skip_rules: bool = typer.Option(False, "--skip-rules", help="Bypass deterministic rules"),
    data_dir: Optional[Path] = typer.Option(None, "--data-dir", help="Custom data directory"),
) -> None:
    """Upgrade heuristic fallback/error items using your local AI model (without re-scanning)."""
    cfg_store = ConfigStore(data_dir=data_dir)
    db = Database(cfg_store.db_path)
    engine = ZhengliEngine(cfg_store, db, EventBus())
    items, _ = db.query_file_items(
        statuses=["needs_review", "approved", "error"],
        classified_by=["fallback", "pending"],
        limit=limit,
    )
    if not items:
        console.print("[green]No fallback items waiting for AI reclassification.[/green]")
        raise typer.Exit(code=0)
    with console.status(f"Reclassifying {len(items)} item(s) with local AI..."):
        res = engine.reclassify_items(
            [it["id"] for it in items], use_ai=True, skip_rules=skip_rules
        )
    if not res["ai_reachable"]:
        console.print("[yellow]Local AI server is offline — items remain fallback.[/yellow]")
    console.print(
        f"Updated=[bold green]{res['updated']}[/bold green] Failed={res['failed']} Total={res['total']}"
    )


@app.command()
def maintain(
    data_dir: Optional[Path] = typer.Option(None, "--data-dir", help="Custom data directory"),
) -> None:
    """Remove orphaned thumbnail cache files and optimize/VACUUM the SQLite FTS5 database."""
    cfg_store = ConfigStore(data_dir=data_dir)
    db = Database(cfg_store.db_path)
    engine = ZhengliEngine(cfg_store, db, EventBus())
    res = engine.run_maintenance()
    console.print(
        f"Removed [cyan]{res['orphan_thumbs_removed']}[/cyan] orphan thumbnail(s) "
        f"({res['thumbs_reclaimed_bytes']} bytes); "
        f"DB reclaimed [green]{res['db']['reclaimed_bytes']}[/green] bytes "
        f"({res['db']['bytes_after']} bytes now)."
    )


@app.command()
def mcp(
    data_dir: Optional[Path] = typer.Option(None, "--data-dir", help="Custom data directory"),
    allow_proposals: bool = typer.Option(
        False,
        "--allow-proposals",
        help="Also expose propose_* tools (writes still require confirmation inside Zhengli UI).",
    ),
) -> None:
    """Run the standard stdio MCP Server exposing Zhengli's local file search & readers."""
    from zhengli.harness.mcp_server import ZhengliMcpServer

    srv = ZhengliMcpServer(data_dir=data_dir, allow_proposals=allow_proposals)
    try:
        srv.serve_stdio()
    finally:
        srv.close()


if __name__ == "__main__":
    app()
