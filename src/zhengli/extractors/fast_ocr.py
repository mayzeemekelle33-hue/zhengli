"""Zero-VRAM offline Windows OCR via native WinRT (`Windows.Media.Ocr`) or persistent PS worker."""

from __future__ import annotations

import asyncio
import atexit
import json
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import unicodedata
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from zhengli.utils import to_long_path

try:
    import winrt.windows.graphics.imaging as _wimg
    import winrt.windows.media.ocr as _wocr
    import winrt.windows.storage.streams as _wstreams

    HAS_WINRT = True
except Exception:
    _wimg = None  # type: ignore[assignment]
    _wocr = None  # type: ignore[assignment]
    _wstreams = None  # type: ignore[assignment]
    HAS_WINRT = False

_MAX_OCR_DIM = 1800
_MAX_OCR_CHARS = 4000
_CJK_GAP_RE = re.compile(r"(?<=[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef])\s+(?=[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef])")
_CJK_PUNCT_GAP_RE = re.compile(r"(?<=[\u4e00-\u9fff])\s*([:：,，;；])\s*")
_DIGIT_MIDDOT_RE = re.compile(r"(?<=\d)\s*[·•‧]\s*(?=\d)")
_DIGIT_CJK_DASH_RE = re.compile(r"(?<=\d)\s*一\s*(?=\d)")
_NUM_PUNCT_GAP_RE = re.compile(r"(?<=\d)\s*([.:/\-])\s*(?=\d)")
_SPLIT_DEC_RE = re.compile(r"(?<=\b\d)\s+(?=\d{1,3}\.\d{1,2}\b)")
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")
_RESAMPLE = getattr(Image, "Resampling", Image).LANCZOS


def normalize_ocr_text(text: str) -> str:
    """Clean Windows `zh-Hans-CN` OCR output: CJK spacing, fullwidth digits/punctuation, split numbers."""
    if not text:
        return ""
    norm = unicodedata.normalize("NFKC", text)
    lines: list[str] = []
    for raw_line in norm.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        # Normalize WinRT zh-Hans-CN digit punctuation quirks ('128 · 50' -> '128.50', '2026 一 03' -> '2026-03').
        line = _DIGIT_MIDDOT_RE.sub(".", line)
        line = _DIGIT_CJK_DASH_RE.sub("-", line)
        # Remove artificial inter-character spaces between CJK glyphs.
        line = _CJK_GAP_RE.sub("", line)
        line = _CJK_GAP_RE.sub("", line)
        line = _CJK_PUNCT_GAP_RE.sub(r"\1", line)
        # Rejoin numbers/dates split around punctuation (e.g. "128 . 50" -> "128.50", "2026 - 03 - 15" -> "2026-03-15").
        line = _NUM_PUNCT_GAP_RE.sub(r"\1", line)
        line = _SPLIT_DEC_RE.sub("", line)
        # Collapse fullwidth/extra spaces cleanly.
        line = _MULTI_SPACE_RE.sub(" ", line).strip()
        if line:
            lines.append(line)
    return "\n".join(lines)[:_MAX_OCR_CHARS]


def _prepare_rgba_image(image_path_or_pil: str | Path | Image.Image, max_dim: int = _MAX_OCR_DIM) -> Image.Image | None:
    """Load/copy and bound dimensions for fast, safe WinRT OCR (never mutates caller PIL image)."""
    if isinstance(image_path_or_pil, Image.Image):
        img = image_path_or_pil.copy()
    else:
        p = Path(image_path_or_pil)
        if not p.exists() or not p.is_file():
            return None
        with Image.open(to_long_path(p)) as raw_img:
            if getattr(raw_img, "is_animated", False):
                raw_img.seek(0)
            img = ImageOps.exif_transpose(raw_img).copy()

    w, h = img.size
    if w < 16 or h < 16:
        return None
    if max(w, h) > max_dim:
        img.thumbnail((max_dim, max_dim), _RESAMPLE)
    if img.mode in ("RGBA", "LA", "PA"):
        bg = Image.new("RGB", img.size, (255, 255, 255))
        alpha = img.convert("RGBA")
        bg.paste(alpha, mask=alpha.split()[-1])
        img = bg
    return img.convert("RGBA")


