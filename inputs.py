# -*- coding: utf-8 -*-
"""Low-level input. Importing alone creates no windows, threads or files."""
import ctypes
from ctypes import wintypes
ULONG_PTR = ctypes.c_size_t
_MAX_SPEC, _MAX_TEXT, _BUNDLE = 64, 4096, 8
_injected_tick = None
_API = None
_MOVE, _ABS, _VDESK, _WHEEL = 0x0001, 0x8000, 0x4000, 0x0800
_LDOWN, _LUP, _RUP, _MUP = 0x0002, 0x0004, 0x0010, 0x0040
_BTN = {"left": (_LDOWN, _LUP), "right": (0x0008, 0x0010), "middle": (0x0020, 0x0040)}
_MODS = (0x10, 0x11, 0x12, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5)
class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]
class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]
class INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]
    _anonymous_ = ("_u",)
    _fields_ = [("type", wintypes.DWORD), ("_u", _U)]
class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]
class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]
class TOKEN_ELEVATION(ctypes.Structure):
    _fields_ = [("TokenIsElevated", wintypes.DWORD)]
def _vk_table():
    t = {"ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "lwin": 0x5B,
         "rwin": 0x5C, "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B,
         "space": 0x20, "backspace": 0x08, "back": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D,
         "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22, "pgup": 0x21, "pgdn": 0x22,
         "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27, "capslock": 0x14, "numlock": 0x90,
         "scrolllock": 0x91, "printscreen": 0x2C, "prtsc": 0x2C, "pause": 0x13, "apps": 0x5D}
    t.update({"f%d" % i: 0x6F + i for i in range(1, 25)})
    t.update({c: ord(c.upper()) for c in "abcdefghijklmnopqrstuvwxyz0123456789"})
    return t
_VK = _vk_table()
def _apis():
    global _API
    if _API:
        return _API
    u, k = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    a = ctypes.WinDLL("advapi32", use_last_error=True)
    H, D, B, UI, HD = wintypes.HWND, wintypes.DWORD, wintypes.BOOL, wintypes.UINT, wintypes.HANDLE
    P, V, C = ctypes.POINTER, ctypes.c_void_p, ctypes.c_int
    rows = [
        (u.SendInput, (UI, P(INPUT), C), UI), (u.GetForegroundWindow, (), H),
        (u.SetForegroundWindow, (H,), B), (u.BringWindowToTop, (H,), B), (u.IsIconic, (H,), B),
        (u.ShowWindow, (H, C), B), (u.WindowFromPoint, (POINT,), H), (u.GetAncestor, (H, UI), H),
        (u.GetWindow, (H, UI), H), (u.PostMessageW, (H, UI, wintypes.WPARAM, wintypes.LPARAM), B),
        (u.GetWindowThreadProcessId, (H, P(D)), D), (u.AttachThreadInput, (D, D, B), B),
        (u.GetAsyncKeyState, (C,), wintypes.SHORT), (u.GetLastInputInfo, (P(LASTINPUTINFO),), B),
        (u.OpenInputDesktop, (D, B, D), HD), (u.CloseDesktop, (HD,), B),
        (u.GetUserObjectInformationW, (HD, C, V, D, P(D)), B), (k.GetTickCount, (), D),
        (k.GetCurrentThreadId, (), D), (k.GetCurrentProcess, (), HD), (k.OpenProcess, (D, B, D), HD),
        (k.CloseHandle, (HD,), B), (a.OpenProcessToken, (HD, D, P(HD)), B),
        (a.GetTokenInformation, (HD, C, V, D, P(D)), B)]
    for fn, at, rt in rows:
        fn.argtypes, fn.restype = at, rt
    _API = (u, k, a)
    return _API
def mark_injected():
    global _injected_tick
    _injected_tick = int(_apis()[1].GetTickCount()) & 0xFFFFFFFF
def _send(items):
    u, _, _ = _apis()
    n = len(items)
    sent = int(u.SendInput(n, (INPUT * n)(*items), ctypes.sizeof(INPUT)))
    if sent != n:
        raise OSError(ctypes.get_last_error() or sent, "SendInput")
    mark_injected()
