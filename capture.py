"""hands capture. PrintWindow (flag 3) first; mss if the whole image is one solid color.

Importing creates no windows, threads or files. On-screen text is never printed.
"""
from __future__ import annotations

import io
import json
import os
import tempfile
import time

from PIL import Image, ImageDraw

_PW = 3  # spec: PW_CLIENTONLY|PW_RENDERFULLCONTENT
_MAX = 8192
_BLACK = 12  # channel maximum; at or below this the pixel is nearly pure black
_GRID = 8
_RATIO = 0.15
_KEEP = 200


class CaptureError(Exception):
    """Short reason code."""


def is_solid_color(img: Image.Image) -> bool:
    """Solid if every pixel is one color (a downscaled sample misses small text)."""
    rgb = img.convert("RGB")
    if rgb.width < 1 or rgb.height < 1:
        return True
    got = rgb.getcolors(maxcolors=2)
    return bool(got) and len(got) == 1


def is_partial_black(img: Image.Image) -> bool:
    """True if the largest 4-connected component of pure-black cells (8x8) covers 15% or more of the area."""
    rgb = img.convert("RGB")
    w, h = rgb.size
    if w < 1 or h < 1:
        return False
    g, n = _GRID, _GRID * _GRID
    cell = [False] * n
    for i in range(n):
        gy, gx = divmod(i, g)
        box = (gx * w // g, gy * h // g, (gx + 1) * w // g, (gy + 1) * h // g)
        if box[2] > box[0] and box[3] > box[1] and all(
            mx <= _BLACK for _, mx in rgb.crop(box).getextrema()
        ):
            cell[i] = True
    seen, best = [False] * n, 0
    for i in range(n):
        if not cell[i] or seen[i]:
            continue
        stack, seen[i], area = [i], True, 0
        while stack:
            y, x = divmod(stack.pop(), g)
            area += 1
            for ny, nx in ((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)):
                j = ny * g + nx
                if 0 <= ny < g and 0 <= nx < g and cell[j] and not seen[j]:
                    seen[j] = True
                    stack.append(j)
        best = max(best, area)
    return best / float(n) >= _RATIO


def sample_points(left: int, top: int, width: int, height: int) -> list[tuple[int, int]]:
    """Inner 3x3 grid (1/6, 1/2, 5/6). Negative virtual coordinates allowed."""
    left, top, width, height = int(left), int(top), int(width), int(height)
    pts = []
    for iy in range(3):
        for ix in range(3):
            x = int(round(left + width * (2 * ix + 1) / 6.0))
            y = int(round(top + height * (2 * iy + 1) / 6.0))
            if width > 0:
                x = min(max(x, left), left + width - 1)
            if height > 0:
                y = min(max(y, top), top + height - 1)
            pts.append((x, y))
    return pts


def _box4(region):
    if region is None:
        return None
    if not isinstance(region, (list, tuple)) or len(region) != 4:
        raise CaptureError("bad_region")
    try:
        l, t, w, h = (int(v) for v in region)
    except (TypeError, ValueError):
        raise CaptureError("bad_region")
    if min(w, h) <= 0 or max(w, h) > _MAX or max(abs(l), abs(t)) > 10**6:
        raise CaptureError("bad_region")
    return l, t, w, h


def _intersect(a, b):
    l, t = max(a[0], b[0]), max(a[1], b[1])
    r, bt = min(a[0] + a[2], b[0] + b[2]), min(a[1] + a[3], b[1] + b[3])
    return (l, t, r - l, bt - t) if r > l and bt > t else None


def _print_window(hwnd: int, width: int, height: int):
    """None on failure. GDI handles are released in finally."""
    import ctypes
    import win32gui
    import win32ui

    if not (0 < width <= _MAX and 0 < height <= _MAX):
        return None
    dc = mfc = mem = bmp = None
    try:
        dc = win32gui.GetWindowDC(hwnd)
        mfc = win32ui.CreateDCFromHandle(dc)
        mem = mfc.CreateCompatibleDC()
        bmp = win32ui.CreateBitmap()
        bmp.CreateCompatibleBitmap(mfc, int(width), int(height))
        old = mem.SelectObject(bmp)
        try:
            ok = ctypes.windll.user32.PrintWindow(int(hwnd), int(mem.GetSafeHdc()), _PW)
        finally:
            mem.SelectObject(old)
        if not ok:
            return None
        info = bmp.GetInfo()
        raw = bmp.GetBitmapBits(True)
        img = Image.frombuffer(
            "RGB", (int(info["bmWidth"]), int(info["bmHeight"])), raw, "raw", "BGRX", 0, 1
        ).copy()
        return img if img.width > 0 and img.height > 0 else None
    except Exception:
        return None
    finally:
        for fn in (
            lambda: bmp is not None and win32gui.DeleteObject(bmp.GetHandle()),
            lambda: mem is not None and mem.DeleteDC(),
            lambda: mfc is not None and mfc.DeleteDC(),
            lambda: dc and win32gui.ReleaseDC(hwnd, dc),
        ):
            try:
                fn()
            except Exception:
                pass


def _mss_grab(left, top, width, height) -> Image.Image:
    import mss

    with mss.mss() as sct:
        shot = sct.grab({"left": int(left), "top": int(top), "width": int(width), "height": int(height)})
    return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")


def _covered(hwnd, left, top, width, height) -> bool:
    """Occluded if any of the 9 points is not the root window. No OCR when occluded."""
    import win32con
    import win32gui

    try:
        root = int(win32gui.GetAncestor(hwnd, win32con.GA_ROOT) or hwnd)
    except Exception:
        root = int(hwnd)
    for x, y in sample_points(left, top, width, height):
        try:
            hit = win32gui.WindowFromPoint((int(x), int(y)))
            topw = int(win32gui.GetAncestor(hit, win32con.GA_ROOT) or hit) if hit else 0
        except Exception:
            return True
        if topw != root:
            return True
    return False


def _crop_to(img, win_xy, box):
    l, t = int(box[0] - win_xy[0]), int(box[1] - win_xy[1])
    r, b = l + int(box[2]), t + int(box[3])
    l, t, r, b = max(0, l), max(0, t), min(img.width, r), min(img.height, b)
    if r <= l or b <= t:
        raise CaptureError("empty")
    return img.crop((l, t, r, b))


def grab(hwnd, region=None, method: str = "auto") -> dict:
    """CaptureError('minimized') if minimized. region is virtual-screen physical pixels [x,y,w,h]."""
    if method not in ("auto", "window", "screen"):
        raise CaptureError("bad_method")
    try:
        hwnd = int(hwnd)
    except (TypeError, ValueError):
        raise CaptureError("bad_hwnd")
    import win32gui  # DPI: the caller has already converted to physical coordinates.

    if not win32gui.IsWindow(hwnd):
        raise CaptureError("bad_hwnd")
    if win32gui.IsIconic(hwnd):
        raise CaptureError("minimized")
    wl, wt, wr, wb = win32gui.GetWindowRect(hwnd)
    wl, wt, ww, wh = int(wl), int(wt), int(wr - wl), int(wb - wt)
    if ww <= 0 or wh <= 0:
        raise CaptureError("empty")
    if ww > _MAX or wh > _MAX:
        raise CaptureError("too_big")
    reg = _box4(region)
    box = _intersect((wl, wt, ww, wh), reg) if reg else (wl, wt, ww, wh)
    if not box:
        raise CaptureError("empty")
    img = how = None
    if method != "screen":
        # PW_CLIENTONLY draws the client area from bitmap (0,0). Origin and size are aligned to the client too
        # (using the window-border origin shifts @x,y clicks by the border and title bar, measured (-4,-28)).
        try:
            cl, ct = win32gui.ClientToScreen(hwnd, (0, 0))
            _l, _t, cw, ch = win32gui.GetClientRect(hwnd)
            cbase = (int(cl), int(ct), int(cw), int(ch))
        except Exception:
            cbase = None
        cbox = None
        if cbase and cbase[2] > 0 and cbase[3] > 0:
            cbox = _intersect(cbase, reg) if reg else cbase
        full = _print_window(hwnd, cbase[2], cbase[3]) if cbox else None
        # Solid-color check happens before cropping. A black viewport alone does not trigger screen capture.
        if full is not None and not (method == "auto" and is_solid_color(full)):
            img = full if reg is None else _crop_to(full, cbase[:2], cbox)
            how = "window"
            box = cbox
        elif method == "window":
            raise CaptureError("printwindow")
    if how is None:
        img, how = _mss_grab(*box), "screen"
    return {
        "img": img,
        "origin": [int(box[0]), int(box[1])],
        "scale": 1.0,
        "how": how,
        "covered": _covered(hwnd, *box) if how == "screen" else False,
        "partial_black": is_partial_black(img),
    }


def _shots_dir() -> str:
    root = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    path = os.path.join(root, "hands", "shots")
    os.makedirs(path, exist_ok=True)
    return path


def _atomic(path: str, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(prefix="._", suffix=".tmp", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _prune(directory: str) -> None:
    paths = [os.path.join(directory, n) for n in os.listdir(directory) if n.lower().endswith(".webp")]
    if len(paths) <= _KEEP:
        return
    paths.sort(key=os.path.getmtime)
    for p in paths[: len(paths) - _KEEP]:
        for q in (p, os.path.splitext(p)[0] + ".json"):
            try:
                if os.path.exists(q):
                    os.remove(q)
            except OSError:
                pass


def save_crop(result: dict, region=None, width: int = 800, quality: int = 70) -> dict:
    """webp + metadata. region is image pixels. scale = downscale factor, screen = origin + px/scale."""
    img = result.get("img") if isinstance(result, dict) else None
    if not isinstance(img, Image.Image):
        raise CaptureError("bad_result")
    try:
        origin = [float(result["origin"][0]), float(result["origin"][1])]
        scale = float(result.get("scale", 1.0) or 1.0)
        width, quality = int(width), int(quality)
    except (KeyError, TypeError, ValueError, IndexError):
        raise CaptureError("bad_result")
    if scale <= 0:
        raise CaptureError("bad_result")
    quality = min(100, max(1, quality))
    reg = _box4(region)
    if reg:
        l, t, w, h = reg
        l, t = max(0, min(l, img.width)), max(0, min(t, img.height))
        r, btm = max(l, min(img.width, l + w)), max(t, min(img.height, t + h))
        if r <= l or btm <= t:
            raise CaptureError("empty")
        img = img.crop((l, t, r, btm))
        origin[0] += l / scale
        origin[1] += t / scale
    if 1 <= width < img.width:
        nh = max(1, int(round(img.height * width / float(img.width))))
        scale *= width / float(img.width)
        img = img.resize((width, nh), Image.Resampling.LANCZOS)
    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGB")
    directory = _shots_dir()
    stem = f"s{time.time_ns()}"
    final = os.path.join(directory, stem + ".webp")
    buf = io.BytesIO()
    img.save(buf, format="WEBP", quality=quality)
    _atomic(final, buf.getvalue())
    how = result.get("how")
    meta = {
        "origin": origin,
        "scale": scale,
        "w": img.width,
        "h": img.height,
        "how": how if isinstance(how, str) and len(how) <= 16 else None,
        "covered": bool(result.get("covered")),
        "partial_black": bool(result.get("partial_black")),
    }
    _atomic(os.path.join(directory, stem + ".json"), json.dumps(meta).encode("utf-8"))
    _prune(directory)
    return {
        "path": final,
        "w": img.width,
        "h": img.height,
        "kb": round(os.path.getsize(final) / 1024.0, 1),
        "est_tokens": img.width * img.height / 750.0,
        "scale": scale,
        "origin": origin,
    }


def selftest() -> None:
    """Solid, partial-black and sample points on synthetic images. No windows or GDI."""
    assert is_solid_color(Image.new("RGB", (48, 36), (180, 0, 0)))
    mix = Image.new("RGB", (48, 36), (180, 0, 0))
    mix.putpixel((10, 10), (0, 255, 0))
    assert not is_solid_color(mix)
    assert not is_partial_black(Image.new("RGB", (80, 80), (255, 255, 255)))
    assert is_partial_black(Image.new("RGB", (80, 80), (0, 0, 0)))
    assert not is_partial_black(Image.new("RGB", (80, 80), (13, 13, 13)))
    cad = Image.new("RGB", (80, 80), (230, 230, 230))
    ImageDraw.Draw(cad).rectangle((40, 0, 79, 79), fill=(0, 0, 0))
    assert is_partial_black(cad)
    tiny = Image.new("RGB", (80, 80), (230, 230, 230))
    ImageDraw.Draw(tiny).rectangle((0, 0, 9, 9), fill=(0, 0, 0))
    assert not is_partial_black(tiny)
    pts = sample_points(0, 0, 60, 60)
    assert (pts[0], pts[4], pts[8], len(set(pts))) == ((10, 10), (30, 30), (50, 50), 9)
    neg = sample_points(-30, -9, 60, 30)
    assert len(neg) == 9 and all(-30 <= x < 30 and -9 <= y < 21 for x, y in neg)
    assert _intersect((0, 0, 10, 10), (20, 20, 5, 5)) is None
    assert _intersect((-20, -10, 40, 30), (0, 0, 10, 10)) == (0, 0, 10, 10)
    print("selftest OK")


if __name__ == "__main__":
    selftest()
