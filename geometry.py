# -*- coding: utf-8 -*-
# hands monitor geometry (virtual desktop physical pixels). No windows, threads or files created on import.
# Call set_dpi_awareness() *before* importing uiautomation (Per-Monitor V2).
# profiles/<host>.json placeholder example (\\.\DISPLAYn changes on reconnect, so it is not used as a key):
# {"monitors":[{"id":1,"rect":[-1080,0,1080,1920]},
#              {"id":2,"rect":[0,0,1920,1080]},
#              {"id":3,"rect":[1920,0,1920,1080]}]}
from __future__ import annotations

import ctypes
import json
import os
import socket
import sys

_MAX_STR = 256
_MAX_PROFILE = 65536
_CTXS = (("per_monitor_v2", -4), ("per_monitor", -3), ("system", -2),
         ("unaware", -1), ("unaware_gdiscaled", -5))
_LONG, _DWORD, _UINT, _BOOL = ctypes.c_long, ctypes.c_uint32, ctypes.c_uint, ctypes.c_int
_user32 = _shcore = None


class RECT(ctypes.Structure):
    _fields_ = [("left", _LONG), ("top", _LONG), ("right", _LONG), ("bottom", _LONG)]


class POINT(ctypes.Structure):
    _fields_ = [("x", _LONG), ("y", _LONG)]


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [("cbSize", _DWORD), ("rcMonitor", RECT), ("rcWork", RECT),
                ("dwFlags", _DWORD), ("szDevice", ctypes.c_wchar * 32)]


_ENUMCB = ctypes.WINFUNCTYPE(_BOOL, ctypes.c_void_p, ctypes.c_void_p,
                             ctypes.POINTER(RECT), ctypes.c_ssize_t)


def _apis():
    global _user32, _shcore
    if sys.platform != "win32":
        raise OSError("Windows only")
    if _user32 is None:
        _user32 = ctypes.WinDLL("user32", use_last_error=True)
        _shcore = ctypes.WinDLL("shcore", use_last_error=True)
    return _user32, _shcore


def _fn(dll, name, args, rest):
    fn = getattr(dll, name)
    fn.argtypes, fn.restype = args, rest
    return fn


def _ctx_name(user32, ctx):
    if not ctx:
        return "unknown"
    eq = _fn(user32, "AreDpiAwarenessContextsEqual",
             [ctypes.c_void_p, ctypes.c_void_p], _BOOL)
    for name, val in _CTXS:
        if eq(ctypes.c_void_p(ctx), ctypes.c_void_p(val)):
            return name
    return "unknown"


def set_dpi_awareness():
    """Try Per-Monitor V2. If already declared and it fails, return the current thread context name."""
    user32, _ = _apis()
    _fn(user32, "SetProcessDpiAwarenessContext", [ctypes.c_void_p], _BOOL)(ctypes.c_void_p(-4))
    ctx = _fn(user32, "GetThreadDpiAwarenessContext", [], ctypes.c_void_p)()
    return _ctx_name(user32, ctx)


def _copy_mon(m):
    d = dict(m)
    d["rect"] = [int(v) for v in m["rect"]]
    w = m.get("work")
    if isinstance(w, (list, tuple)) and len(w) == 4:
        d["work"] = [int(v) for v in w]
    if isinstance(d.get("device"), str):
        d["device"] = d["device"][:64]
    return d


def _finger(rect):
    return tuple(int(v) for v in rect)


def _profile_pairs(profile, n):
    """List of (fingerprint, id). None if not a bijection. The device field is not read."""
    if not isinstance(profile, dict) or n <= 0:
        return None
    entries = profile.get("monitors")
    if not isinstance(entries, list) or len(entries) != n:
        return None
    pairs = []
    for e in entries:
        if not isinstance(e, dict):
            return None
        eid = e.get("id")
        if isinstance(eid, bool) or not isinstance(eid, int) or not 1 <= eid <= 64:
            return None
        if isinstance(e.get("rect"), (list, tuple)) and len(e["rect"]) == 4:
            fp = _finger(e["rect"])
        elif all(k in e for k in ("l", "t", "w", "h")):
            fp = (int(e["l"]), int(e["t"]), int(e["w"]), int(e["h"]))
        else:
            return None
        pairs.append((fp, eid))
    if len({f for f, _ in pairs}) != n or len({i for _, i in pairs}) != n:
        return None
    return pairs