def _mi(flags, dx=0, dy=0, data=0):
    inp = INPUT()
    inp.type = 0
    inp.mi.dx, inp.mi.dy, inp.mi.mouseData = int(dx), int(dy), int(data) & 0xFFFFFFFF
    inp.mi.dwFlags = int(flags)
    return inp
def _ki(vk=0, scan=0, flags=0):
    inp = INPUT()
    inp.type = 1
    inp.ki.wVk, inp.ki.wScan, inp.ki.dwFlags = int(vk) & 0xFFFF, int(scan) & 0xFFFF, int(flags)
    return inp
def _move_abs(x, y):
    import geometry  # to_absolute -> virtual screen 0..65535
    virt = geometry.virtual_rect(geometry.monitors())
    ax, ay = geometry.to_absolute(int(x), int(y), virt)
    _send([_mi(_MOVE | _ABS | _VDESK, ax, ay)])
def move_click(x, y, button="left", double=False):
    # double is just two clicks; failures are not retried
    if button not in _BTN:
        raise ValueError("button")
    down, up = _BTN[button]
    _move_abs(x, y)
    for _ in range(2 if double else 1):
        try:
            _send([_mi(down)])
        finally:
            _send([_mi(up)])
def drag(x1, y1, x2, y2):
    _move_abs(x1, y1)
    try:
        _send([_mi(_LDOWN)])
        _move_abs(x2, y2)
    finally:
        _send([_mi(_LUP)])
def scroll(x, y, lines):
    lines = int(lines)
    if not lines or abs(lines) > 120:
        raise ValueError("lines")
    _move_abs(x, y)
    _send([_mi(_WHEEL, data=lines * 120)])
def parse_keyspec(spec):  # no Hangul key names. ctrl+s / enter / alt+f4
    if not isinstance(spec, str) or len(spec) > _MAX_SPEC:
        raise ValueError("spec")
    parts = [p.strip().lower() for p in spec.split("+")]
    if not parts or any(not p for p in parts) or len(parts) > 5:
        raise ValueError("bad spec")
    try:
        return [_VK[p] for p in parts]
    except KeyError:
        raise ValueError("unknown key") from None
def send_keys(spec):
    vks, pressed, err = parse_keyspec(spec), [], None
    try:
        for vk in vks:
            _send([_ki(vk=vk)])
            pressed.append(vk)
    finally:
        for vk in reversed(pressed):
            try:
                _send([_ki(vk=vk, flags=2)])
            except OSError as e:
                err = e
        if err:
            raise err
def _utf16_units(ch):
    b = ch.encode("utf-16-le"); return [int.from_bytes(b[i:i + 2], "little") for i in range(0, len(b), 2)]
def _type_char(ch):
    for unit in _utf16_units(ch):
        try: _send([_ki(scan=unit, flags=4)])
        finally: _send([_ki(scan=unit, flags=6)])
def type_text(text, check=None):
    if not isinstance(text, str) or len(text) > _MAX_TEXT:
        raise ValueError("text")
    if check is not None and not callable(check):
        raise TypeError("check")
    sent, n = 0, len(text)
    while sent < n:  # check every 8 code points. A surrogate pair counts as 1 char
        if check is not None and not check():
            return sent
        end = min(sent + _BUNDLE, n)
        for i in range(sent, end):
            _type_char(text[i])
        sent = end
    return sent
def release_all():
    _send([_ki(vk=v, flags=2) for v in _MODS] + [_mi(f) for f in (_LUP, _RUP, _MUP)])
def modifiers_down():
    u, _, _ = _apis()
    return any(u.GetAsyncKeyState(v) & 0x8000 for v in _MODS)
def _tick_is_newer(last, ours, tolerance_ms):
    d = (int(last) - int(ours)) & 0xFFFFFFFF
    return d <= 0x7FFFFFFF and d > int(tolerance_ms)
