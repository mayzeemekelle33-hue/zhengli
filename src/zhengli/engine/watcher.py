"""Background folder watcher using watchdog with write-stability debounce."""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from zhengli.engine.coordinator import ZhengliEngine
from zhengli.scanner.walker import is_ignored_file
from zhengli.utils import is_subpath, to_long_path


@dataclass
class _PendingEntry:
    path: Path
    watch_id: str
    last_seen: float
    last_size: int = -1
    last_mtime_ns: int = -1
    stable_since: float = 0.0


def is_file_readable_unlocked(path: Path) -> bool:
    """Verify the file exists and can be opened for reading without Windows sharing violation."""
    try:
        with open(to_long_path(path), "rb") as f:
            f.read(1)
        return True
    except OSError:
        return False


class _DebouncedHandler(FileSystemEventHandler):
    def __init__(self, watcher: FolderWatcher, watch_id: str) -> None:
        super().__init__()
        self._watcher = watcher
        self._watch_id = watch_id

    def on_created(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._watcher.enqueue(Path(event.src_path), self._watch_id)

    def on_modified(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._watcher.enqueue(Path(event.src_path), self._watch_id)

    def on_moved(self, event: FileSystemEvent) -> None:
        if not event.is_directory and hasattr(event, "dest_path"):
            self._watcher.enqueue(Path(event.dest_path), self._watch_id)


class FolderWatcher:
    """Watches configured folders and waits for downloads/writes to finish before classification."""

    def __init__(self, engine: ZhengliEngine) -> None:
        self.engine = engine
        self._observer: Any = None
        self._lock = threading.Lock()
        self._pending: dict[str, _PendingEntry] = {}
        self._stop_event = threading.Event()
        self._worker_thread: threading.Thread | None = None
        self._running = False
        self._active_watch_ids: list[str] = []

    @property
    def is_running(self) -> bool:
        return self._running

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self._running,
                "active_watch_ids": list(self._active_watch_ids),
                "pending_count": len(self._pending),
            }

    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._stop_event.clear()
            self._running = True
        self._schedule_all()
        self._worker_thread = threading.Thread(
            target=self._stability_loop,
            name="zhengli-watcher-debounce",
            daemon=True,
        )
        self._worker_thread.start()
        self.engine.events.publish("watcher_status", self.status())

    def stop(self) -> None:
        with self._lock:
            if not self._running:
                return
            self._running = False
            self._stop_event.set()
            obs = self._observer
            self._observer = None
            self._active_watch_ids = []
            self._pending.clear()
        if obs is not None:
            try:
                obs.stop()
                obs.join(timeout=5.0)
            except Exception:
                pass
        if self._worker_thread and self._worker_thread.is_alive():
            self._worker_thread.join(timeout=3.0)
        self.engine.events.publish("watcher_status", self.status())

    def reload(self) -> None:
        """Reload watchdog schedules when watched_folders rows change."""
        if not self._running:
            return
        self._schedule_all()
        self.engine.events.publish("watcher_status", self.status())

    def _schedule_all(self) -> None:
        old_obs = None
        with self._lock:
            old_obs = self._observer
            self._observer = None
            self._active_watch_ids = []
        if old_obs is not None:
            try:
                old_obs.stop()
                old_obs.join(timeout=3.0)
            except Exception:
                pass

        watches = [w for w in self.engine.db.list_watched_folders() if w["enabled"]]
        if not watches:
            return

        obs = Observer()
        active_ids: list[str] = []
        for wf in watches:
            src = Path(wf["source_dir"])
            if not src.exists() or not src.is_dir():
                continue
            handler = _DebouncedHandler(self, wf["id"])
            try:
                obs.schedule(handler, str(src), recursive=bool(wf["recursive"]))
                active_ids.append(wf["id"])
            except OSError:
                continue
        obs.daemon = True
        obs.start()
        with self._lock:
            self._observer = obs
            self._active_watch_ids = active_ids

    def enqueue(self, path: Path, watch_id: str) -> None:
        cfg = self.engine.config_store.load_settings()
        if is_ignored_file(path.name, cfg.ignore_file_globs):
            return
        if is_subpath(path, self.engine.config_store.data_dir):
            return

        wf = self.engine.db.get_watched_folder(watch_id)
        if not wf or not wf["enabled"]:
            return
        if not wf["in_place"]:
            dest_root = self.engine.resolve_dest_root(
                Path(wf["source_dir"]), wf.get("dest_root", ""), in_place=False, settings=cfg
            )
            if is_subpath(path, dest_root):
                return

        key = os.path.normcase(os.path.abspath(str(path)))
        now = time.monotonic()
        with self._lock:
            existing = self._pending.get(key)
            if existing:
                existing.last_seen = now
                existing.stable_since = 0.0
            else:
                self._pending[key] = _PendingEntry(path=path, watch_id=watch_id, last_seen=now)

    def _stability_loop(self) -> None:
        while not self._stop_event.is_set():
            cfg = self.engine.config_store.load_settings()
            debounce = max(0.5, float(cfg.watcher_debounce_sec))
            now = time.monotonic()
            ready: list[_PendingEntry] = []
            drop_keys: list[str] = []

            with self._lock:
                for key, entry in list(self._pending.items()):
                    if not entry.path.exists():
                        if now - entry.last_seen > debounce * 2:
                            drop_keys.append(key)
                        continue
                    try:
                        st = os.stat(to_long_path(entry.path))
                    except OSError:
                        continue
                    if st.st_size == entry.last_size and st.st_mtime_ns == entry.last_mtime_ns:
                        if entry.stable_since == 0.0:
                            entry.stable_since = now
                        elif (now - entry.stable_since) >= debounce and is_file_readable_unlocked(entry.path):
                            ready.append(entry)
                            drop_keys.append(key)
                    else:
                        entry.last_size = st.st_size
                        entry.last_mtime_ns = st.st_mtime_ns
                        entry.stable_since = now
                for k in drop_keys:
                    self._pending.pop(k, None)

            for entry in ready:
                if self._stop_event.is_set():
                    break
                wf = self.engine.db.get_watched_folder(entry.watch_id)
                if wf and wf["enabled"]:
                    try:
                        self.engine.process_watched_file(entry.path, wf)
                    except Exception as exc:
                        self.engine.events.publish(
                            "watcher_error",
                            {"watch_id": entry.watch_id, "path": str(entry.path), "error": str(exc)},
                        )

            self._stop_event.wait(0.5)