class _WinrtOcrRuntime:
    """Persistent background asyncio event loop hosting in-process native `Windows.Media.Ocr` (0 VRAM)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._engine: Any = None
        self._languages: list[str] = []
        self._max_dim: int = _MAX_OCR_DIM
        self._initialized = False
        self._available = False

    def _ensure_started(self) -> bool:
        with self._lock:
            if self._initialized:
                return self._available
            self._initialized = True
            if not HAS_WINRT or os.name != "nt":
                self._available = False
                return False
            try:
                langs = [lang.language_tag for lang in _wocr.OcrEngine.available_recognizer_languages]
                engine = _wocr.OcrEngine.try_create_from_user_profile_languages()
                if engine is None:
                    preferred = sorted(
                        _wocr.OcrEngine.available_recognizer_languages,
                        key=lambda lg: (
                            0 if lg.language_tag.lower().startswith("zh-hans") else
                            1 if lg.language_tag.lower().startswith("en") else 2
                        ),
                    )
                    for lg in preferred:
                        engine = _wocr.OcrEngine.try_create_from_language(lg)
                        if engine is not None:
                            break
                if engine is None:
                    self._languages = langs
                    self._available = False
                    return False

                max_winrt = int(getattr(_wocr.OcrEngine, "max_image_dimension", _MAX_OCR_DIM) or _MAX_OCR_DIM)
                self._max_dim = min(_MAX_OCR_DIM, max(512, max_winrt))
                self._engine = engine
                self._languages = langs
                self._loop = asyncio.new_event_loop()
                self._thread = threading.Thread(
                    target=self._run_loop,
                    name="zhengli-winrt-ocr",
                    daemon=True,
                )
                self._thread.start()
                self._available = True
                return True
            except Exception:
                self._available = False
                return False

    def _run_loop(self) -> None:
        assert self._loop is not None
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_forever()
        finally:
            try:
                self._loop.close()
            except Exception:
                pass

    def status(self) -> dict[str, Any]:
        ok = self._ensure_started()
        return {
            "available": ok,
            "backend": "winrt" if ok else "none",
            "languages": list(self._languages),
        }

    def recognize(self, image_path_or_pil: str | Path | Image.Image, timeout_sec: float = 5.0) -> str:
        if not self._ensure_started() or self._loop is None or self._engine is None:
            return ""
        rgba = _prepare_rgba_image(image_path_or_pil, max_dim=self._max_dim)
        if rgba is None:
            return ""
        w, h = rgba.size
        raw_bytes = rgba.tobytes()
        engine = self._engine

        async def _coro() -> str:
            writer = _wstreams.DataWriter()
            writer.write_bytes(raw_bytes)
            buf = writer.detach_buffer()
            sb = _wimg.SoftwareBitmap.create_copy_from_buffer(
                buf,
                _wimg.BitmapPixelFormat.RGBA8,
                w,
                h,
                _wimg.BitmapAlphaMode.STRAIGHT,
            )
            try:
                res = await engine.recognize_async(sb)
                if res is None:
                    return ""
                lines = [ln.text for ln in res.lines if getattr(ln, "text", "")] if getattr(res, "lines", None) else []
                return "\n".join(lines) if lines else str(getattr(res, "text", "") or "")
            finally:
                close_fn = getattr(sb, "close", None)
                if callable(close_fn):
                    try:
                        close_fn()
                    except Exception:
                        pass

        try:
            fut = asyncio.run_coroutine_threadsafe(_coro(), self._loop)
            raw_text = fut.result(timeout=max(0.5, float(timeout_sec)))
            return normalize_ocr_text(raw_text)
        except Exception:
            return ""

    def shutdown(self) -> None:
        with self._lock:
            loop = self._loop
            thread = self._thread
            self._loop = None
            self._thread = None
            self._engine = None
            self._available = False
            self._initialized = False
        if loop is not None:
            try:
                loop.call_soon_threadsafe(loop.stop)
            except Exception:
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.0)


_PS_OCR_WORKER_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Media.Ocr, ContentType=WindowsRuntime]
$null = [Windows.Storage.FileAccessMode, Windows.Storage, ContentType=WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

function Await-WinRT($WinRtTask, $ResultType) {
    $netTask = $asTaskGeneric.MakeGenericMethod($ResultType).Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}

$langs = @([Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages | ForEach-Object { $_.LanguageTag })
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine -and $langs.Count -gt 0) {
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages[0])
}
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
$ready = @{ ready = ($null -ne $engine); languages = $langs } | ConvertTo-Json -Compress
[Console]::Out.WriteLine($ready)
[Console]::Out.Flush()
if ($null -eq $engine) { exit 0 }

while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line) { break }
    $line = $line.Trim()
    if (-not $line) { continue }
    try {
        $req = $line | ConvertFrom-Json
        $file = Await-WinRT ([Windows.Storage.StorageFile]::GetFileFromPathAsync($req.path)) ([Windows.Storage.StorageFile])
        $stream = Await-WinRT ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        try {
            $decoder = Await-WinRT ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
            $bitmap = Await-WinRT ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
            try {
                $ocrRes = Await-WinRT ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
                $lines = @($ocrRes.Lines | ForEach-Object { $_.Text })
                $text = if ($lines.Count -gt 0) { $lines -join "`n" } else { [string]$ocrRes.Text }
                $resp = @{ ok = $true; text = $text } | ConvertTo-Json -Compress
            } finally {
                if ($bitmap) { $bitmap.Dispose() }
            }
        } finally {
            if ($stream) { $stream.Dispose() }
        }
    } catch {
        $resp = @{ ok = $false; text = ""; error = $_.Exception.Message } | ConvertTo-Json -Compress
    }
    [Console]::Out.WriteLine($resp)
    [Console]::Out.Flush()
}
"""