def order_monitors(mons, profile):
    """Pure. Without a profile: ids 1..n left-to-right, top-to-bottom. Profile ids only when the fingerprint (l,t,w,h) is a bijection."""
    copies = [_copy_mon(m) for m in mons]
    pairs = _profile_pairs(profile, len(copies))
    by = {}
    for m in copies:
        fp = _finger(m["rect"])
        if fp in by:
            pairs = None
            break
        by[fp] = m
    if pairs is not None and all(fp in by for fp, _ in pairs):
        for fp, eid in pairs:
            by[fp]["id"] = eid
        copies.sort(key=lambda m: m["id"])
        return copies
    copies.sort(key=lambda m: (m["rect"][0], m["rect"][1]))
    for i, m in enumerate(copies, 1):
        m["id"] = i
    return copies


def point_on_monitor(x, y, mons):
    """Half-open [l,l+w)×[t,t+h). None for gaps or off-screen. On overlap, primary first, then smaller id."""
    x, y = int(x), int(y)
    hits = []
    for m in mons:
        l, t, w, h = (int(v) for v in m["rect"])
        if w > 0 and h > 0 and l <= x < l + w and t <= y < t + h:
            hits.append(m)
    if not hits:
        return None
    hits.sort(key=lambda m: (0 if m.get("primary") else 1, int(m.get("id") or 0)))
    return hits[0]