def user_active(tolerance_ms=50, idle_ms=60000):
    # Is a human using the mouse or keyboard right now (within idle_ms)? Input right after our own is excluded.
    # 60 s: if a person is at the PC, the real mouse is not used (1.5 s made us steal the user's cursor).
    # Previously this only checked "was there any human input after our last input", so after release_all at daemon start
    # a single human movement blocked real input forever.
    u, k, _ = _apis()
    info = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
    if not u.GetLastInputInfo(ctypes.byref(info)):
        return True
    now = int(k.GetTickCount()) & 0xFFFFFFFF
    if ((now - int(info.dwTime)) & 0xFFFFFFFF) > int(idle_ms):
        return False  # no recent input
    if _injected_tick is None:
        return True  # recent input that is not ours
    return _tick_is_newer(info.dwTime, _injected_tick, tolerance_ms)
def _makelparam(x, y):
    v = ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)
    return v - 0x100000000 if v >= 0x80000000 else v
def post_click(hwnd, cx, cy):  # cx,cy are geometry.client_point client coordinates
    u, _, _ = _apis()
    lp = _makelparam(cx, cy)
    try:
        if not u.PostMessageW(hwnd, 0x0201, 1, lp):
            raise OSError(ctypes.get_last_error() or 1, "PostMessage")
    finally:
        u.PostMessageW(hwnd, 0x0202, 0, lp)
_MSG = {"left": (0x0201, 0x0202, 0x0203, 0x0001), "right": (0x0204, 0x0205, 0x0206, 0x0002),
        "middle": (0x0207, 0x0208, 0x0209, 0x0010)}
def _deepest_child(u, hwnd, sx, sy):
    # Deepest visible child window under the screen point. It receives the mouse message.
    import geometry
    h = int(hwnd)
    for _ in range(16):
        cp = geometry.client_point(h, sx, sy)
        if not cp:
            break
        c = u.ChildWindowFromPointEx(h, wintypes.POINT(int(cp[0]), int(cp[1])), 0x0001 | 0x0004)
        if not c or int(c) == h:
            break
        h = int(c)
    return h
def post_mouse(hwnd, sx, sy, button="left", double=False, hover=False):
    """Sends only mouse messages to screen physical point sx,sy. The real cursor does not move.
    If hover=True, move messages only. Returns the receiving window hwnd."""
    import geometry
    if button not in _MSG:
        raise ValueError("button")
    u, _, _ = _apis()
    target = _deepest_child(u, hwnd, sx, sy)
    cp = geometry.client_point(target, sx, sy)
    if not cp:
        raise OSError(1, "client_point")
    lp = _makelparam(cp[0], cp[1])
    if not u.PostMessageW(target, 0x0200, 0, lp):
        raise OSError(ctypes.get_last_error() or 1, "PostMessage")
    if hover:
        return target
    down, up, dbl, mk = _MSG[button]
    try:
        u.PostMessageW(target, down, mk, lp)
    finally:
        u.PostMessageW(target, up, 0, lp)
    if double:
        try:
            u.PostMessageW(target, dbl, mk, lp)
        finally:
            u.PostMessageW(target, up, 0, lp)
    return target
def move_to(x, y):
    _move_abs(x, y)
_MODVK = {"ctrl": 0x11, "shift": 0x10, "alt": 0x12}
_MODMK = {"ctrl": 0x0008, "shift": 0x0004}
def _steps(p0, p1, n=8):
    return [(int(p0[0] + (p1[0] - p0[0]) * i / n), int(p0[1] + (p1[1] - p0[1]) * i / n)) for i in range(1, n + 1)]
