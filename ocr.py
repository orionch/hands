# -*- coding: utf-8 -*-
"""ocr.py — Windows.Media.Ocr resident worker client. Importing alone does not start it."""

import json
import os
import queue
import subprocess
import tempfile
import threading
import time
from PIL import Image

_PS51 = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
_CREATE_NO_WINDOW = 0x08000000
_MAX_EDGE = 8000
_TEXT_MAX = 400
_NAME_MAX = 80
_LINE_MAX = 300


class _Dead(Exception):
    """The worker died or timed out. Restarted at most once per call."""


def _default_worker():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "ocr_worker.ps1")


def _one_line(text, maxlen):
    if not isinstance(text, str):
        return ""
    chars = []
    for ch in text:
        o = ord(ch)
        chars.append(" " if o < 32 or o == 127 else ch)
    s = " ".join("".join(chars).split())
    if len(s) > maxlen:
        s = s[:maxlen]
    return s


def _fallback_clean(text, maxlen):
    s = _one_line(text, 100000)
    s = s.replace("[", "⟦").replace("]", "⟧")
    if len(s) > maxlen:
        s = s[: max(0, maxlen - 1)] + "…"
    return s


def _clean_label(text, maxlen):
    try:
        import fmtutil
    except ImportError:
        return _fallback_clean(text, maxlen)
    return fmtutil.clean(text, maxlen)


def _inv_rect(rect, inv):
    if not isinstance(rect, (list, tuple)) or len(rect) != 4:
        return None
    try:
        l, t, w, h = (float(x) for x in rect)
    except (TypeError, ValueError):
        return None
    l = int(round(l * inv))
    t = int(round(t * inv))
    w = int(round(w * inv))
    h = int(round(h * inv))
    if l < 0:
        l = 0
    if t < 0:
        t = 0
    if w < 1 or h < 1:
        return None
    return [l, t, w, h]


def _parse_worker_line(line):
    if not isinstance(line, str):
        raise _Dead("empty")
    line = line.lstrip("\ufeff").strip()
    if not line:
        raise _Dead("empty")
    if len(line) > 1_500_000:
        raise RuntimeError("ocr response too long")
    try:
        obj = json.loads(line)
    except json.JSONDecodeError as exc:
        raise _Dead("bad json") from exc
    if not isinstance(obj, dict):
        raise _Dead("not object")
    if obj.get("ok") is not True:
        err = obj.get("error")
        if not isinstance(err, str) or not err:
            err = "ocr_fail"
        raise RuntimeError(err[:200])
    if not isinstance(obj.get("lines"), list):
        raise RuntimeError("no lines")
    return obj


def _image_lines(obj, scale):
    """Divide worker coordinates (upscaled PNG) back to original image pixels."""
    inv = 1.0 / float(scale)
    lines = obj.get("lines") if isinstance(obj, dict) else None
    if not isinstance(lines, list):
        raise RuntimeError("no lines")
    out = []
    for ln in lines:
        if len(out) >= _LINE_MAX:
            break
        if not isinstance(ln, dict):
            continue
        text = _one_line(ln.get("text"), _TEXT_MAX)
        rect = _inv_rect(ln.get("rect"), inv)
        if not text or rect is None:
            continue
        out.append({"text": text, "rect": rect})
    return out


def _norm_scale(scale):
    if isinstance(scale, bool) or not isinstance(scale, (int, float)):
        raise ValueError("scale")
    scale = float(scale)
    if scale < 1.0 or scale > 4.0:
        raise ValueError("scale")
    return scale


def _to_rgb(img):
    if img.mode == "RGB":
        return img
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in getattr(img, "info", {})):
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        return bg
    return img.convert("RGB")


def _tmp_dir():
    root = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    path = os.path.join(root, "hands", "tmp")
    os.makedirs(path, exist_ok=True)
    return path


def _write_scaled_png(pil_img, scale):
    size = getattr(pil_img, "size", None)
    if not size or len(size) != 2:
        raise ValueError("image")
    w, h = int(size[0]), int(size[1])
    if w < 1 or h < 1 or w > _MAX_EDGE or h > _MAX_EDGE:
        raise ValueError("image size")
    nw = max(1, int(round(w * scale)))
    nh = max(1, int(round(h * scale)))
    if nw > _MAX_EDGE or nh > _MAX_EDGE:
        raise ValueError("scaled size")
    img = _to_rgb(pil_img)
    if (nw, nh) != (w, h):
        resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
        img = img.resize((nw, nh), resample)
    buf = __import__("io").BytesIO()
    img.save(buf, format="PNG")
    data = buf.getvalue()
    final = os.path.join(_tmp_dir(), "ocr_%d_%d.png" % (os.getpid(), time.time_ns()))
    tmp = final + ".tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, final)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return final