def rect_center(rect):
    """Center of [l,t,w,h] (integer division)."""
    l, t, w, h = (int(v) for v in rect)
    return (l + w // 2, t + h // 2)


def virtual_rect(mons):
    """Bounding [l,t,w,h]. [0,0,0,0] if none."""
    if not mons:
        return [0, 0, 0, 0]
    rs = [tuple(int(v) for v in m["rect"]) for m in mons]
    l, t = min(r[0] for r in rs), min(r[1] for r in rs)
    r, b = max(r[0] + r[2] for r in rs), max(r[1] + r[3] for r in rs)
    return [l, t, r - l, b - t]


def _norm(delta, span):
    # Left/top pixel=0, last pixel (span-1)=65535. Out-of-range values are clamped to 0..65535.
    if span <= 1:
        return 0
    num, den = int(delta) * 65535, span - 1
    q = num // den if num >= 0 else -((-num) // den)
    return 0 if q < 0 else 65535 if q > 65535 else int(q)


def to_absolute(x, y, virt):
    """MOUSEEVENTF_VIRTUALDESK normalized 0..65535."""
    l, t, w, h = (int(v) for v in virt)
    return (_norm(int(x) - l, w), _norm(int(y) - t, h))


def from_absolute(ax, ay, virt):
    """Inverse of to_absolute (quantization error <=1px). For round-trip checks."""
    l, t, w, h = (int(v) for v in virt)
    ax, ay = max(0, min(65535, int(ax))), max(0, min(65535, int(ay)))
    x = l if w <= 1 else l + ax * (w - 1) // 65535
    y = t if h <= 1 else t + ay * (h - 1) // 65535
    return (int(x), int(y))


def image_to_screen(ix, iy, shot):
    """screen = origin + image/scale. scale is image pixels / screen pixels (1 means 1:1)."""
    scale = float(shot["scale"])
    if scale <= 0:
        raise ValueError("scale")
    ox, oy = shot["origin"]
    return (int(round(float(ox) + float(ix) / scale)),
            int(round(float(oy) + float(iy) / scale)))


def _mon_dpi(user32, shcore, hwnd):
    rc = RECT()
    ok = _fn(user32, "GetWindowRect", [ctypes.c_void_p, ctypes.POINTER(RECT)], _BOOL)
    if not ok(ctypes.c_void_p(hwnd), ctypes.byref(rc)):
        return None
    pt = POINT(int(rc.left + rc.right) // 2, int(rc.top + rc.bottom) // 2)
    hmon = _fn(user32, "MonitorFromPoint", [POINT, _DWORD], ctypes.c_void_p)(pt, 0)
    if not hmon:
        return None  # do not guess if the center is on no monitor
    dx, dy = _UINT(), _UINT()
    g = _fn(shcore, "GetDpiForMonitor",
            [ctypes.c_void_p, _DWORD, ctypes.POINTER(_UINT), ctypes.POINTER(_UINT)], ctypes.c_long)
    if g(hmon, 0, ctypes.byref(dx), ctypes.byref(dy)) != 0 or not dx.value:
        return None
    return int(dx.value)


def client_point(hwnd, x, y):
    """Screen physical point -> target window PostMessage logical client coordinates. None if unknown.

    The ScreenToClient result is treated as physical pixels only when the calling thread is per-monitor (v2).
    PM/V2 targets unchanged; unaware x96/monitor DPI; system xsystem DPI/monitor DPI.
    """
    if not hwnd:
        return None
    user32, shcore = _apis()
    ours = _ctx_name(user32, _fn(user32, "GetThreadDpiAwarenessContext", [], ctypes.c_void_p)())
    if ours not in ("per_monitor", "per_monitor_v2"):
        return None
    gw = _fn(user32, "GetWindowDpiAwarenessContext", [ctypes.c_void_p], ctypes.c_void_p)
    theirs = _ctx_name(user32, gw(ctypes.c_void_p(int(hwnd))))
    if theirs == "unknown":
        return None
    pt = POINT(int(x), int(y))
    s2c = _fn(user32, "ScreenToClient", [ctypes.c_void_p, ctypes.POINTER(POINT)], _BOOL)
    if not s2c(ctypes.c_void_p(int(hwnd)), ctypes.byref(pt)):
        return None
    if theirs in ("per_monitor", "per_monitor_v2"):
        return (int(pt.x), int(pt.y))
    mdpi = _mon_dpi(user32, shcore, int(hwnd))
    if not mdpi:
        return None
    if theirs == "system":
        sdpi = int(_fn(user32, "GetDpiForSystem", [], _UINT)() or 0)
        if sdpi <= 0:
            return None
        return (int(round(pt.x * sdpi / mdpi)), int(round(pt.y * sdpi / mdpi)))
    if theirs in ("unaware", "unaware_gdiscaled"):
        return (int(round(pt.x * 96 / mdpi)), int(round(pt.y * 96 / mdpi)))
    return None


def load_profile():
    """profiles/<lowercase hostname>.json next to this file (or in $HANDS_BASE/profiles). None if missing or corrupt."""
    key = "".join(c for c in socket.gethostname().lower()[:128]
                  if c.isascii() and (c.isalnum() or c in "._-"))[:64]
    if not key:
        return None
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "profiles", key + ".json")
    env = os.environ.get("HANDS_BASE", "").strip()
    path = os.path.join(env, "profiles", key + ".json") if env and os.path.isfile(os.path.join(env, "profiles", key + ".json")) else here
    try:
        if not os.path.isfile(path) or os.path.getsize(path) > _MAX_PROFILE:
            return None
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError, UnicodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    # Cap on external strings. Values used in the fingerprint are numbers.
    for k, v in list(data.items()):
        if isinstance(v, str):
            data[k] = v[:_MAX_STR]
    return data


def monitors():
    """[{id, device, rect:[l,t,w,h], work, dpi, scale, orientation, primary}]. work is also [l,t,w,h]."""
    user32, shcore = _apis()
    found = []

    @_ENUMCB
    def _cb(hmon, _hdc, _rc, _data):
        try:
            info = MONITORINFOEXW()
            info.cbSize = ctypes.sizeof(MONITORINFOEXW)
            gmi = _fn(user32, "GetMonitorInfoW", [ctypes.c_void_p, ctypes.c_void_p], _BOOL)
            if not gmi(hmon, ctypes.byref(info)):
                return 1
            rc, rw = info.rcMonitor, info.rcWork
            rect = [int(rc.left), int(rc.top), int(rc.right - rc.left), int(rc.bottom - rc.top)]
            work = [int(rw.left), int(rw.top), int(rw.right - rw.left), int(rw.bottom - rw.top)]
            dx, dy = _UINT(96), _UINT(96)
            g = _fn(shcore, "GetDpiForMonitor",
                    [ctypes.c_void_p, _DWORD, ctypes.POINTER(_UINT), ctypes.POINTER(_UINT)],
                    ctypes.c_long)
            dpi = int(dx.value) if g(hmon, 0, ctypes.byref(dx), ctypes.byref(dy)) == 0 and dx.value else 96
            if dpi <= 0:
                dpi = 96
            w, h = rect[2], rect[3]
            found.append({
                "id": 0,
                "device": str(info.szDevice).split("\x00", 1)[0][:64],
                "rect": rect, "work": work, "dpi": dpi, "scale": dpi / 96.0,
                "orientation": "landscape" if w >= h else "portrait",  # square counts as landscape
                "primary": bool(info.dwFlags & 1),
            })
        except Exception:
            return 1
        return 1

    _fn(user32, "EnumDisplayMonitors",
        [ctypes.c_void_p, ctypes.c_void_p, _ENUMCB, ctypes.c_ssize_t], _BOOL)(None, None, _cb, 0)
    if not found:
        raise OSError("Failed to enumerate monitors")
    return order_monitors(found, load_profile())


def selftest():
    """Mock 3 monitors (left portrait 1080x1920 at negative x + 2 landscape). Does not call Win32 or files."""
    mons = [
        {"id": 0, "device": r"\\.\DISPLAY9", "rect": [1920, 0, 1920, 1080],
         "work": [1920, 0, 1920, 1040], "dpi": 96, "scale": 1.0,
         "orientation": "landscape", "primary": False},
        {"id": 0, "device": r"\\.\DISPLAY1", "rect": [-1080, 0, 1080, 1920],
         "work": [-1080, 0, 1080, 1920], "dpi": 96, "scale": 1.0,
         "orientation": "portrait", "primary": False},
        {"id": 0, "device": r"\\.\DISPLAY2", "rect": [0, 0, 1920, 1080],
         "work": [0, 0, 1920, 1040], "dpi": 120, "scale": 1.25,
         "orientation": "landscape", "primary": True},
    ]
    ordered = order_monitors(mons, None)
    assert [m["id"] for m in ordered] == [1, 2, 3]
    assert ordered[0]["rect"] == [-1080, 0, 1080, 1920] and mons[0]["id"] == 0
    assert point_on_monitor(-1080, 0, ordered)["id"] == 1
    assert point_on_monitor(-1, 1919, ordered)["id"] == 1
    assert point_on_monitor(0, 0, ordered)["id"] == 2
    assert point_on_monitor(1919, 1079, ordered)["id"] == 2
    assert point_on_monitor(1920, 0, ordered)["id"] == 3
    assert point_on_monitor(3839, 1079, ordered)["id"] == 3
    assert point_on_monitor(3840, 0, ordered) is None
    assert point_on_monitor(100, 1500, ordered) is None  # gap inside the virtual rectangle
    assert point_on_monitor(-1081, 10, ordered) is None
    assert point_on_monitor(-1080, 1920, ordered) is None
    virt = virtual_rect(ordered)
    assert virt == [-1080, 0, 4920, 1920]
    assert to_absolute(-1080, 0, virt) == (0, 0)
    assert to_absolute(3839, 1919, virt) == (65535, 65535)
    assert to_absolute(-200, -100, [-200, -100, 1000, 500]) == (0, 0)
    assert to_absolute(799, 399, [-200, -100, 1000, 500]) == (65535, 65535)
    for x, y in ((-1080, 0), (-540, 960), (0, 0), (100, 1500), (3839, 1919), (2000, 10)):
        rx, ry = from_absolute(*to_absolute(x, y, virt), virt)
        assert abs(rx - x) <= 1 and abs(ry - y) <= 1, (x, y, rx, ry)
    assert rect_center([-1080, 0, 1080, 1920]) == (-540, 960)
    shot = {"origin": [-1080, 0], "scale": 2}
    assert image_to_screen(0, 0, {"origin": [-1080, 0], "scale": 1}) == (-1080, 0)
    assert image_to_screen(200, 100, shot) == (-980, 50)
    prof = {"monitors": [{"id": 9, "rect": [-1080, 0, 1080, 1920]},
                         {"id": 3, "rect": [0, 0, 1920, 1080]},
                         {"id": 4, "rect": [1920, 0, 1920, 1080]}]}
    hit = order_monitors(mons, prof)
    assert [m["id"] for m in hit] == [3, 4, 9] and hit[2]["device"].endswith("DISPLAY1")
    bad = {"monitors": [{"id": 1, "rect": [0, 0, 800, 600]}]}
    assert [m["id"] for m in order_monitors(mons, bad)] == [1, 2, 3]
    assert virtual_rect([]) == [0, 0, 0, 0] and point_on_monitor(0, 0, []) is None
    print("geometry selftest OK")


if __name__ == "__main__":
    selftest()