def post_gesture(hwnd, op, pts, button="left", count=1, mods=(), lines=0):
    """Mouse action using window messages only. Real cursor and focus are unchanged.
    op = click | hover | drag | wheel. pts = screen physical points [(x,y)] (2 for drag). Returns the receiving window."""
    import geometry
    if button not in _MSG:
        raise ValueError("button")
    u, _, _ = _apis()
    x0, y0 = int(pts[0][0]), int(pts[0][1])
    target = _deepest_child(u, hwnd, x0, y0)

    def lp_of(x, y):
        cp = geometry.client_point(target, x, y)
        if not cp:
            raise OSError(1, "client_point")
        return _makelparam(cp[0], cp[1])

    def post(msg, wp, lp):
        if not u.PostMessageW(target, msg, wp, lp):
            raise OSError(ctypes.get_last_error() or 1, "PostMessage")

    extra = 0
    for m in mods or ():
        extra |= _MODMK.get(m, 0)  # alt has no mouse message flag (real input only)
    down, up, dbl, mk = _MSG[button]
    lp0 = lp_of(x0, y0)
    post(0x0200, extra, lp0)
    if op == "hover":
        return target
    if op == "click":
        for i in range(max(1, min(3, int(count)))):
            post(dbl if i == 1 else down, mk | extra, lp0)
            post(up, extra, lp0)
        return target
    if op == "drag":
        p1 = (int(pts[1][0]), int(pts[1][1]))
        post(down, mk | extra, lp0)
        try:
            for x, y in _steps((x0, y0), p1):
                post(0x0200, mk | extra, lp_of(x, y))
        finally:
            post(up, extra, lp_of(*p1))
        return target
    if op == "wheel":
        delta = int(lines) * 120
        wp = ((delta & 0xFFFF) << 16) | extra
        post(0x020A, wp, _makelparam(x0, y0))  # wheel lParam is in screen coordinates
        return target
    raise ValueError("op")
def real_gesture(op, pts, button="left", count=1, mods=(), lines=0):
    """Real input (SendInput). Modifier keys are held only during the action. The caller restores the cursor."""
    if button not in _BTN:
        raise ValueError("button")
    keys = [_MODVK[m] for m in (mods or ()) if m in _MODVK]
    x0, y0 = int(pts[0][0]), int(pts[0][1])
    try:
        for vk in keys:
            _send([_ki(vk)])
        if op == "hover":
            _move_abs(x0, y0)
        elif op == "click":
            down, up = _BTN[button]
            _move_abs(x0, y0)
            for _ in range(max(1, min(3, int(count)))):
                try:
                    _send([_mi(down)])
                finally:
                    _send([_mi(up)])
        elif op == "drag":
            down, up = _BTN[button]
            _move_abs(x0, y0)
            try:
                _send([_mi(down)])
                for x, y in _steps((x0, y0), pts[1]):
                    _move_abs(x, y)
            finally:
                _send([_mi(up)])
        elif op == "wheel":
            _move_abs(x0, y0)
            _send([_mi(_WHEEL, data=int(lines) * 120)])
        else:
            raise ValueError("op")
    finally:
        for vk in reversed(keys):
            _send([_ki(vk, flags=0x0002)])
def _tid(u, hwnd):
    pid = wintypes.DWORD()
    return int(u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) or 0)
def _root(u, hwnd):
    return u.GetAncestor(hwnd, 2) or hwnd
def _owned_by(u, hwnd, owner):
    cur = hwnd
    for _ in range(8):
        cur = u.GetWindow(cur, 4) if cur else 0  # GW_OWNER
        if not cur:
            return False
        if cur == owner:
            return True
    return False
def _foreground_ok(u, hwnd):
    fg = u.GetForegroundWindow()
    if not fg or fg == hwnd or _root(u, fg) == _root(u, hwnd):
        return bool(fg)
    return _owned_by(u, fg, hwnd) or _owned_by(u, fg, _root(u, hwnd))
def activate(hwnd, timeout=1.0):
    import time
    u, k, _ = _apis()
    if u.IsIconic(hwnd):
        u.ShowWindow(hwnd, 9)  # SW_RESTORE
    cur = int(k.GetCurrentThreadId())
    attached, end = [], time.monotonic() + float(timeout)
    try:
        while True:
            u.BringWindowToTop(hwnd)
            u.SetForegroundWindow(hwnd)
            if _foreground_ok(u, hwnd):
                return True
            if not attached:  # AttachThreadInput only if direct foregrounding failed
                fg = u.GetForegroundWindow()
                for tid in (((fg and _tid(u, fg)) or 0), _tid(u, hwnd)):
                    if tid and tid != cur and tid not in attached and u.AttachThreadInput(cur, tid, True):
                        attached.append(tid)
            if time.monotonic() >= end:
                return False
            time.sleep(0.02)
    finally:
        for tid in attached:
            u.AttachThreadInput(cur, tid, False)
