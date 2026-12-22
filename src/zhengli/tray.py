"""Optional Windows system tray launcher running the localhost server and folder watcher."""

from __future__ import annotations

import threading
import webbrowser
from pathlib import Path

import pystray
import uvicorn
from PIL import Image, ImageDraw

from zhengli.main import create_app


def _build_tray_icon() -> Image.Image:
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    # Rounded indigo folder tile with a crisp 2x2 grid glyph.
    draw.rounded_rectangle([4, 8, 60, 58], radius=12, fill=(37, 99, 235, 255))
    draw.rounded_rectangle([12, 4, 34, 18], radius=5, fill=(59, 130, 246, 255))
    for rx, ry in ((16, 22), (34, 22), (16, 38), (34, 38)):
        draw.rounded_rectangle([rx, ry, rx + 13, ry + 12], radius=3, fill=(255, 255, 255, 240))
    return img


def run_tray(port: int = 8765, data_dir: Path | None = None, open_browser: bool = True) -> None:
    """Launch Zhengli strictly on 127.0.0.1 with a Windows system tray menu."""
    url = f"http://127.0.0.1:{port}"
    app = create_app(data_dir=data_dir, auto_start_watcher=True)
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)

    server_thread = threading.Thread(target=server.run, name="zhengli-uvicorn", daemon=True)
    server_thread.start()

    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()

    def on_open(_icon: pystray.Icon, _item: pystray.MenuItem) -> None:
        webbrowser.open(url)

    def on_toggle_watch(icon: pystray.Icon, _item: pystray.MenuItem) -> None:
        if app.state.watcher.is_running:
            app.state.watcher.stop()
        else:
            app.state.watcher.start()
        icon.update_menu()

    def watch_label(_item: pystray.MenuItem) -> str:
        return "停止文件夹监控 / Stop Watcher" if app.state.watcher.is_running else "启动文件夹监控 / Start Watcher"

    def on_quit(icon: pystray.Icon, _item: pystray.MenuItem) -> None:
        app.state.watcher.stop()
        server.should_exit = True
        icon.stop()

    menu = pystray.Menu(
        pystray.MenuItem("打开界面 / Open Zhengli UI", on_open, default=True),
        pystray.MenuItem(watch_label, on_toggle_watch),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("退出 / Quit", on_quit),
    )
    icon = pystray.Icon("zhengli", _build_tray_icon(), f"Zhengli 整理 ({url})", menu)
    icon.run()