class _PowerShellOcrWorker:
    """Fallback persistent Windows PowerShell WinRT OCR worker (spawned once, reused over stdin/stdout)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._stdout_q: queue.Queue[str | None] = queue.Queue()
        self._reader_thread: threading.Thread | None = None
        self._languages: list[str] = []
        self._initialized = False
        self._available = False

    def _reader_loop(self, proc: subprocess.Popen[str], q: queue.Queue[str | None]) -> None:
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                q.put(line)
        except Exception:
            pass
        finally:
            q.put(None)

    def _ensure_started(self, startup_timeout: float = 8.0) -> bool:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None and self._available:
                return True
            if self._initialized and not self._available:
                return False
            self._initialized = True
            if os.name != "nt":
                self._available = False
                return False
            ps_exe = shutil.which("powershell.exe") or shutil.which("powershell")
            if not ps_exe:
                self._available = False
                return False
            try:
                creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                proc = subprocess.Popen(
                    [ps_exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", _PS_OCR_WORKER_SCRIPT],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                    errors="ignore",
                    bufsize=1,
                    creationflags=creationflags,
                )
                q: queue.Queue[str | None] = queue.Queue()
                rt = threading.Thread(
                    target=self._reader_loop,
                    args=(proc, q),
                    name="zhengli-ps-ocr-reader",
                    daemon=True,
                )
                rt.start()
                banner = q.get(timeout=startup_timeout)
                if not banner:
                    proc.kill()
                    self._available = False
                    return False
                info = json.loads(banner.strip())
                self._languages = [str(x) for x in (info.get("languages") or [])]
                if not info.get("ready"):
                    proc.kill()
                    self._available = False
                    return False
                self._proc = proc
                self._stdout_q = q
                self._reader_thread = rt
                self._available = True
                return True
            except Exception:
                self._kill_unlocked()
                self._available = False
                return False

    def _kill_unlocked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception:
                pass
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def status(self) -> dict[str, Any]:
        ok = self._ensure_started()
        return {
            "available": ok,
            "backend": "powershell_winrt" if ok else "none",
            "languages": list(self._languages),
        }

    def recognize(self, image_path_or_pil: str | Path | Image.Image, timeout_sec: float = 5.0) -> str:
        if not self._ensure_started():
            return ""
        tmp_path: Path | None = None
        try:
            rgba = _prepare_rgba_image(image_path_or_pil, max_dim=_MAX_OCR_DIM)
            if rgba is None:
                return ""
            fd, tmp_str = tempfile.mkstemp(prefix="zhengli_ocr_", suffix=".png")
            os.close(fd)
            tmp_path = Path(tmp_str)
            rgba.convert("RGB").save(tmp_path, format="PNG")

            with self._lock:
                if self._proc is None or self._proc.poll() is not None or self._proc.stdin is None:
                    self._available = False
                    return ""
                payload = json.dumps({"path": str(tmp_path.resolve())}, ensure_ascii=False)
                self._proc.stdin.write(payload + "\n")
                self._proc.stdin.flush()
                raw_line = self._stdout_q.get(timeout=max(0.5, float(timeout_sec)))
                if not raw_line:
                    self._kill_unlocked()
                    self._available = False
                    return ""
                resp = json.loads(raw_line.strip())
                return normalize_ocr_text(str(resp.get("text") or ""))
        except Exception:
            with self._lock:
                self._kill_unlocked()
                self._initialized = False
                self._available = False
            return ""
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def shutdown(self) -> None:
        with self._lock:
            self._kill_unlocked()
            self._available = False
            self._initialized = False


_WINRT_RUNTIME = _WinrtOcrRuntime()
_PS_WORKER = _PowerShellOcrWorker()


def get_local_ocr_status() -> dict[str, Any]:
    """Report zero-VRAM local OCR availability, active backend, and installed recognizer languages."""
    if os.name != "nt":
        return {"available": False, "backend": "none", "languages": []}
    if HAS_WINRT:
        st = _WINRT_RUNTIME.status()
        if st["available"]:
            return st
    return _PS_WORKER.status()


def run_local_ocr(
    image_path_or_pil: str | Path | Image.Image,
    *,
    timeout_sec: float = 5.0,
) -> str:
    """Run zero-VRAM offline local OCR on a file path or PIL image and return normalized text."""
    if os.name != "nt":
        return ""
    if HAS_WINRT and _WINRT_RUNTIME.status()["available"]:
        return _WINRT_RUNTIME.recognize(image_path_or_pil, timeout_sec=timeout_sec)
    if _PS_WORKER.status()["available"]:
        return _PS_WORKER.recognize(image_path_or_pil, timeout_sec=timeout_sec)
    return ""


def shutdown_local_ocr() -> None:
    """Cleanly stop any background OCR runtime or persistent PowerShell worker."""
    _WINRT_RUNTIME.shutdown()
    _PS_WORKER.shutdown()


atexit.register(shutdown_local_ocr)