def _unlink_quiet(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _kill_proc(proc):
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.kill()
    except Exception:
        pass
    try:
        proc.wait(timeout=2)
    except Exception:
        pass


def _read_stdout_line(proc, timeout):
    box = queue.Queue(maxsize=1)

    def _target():
        try:
            box.put(proc.stdout.readline())
        except Exception as exc:
            box.put(exc)

    threading.Thread(target=_target, name="hands-ocr-read", daemon=True).start()
    try:
        item = box.get(timeout=timeout)
    except queue.Empty:
        _kill_proc(proc)
        raise _Dead("timeout")
    if isinstance(item, Exception):
        raise _Dead("read_fail")
    if not item:
        raise _Dead("eof")
    return item


class Ocr:
    """Lazily started OCR. recognize coordinates are original image pixels. Default timeout 20 s (includes WinRT cold start)."""

    def __init__(self, timeout=20.0, worker_path=None):
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise ValueError("timeout")
        timeout = float(timeout)
        if timeout <= 0 or timeout > 120:
            raise ValueError("timeout")
        self.timeout = timeout
        self.worker_path = os.path.abspath(worker_path or _default_worker())
        self._proc = None
        self._lock = threading.Lock()

    def _shutdown(self):
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=1.0)
            return
        except Exception:
            pass
        _kill_proc(proc)

    def close(self):
        with self._lock:
            self._shutdown()

    def _spawn(self):
        self._shutdown()
        if not os.path.isfile(self.worker_path):
            raise RuntimeError("worker missing")
        ps = _PS51 if os.path.isfile(_PS51) else "powershell.exe"
        flags = getattr(subprocess, "CREATE_NO_WINDOW", _CREATE_NO_WINDOW)
        # Fixed path to Windows PowerShell 5.1, not pwsh 7.
        self._proc = subprocess.Popen(
            [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", self.worker_path, str(os.getpid())],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )

    def _ensure(self):
        if self._proc is not None and self._proc.poll() is None:
            return
        self._spawn()

    def _transact(self, path):
        proc = self._proc
        if proc is None or proc.poll() is not None:
            raise _Dead("not_running")
        try:
            proc.stdin.write(path + "\n")
            proc.stdin.flush()
        except Exception as exc:
            raise _Dead("write_fail") from exc
        line = _read_stdout_line(proc, self.timeout)
        return _parse_worker_line(line)

    def _recognize_locked(self, path, scale):
        last = None
        for attempt in (1, 2):
            try:
                self._ensure()
                obj = self._transact(path)
                return _image_lines(obj, scale)
            except _Dead as exc:
                last = exc
                self._shutdown()
                if attempt == 2:
                    raise RuntimeError("ocr worker dead") from exc
        raise RuntimeError("ocr worker dead") from last

    def recognize(self, pil_img, scale=2):
        scale = _norm_scale(scale)
        path = _write_scaled_png(pil_img, scale)
        if "\n" in path or "\r" in path:
            _unlink_quiet(path)
            raise ValueError("path")
        try:
            with self._lock:
                return self._recognize_locked(path, scale)
        finally:
            _unlink_quiet(path)

    @staticmethod
    def to_elements(lines, shot):
        """OCR lines to Element. geometry.image_to_screen(x, y, shot) -> (physical x, physical y). n is assigned by the daemon."""
        import geometry

        if not isinstance(lines, list):
            raise ValueError("lines")
        if shot is None:
            raise ValueError("shot")
        out = []
        for ln in lines:
            if len(out) >= 200:
                break
            if not isinstance(ln, dict):
                continue
            text = ln.get("text")
            if not isinstance(text, str):
                continue
            rect = ln.get("rect")
            if not isinstance(rect, (list, tuple)) or len(rect) != 4:
                continue
            try:
                l, t, w, h = (int(v) for v in rect)
            except (TypeError, ValueError):
                continue
            if w < 1 or h < 1:
                continue
            name = _clean_label(text, _NAME_MAX)
            if not isinstance(name, str):
                name = _fallback_clean(str(name), _NAME_MAX)
            if not name:
                continue
            x1, y1 = geometry.image_to_screen(l, t, shot)
            x2, y2 = geometry.image_to_screen(l + w, t + h, shot)
            pl = int(round(min(x1, y1 and x1, x2)))
            # Do not clip a negative monitor origin.
            pl = int(round(min(float(x1), float(x2))))
            pt = int(round(min(float(y1), float(y2))))
            pw = int(round(abs(float(x2) - float(x1))))
            ph = int(round(abs(float(y2) - float(y1))))
            if pw < 1 or ph < 1:
                continue
            out.append({
                "n": 0,
                "type": "O",
                "name": name,
                "value": "",
                "aid": "",
                "rid": [],
                "rect": [pl, pt, pw, ph],
                "src": "ocr",
                "enabled": True,
                "password": False,
                "patterns": [],
                "depth": 0,
            })
        return out


def selftest():
    raw = '{"ok":true,"lines":[{"text":"abc","rect":[10,20,30,40],"words":[{"text":"ab","rect":[10,20,16,40]}]}]}'
    got = _image_lines(_parse_worker_line(raw), 2)
    assert got == [{"text": "abc", "rect": [5, 10, 15, 20]}], got
    raw2 = '{"ok":true,"lines":[{"text":"ab","rect":[2,4,6,8],"words":[]}]}'
    assert _image_lines(_parse_worker_line(raw2), 1) == [{"text": "ab", "rect": [2, 4, 6, 8]}]
    assert _image_lines({"lines": [{"text": "a[b]", "rect": [4, 6, 8, 10]}]}, 2) == [
        {"text": "a[b]", "rect": [2, 3, 4, 5]}
    ]
    assert _image_lines({"lines": [{"text": "a\nb", "rect": [1, 1, 2, 2]}]}, 1) == [
        {"text": "a b", "rect": [1, 1, 2, 2]}
    ]
    assert _image_lines({"lines": [{"text": "x", "rect": [0, 0, 0, 3]}]}, 1) == []
    assert _inv_rect([10, 20, 30, 40], 0.5) == [5, 10, 15, 20]
    try:
        _parse_worker_line('{"ok":false,"error":"no_engine"}')
        raise AssertionError("false ok")
    except RuntimeError as exc:
        assert "no_engine" in str(exc)
    try:
        _parse_worker_line("NOT JSON")
        raise AssertionError("bad json")
    except _Dead:
        pass
    print("selftest OK")


if __name__ == "__main__":
    selftest()