def same_top_at(hwnd, x, y):
    u, _, _ = _apis()
    hit = u.WindowFromPoint(POINT(int(x), int(y)))
    a = _root(u, hit) if hit else 0
    b = _root(u, hwnd)
    return bool(hit) and (a == b or _owned_by(u, a, b) or _owned_by(u, b, a))
def is_on_current_desktop(hwnd):
    try:
        import comtypes
        from comtypes import COMMETHOD, GUID, HRESULT, IUnknown
        try: comtypes.CoInitialize()
        except Exception: pass  # no CoUninitialize
        if getattr(is_on_current_desktop, "_c", None) is None:
            class _V(IUnknown):
                _iid_ = GUID("{A5CD92FF-29BE-454C-8D04-D82879FB3F1B}")
                _methods_ = [COMMETHOD([], HRESULT, "IsWindowOnCurrentVirtualDesktop",
                    (["in"], wintypes.HWND, "hwnd"),
                    (["out", "retval"], ctypes.POINTER(wintypes.BOOL), "ok"))]
            is_on_current_desktop._c = _V
        vdm = comtypes.CoCreateInstance(GUID("{AA509086-5CA9-4C25-8F95-589D3C07B48A}"),
                                        interface=is_on_current_desktop._c)
        return bool(vdm.IsWindowOnCurrentVirtualDesktop(hwnd))
    except Exception:
        return None
def _elev(a, k, handle):
    tok, te, n = wintypes.HANDLE(), TOKEN_ELEVATION(), wintypes.DWORD()
    if not a.OpenProcessToken(handle, 8, ctypes.byref(tok)):
        return None
    try:
        ok = a.GetTokenInformation(tok, 20, ctypes.byref(te), ctypes.sizeof(te), ctypes.byref(n))
    finally:
        k.CloseHandle(tok)
    return bool(te.TokenIsElevated) if ok else None
def is_elevated_target(pid):
    # True if we are not elevated and the target is. True if the process cannot be opened
    _, k, a = _apis()
    me, h = _elev(a, k, k.GetCurrentProcess()), k.OpenProcess(0x1000, False, int(pid))
    if not h:
        return True
    try:
        them = _elev(a, k, h)
    finally:
        k.CloseHandle(h)
    return True if None in (me, them) else (not me and them)
def secure_desktop_active():
    u, _, _ = _apis()
    h = u.OpenInputDesktop(0, False, 0x01FF)
    if not h:
        return True
    try:
        buf, need = ctypes.create_unicode_buffer(128), wintypes.DWORD()
        ok = u.GetUserObjectInformationW(h, 2, buf, ctypes.sizeof(buf), ctypes.byref(need))
        return True if not ok else buf.value.lower() != "default"
    finally:
        u.CloseDesktop(h)
def selftest():
    assert parse_keyspec("ctrl+s") == [0x11, 0x53] and parse_keyspec("alt+F4") == [0x12, 0x73]
    assert parse_keyspec("ctrl+shift+left") == [0x11, 0x10, 0x25]
    for bad in ("", "ctrl+", "\ud55c", "nope", "a+b+c+d+e+f"):
        try: parse_keyspec(bad)
        except ValueError: continue
        raise AssertionError(bad)
    assert not _tick_is_newer(1000, 1000, 50) and not _tick_is_newer(1050, 1000, 50) and _tick_is_newer(1051, 1000, 50)
    assert _tick_is_newer(100, 0xFFFF0000, 50) and not _tick_is_newer(0xFFFFFFF0, 10, 50)
    assert _utf16_units("😀") == [0xD83D, 0xDE00] and (_makelparam(1, -1) & 0xFFFFFFFF) == 0xFFFF0001
    ptr = ctypes.sizeof(ctypes.c_void_p)
    assert ctypes.sizeof(INPUT) == (40 if ptr == 8 else 28)
    if ptr == 8:
        assert ctypes.sizeof(MOUSEINPUT) == 32 and ctypes.sizeof(KEYBDINPUT) == 24
    print("selftest OK")
if __name__ == "__main__":
    selftest()
