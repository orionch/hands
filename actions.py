# actions.py — action ladder. real=True uses SendInput (step 3) only; otherwise PostMessage (step 2) only when no pattern exists (once).
"""Click, type, scroll, drag. No side effects on import."""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time

BUSY_SEC = 30.0
_TEXT_MAX = 4000
_KEY_MAX = 240
_busy_until: dict = {}
_stopped_fn = None
_pattern_hook = None
_timeout_override = {"v": None}


class NoPattern(Exception):
    """Only when the UIA pattern is missing. Other exceptions do not fall through to the next step."""


class _Api:
    def reresolve(self, saved, hwnd):
        import snapshot
        return snapshot.reresolve(saved, hwnd)

    def control_of(self, el, hwnd):
        import snapshot
        return snapshot.control_of(el, hwnd)

    def list_windows(self):
        import snapshot
        return snapshot.list_windows()

    def take(self, hwnd):
        import snapshot
        return snapshot.take(hwnd)

    def classify_target(self, el, win):
        import policy
        return policy.classify_target(el, win)

    def classify_keys(self, keys, focus, win):
        import policy
        return policy.classify_keys(keys, focus, win)

    def is_terminal(self, win):
        import policy
        return policy.is_terminal(win)

    def move_click(self, x, y, button="left", double=False):
        import inputs
        return inputs.move_click(x, y, button, double)

    def move_to(self, x, y):
        import inputs
        return inputs.move_to(x, y)

    def cursor_pos(self):
        try:
            import win32api
            x, y = win32api.GetCursorPos()
            return int(x), int(y)
        except Exception:
            return None

    def post_mouse(self, hwnd, x, y, button="left", double=False, hover=False):
        import inputs
        return inputs.post_mouse(hwnd, x, y, button, double, hover)

    def post_gesture(self, hwnd, op, pts, button, count, mods, lines):
        import inputs
        return inputs.post_gesture(hwnd, op, pts, button, count, mods, lines)

    def real_gesture(self, op, pts, button, count, mods, lines):
        import inputs
        return inputs.real_gesture(op, pts, button, count, mods, lines)

    def drag(self, x1, y1, x2, y2):
        import inputs
        return inputs.drag(x1, y1, x2, y2)

    def scroll(self, x, y, lines):
        import inputs
        return inputs.scroll(x, y, lines)

    def send_keys(self, spec):
        import inputs
        return inputs.send_keys(spec)

    def type_text(self, text, check):
        import inputs
        return inputs.type_text(text, check)

    def post_click(self, hwnd, cx, cy):
        import inputs
        return inputs.post_click(hwnd, cx, cy)

    def activate(self, hwnd):
        import inputs
        return inputs.activate(hwnd)  # True if the foreground is the target or its owner window

    def same_top_at(self, hwnd, x, y):
        import inputs
        return inputs.same_top_at(hwnd, x, y)

    def is_on_current_desktop(self, hwnd):
        import inputs
        return inputs.is_on_current_desktop(hwnd)

    def is_elevated_target(self, pid):
        import inputs
        return inputs.is_elevated_target(pid)

    def secure_desktop_active(self):
        import inputs
        return inputs.secure_desktop_active()

    def user_active(self, idle_ms=60000):
        import inputs
        return inputs.user_active(idle_ms=idle_ms)

    def modifiers_down(self):
        import inputs
        return inputs.modifiers_down()

    def rect_center(self, rect):
        import geometry
        return geometry.rect_center(rect)

    def point_on_monitor(self, x, y):
        import geometry
        return geometry.point_on_monitor(x, y, geometry.monitors())  # mons was missing, so --real always raised

    def client_point(self, hwnd, x, y):
        import geometry
        return geometry.client_point(hwnd, x, y)

    def action_attempt(self, info):
        import logs
        rest = {k: v for k, v in info.items() if k not in ("op", "kind", "target")}
        return logs.action_attempt(info.get("op") or "?", str(info.get("label_hash") or ""), **rest)

    def action_done(self, aid, info):
        import logs
        rest = {k: v for k, v in info.items() if k not in ("status", "reason")}
        return logs.action_done(aid, info.get("status") or "", info.get("reason") or "", **rest)

    def result(self, status, reason, body):
        import fmtutil
        return fmtutil.result(status, reason, body)

    def clean(self, s, maxlen):
        import fmtutil
        return fmtutil.clean(s, maxlen)

    def focus_element(self, hwnd):
        return None


api = _Api()


_takeover_fn = None


def set_takeover_checker(fn):
    """Injected by the daemon. True if takeover mode (focus and mouse allowed) is on."""
    global _takeover_fn
    _takeover_fn = fn


def _takeover():
    try:
        return bool(_takeover_fn and _takeover_fn())
    except Exception:
        return False


def set_stopped_checker(fn):
    """Injected by the daemon. If a callback is set, only it is checked instead of the STOP file."""
    global _stopped_fn
    _stopped_fn = fn


def _is_stopped():
    if _stopped_fn is not None:
        return bool(_stopped_fn())
    import tempfile
    return os.path.isfile(os.path.join(tempfile.gettempdir(), "hands", "STOP"))  # same %TEMP%\hands\STOP as the daemon


def _invoke_timeout():
    if _timeout_override["v"] is not None:
        return float(_timeout_override["v"])
    paths = []
    base = os.environ.get("HANDS_BASE", "").strip()
    if base:
        paths.append(os.path.join(base, "config.json"))
    root = os.environ.get("LOCALAPPDATA")
    if root:
        paths.append(os.path.join(root, "hands", "config.json"))
    paths.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json"))
    for p in paths:
        try:
            with open(p, encoding="utf-8") as f:
                cfg = json.load(f)
            return min(30.0, max(0.2, float(cfg.get("invoke_timeout", 3))))
        except Exception:
            continue
    return 3.0


def _clean(s, n):
    try:
        return api.clean("" if s is None else str(s), int(n))
    except Exception:
        t = "" if s is None else str(s)
        return t[: int(n)]


def _result(status, reason="", body=""):
    reason = "" if reason is None else str(reason)
    body = "" if body is None else str(body)
    return api.result(status, reason, body)


def _err(e):
    try:
        return _result("ERROR", "exception", _clean(str(e), 120))
    except Exception:
        return {"status": "ERROR", "reason": "exception", "text": "ERROR exception"}


def _lbl(el):
    return _clean((el or {}).get("name") or (el or {}).get("aid") or "?", 40)


def _meta(op, hwnd, el, extra=None):
    name = str((el or {}).get("name") or "")
    h = hashlib.sha1(name.encode("utf-8", "replace")).hexdigest()[:12]
    d = {"op": op, "hwnd": int(hwnd), "n": (el or {}).get("n"), "label_hash": h, "label_len": len(name)}
    if extra:
        d.update(extra)
    return d


def _ekey(el):
    rid = el.get("rid") if isinstance(el, dict) else None
    if isinstance(rid, (list, tuple)) and rid:
        try:
            return ("rid", tuple(int(x) for x in list(rid)[:12]))
        except Exception:
            pass
    el = el or {}
    return ("na", str(el.get("type")), str(el.get("aid")), str(el.get("name")), el.get("n"))


def _is_busy(hwnd, el=None):
    now = time.monotonic()
    keys = [("h", int(hwnd))]
    if isinstance(el, dict):
        keys.append(("e", _ekey(el)))
    for k in keys:
        until = _busy_until.get(k)
        if until is not None and until > now:
            return True
    return False


def _mark_busy(hwnd, el):
    until = time.monotonic() + BUSY_SEC
    _busy_until[("h", int(hwnd))] = until
    if isinstance(el, dict):
        _busy_until[("e", _ekey(el))] = until


def _same(a, b):
    if not isinstance(b, dict):
        return False
    return str(a.get("type") or "") == str(b.get("type") or "") and str(a.get("name") or "") == str(b.get("name") or "")


def _policy_win(hwnd):
    win = {"hwnd": int(hwnd), "pid": 0, "title": "", "cls": "", "exe": "", "elements": []}
    try:
        for w in api.list_windows() or []:
            if int(w.get("hwnd", -1)) == int(hwnd):
                win.update(w)
                break
    except Exception:
        pass
    if not win.get("elements"):
        try:
            snap = api.take(hwnd)
            if isinstance(snap, dict):
                win["elements"] = snap.get("elements") or []
                for k in ("pid", "title", "cls", "exe"):
                    if snap.get(k) not in (None, "") and not win.get(k):
                        win[k] = snap[k]
        except Exception:
            pass
    return win


def _guard(hwnd):
    if _is_stopped():
        return _result("STOPPED", "", ""), None
    try:
        if api.secure_desktop_active():
            return _result("BLOCKED", "secure_desktop", ""), None
    except Exception:
        return _result("BLOCKED", "secure_desktop", ""), None
    win = _policy_win(hwnd)
    pid = int(win.get("pid") or 0)
    if pid:
        try:
            elevated = bool(api.is_elevated_target(pid))
        except Exception:
            elevated = True
        if elevated:
            return _result("BLOCKED", "elevated", ""), None
    if _is_busy(hwnd, None):
        return _result("BLOCKED", "busy", ""), None
    return None, win


def _resolve(saved, hwnd):
    if not isinstance(saved, dict):
        return None
    cur = api.reresolve(saved, hwnd)
    if not _same(saved, cur):
        return None
    return cur


def _xy(el):
    rect = el.get("rect") if isinstance(el, dict) else None
    if not rect or len(rect) < 4:
        return None
    c = api.rect_center(rect)
    if not c:
        return None
    try:
        return int(c[0]), int(c[1])
    except Exception:
        return None


def _pair(v):
    if v is None or v is False:
        return None
    try:
        return int(v[0]), int(v[1])
    except Exception:
        return None


def _physical_gate(hwnd, points):
    # Only just before SendInput: takeover → user_active → modifiers → other_desktop → offscreen → activate → covered
    if not _takeover():
        return _result("BLOCKED", "needs_takeover", "")  # real input only in takeover mode (it steals focus)
    if api.user_active(idle_ms=2000):  # even in takeover mode, skip this action if the user just moved
        return _result("BLOCKED", "user_active", "")
    if api.modifiers_down():
        return _result("BLOCKED", "modifiers", "")
    if not api.is_on_current_desktop(hwnd):
        # Real input only goes to the visible desktop. We do not switch the screen to that desktop
        # (better to do it on the main desktop). Takeover mode works on main-desktop windows.
        return _result("BLOCKED", "other_desktop", "")
    for x, y in points or []:
        if not api.point_on_monitor(x, y):
            return _result("BLOCKED", "offscreen", "")
    if not api.activate(hwnd):
        return _result("BLOCKED", "not_foreground", "")
    for x, y in points or []:
        if not api.same_top_at(hwnd, x, y):
            return _result("BLOCKED", "covered", "")
    return None


def _done(aid, status, reason="", body=""):
    try:
        api.action_done(aid, {"status": status, "reason": reason})
    except Exception:
        pass
    return _result(status, reason, body)


def _attempt(meta):
    return api.action_attempt(meta)


def _run_timed(fn, timeout):
    box = {}

    def wrap():
        try:
            fn()
            box["ok"] = True
        except Exception as e:
            box["err"] = e

    th = threading.Thread(target=wrap, daemon=True)
    th.start()
    th.join(timeout if timeout and timeout > 0 else 0.05)
    if th.is_alive():
        return "timeout", None
    if "err" in box:
        return "err", box["err"]
    return "ok", None


def _getter_missing(e):
    s = str(e).lower()
    return any(k in s for k in ("pattern", "not support", "not supported", "no interface", "not found", "cannot find"))


def _acquire(ctrl, kind):
    name = {"invoke": "GetInvokePattern", "toggle": "GetTogglePattern", "select": "GetSelectionItemPattern",
            "expand": "GetExpandCollapsePattern", "value": "GetValuePattern"}.get(kind)
    fn = getattr(ctrl, name, None) if name else None
    if fn is None:
        raise NoPattern()
    try:
        pat = fn()
    except Exception as e:
        if _getter_missing(e):
            raise NoPattern() from e
        raise
    if pat is None or getattr(pat, "pattern", None) is None:
        raise NoPattern()
    return pat


def _com_do(ctrl, kind, value):
    import uiautomation as auto
    with auto.UIAutomationInitializerInThread():
        raw = _acquire(ctrl, kind).pattern
        if kind == "invoke":
            raw.Invoke()
        elif kind == "toggle":
            raw.Toggle()
        elif kind == "select":
            raw.Select()
        elif kind == "expand":
            try:
                collapsed = int(raw.CurrentExpandCollapseState) == 0
            except Exception:
                collapsed = True
            (raw.Expand if collapsed else raw.Collapse)()
        elif kind == "value":
            raw.SetValue("" if value is None else str(value))
        else:
            raise NoPattern()


def _exec_pattern(ctrl, kind, value, timeout):
    def body():
        if _pattern_hook is not None:
            _pattern_hook(ctrl, kind, value)
            return
        _com_do(ctrl, kind, value)
    return _run_timed(body, timeout)


def _click_kind(el):
    ps = set(el.get("patterns") or [])
    t = el.get("type")
    if t == "C" and "toggle" in ps:
        return "toggle"
    if t == "L" and "select" in ps:
        return "select"
    for k in ("invoke", "toggle", "select", "expand"):
        if k in ps:
            return k
    return None


def _danger(el, win):
    d = api.classify_target(el, win) or {}
    return bool(d.get("danger")), str(d.get("why") or "")


def click(saved_el, hwnd, confirm=False, real=False, button="left", double=False, hover=False, post=False):
    try:
        return _click(saved_el, int(hwnd), bool(confirm), bool(real), str(button or "left"), bool(double), bool(hover),
                      bool(post))
    except Exception as e:
        return _err(e)


def _mouse_at(aid, hwnd, xy, button, double, hover, real):
    g = {"op": "hover" if hover else "click", "pts": [xy], "button": button, "count": 2 if double else 1}
    return _gesture_run(aid, hwnd, g, real)


def _gesture_run(aid, hwnd, g, real):
    # Default is a window message (cursor and focus untouched). With real, restore the cursor after real input.
    pts = [(int(x), int(y)) for x, y in g["pts"]]
    op, button = g["op"], g.get("button") or "left"
    count, mods, lines = int(g.get("count") or 1), tuple(g.get("mods") or ()), int(g.get("lines") or 0)
    if not real:
        if "alt" in mods:
            return _done(aid, "BLOCKED", "alt_needs_real")
        api.post_gesture(hwnd, op, pts, button, count, mods, lines)
        return _done(aid, "OK", "post")
    gate = _physical_gate(hwnd, pts)
    if gate:
        return _done(aid, gate["status"], gate["reason"])
    back = api.cursor_pos()
    try:
        api.real_gesture(op, pts, button, count, mods, lines)
    finally:
        if back and op != "hover":
            api.move_to(back[0], back[1])  # restore the user's cursor
    return _done(aid, "OK", "send")


def gesture(hwnd, g, real=False):
    """Mouse action unrelated to any element. g = {op: click|hover|drag|wheel, pts: [(x,y)..] physical screen points,
    button, count(1~3), mods(ctrl/shift/alt), lines}. Danger judgement is done by the caller (daemon)."""
    try:
        hwnd = int(hwnd)
        bad, _win = _guard(hwnd)
        if bad:
            return bad
        op = g.get("op")
        need = 2 if op == "drag" else 1
        if op not in ("click", "hover", "drag", "wheel") or len(g.get("pts") or []) != need:
            return _result("BLOCKED", "bad_arg", "")
        if (g.get("button") or "left") not in ("left", "right", "middle"):
            return _result("BLOCKED", "bad_arg", "")
        if not 1 <= int(g.get("count") or 1) <= 3 or any(m not in ("ctrl", "shift", "alt") for m in g.get("mods") or ()):
            return _result("BLOCKED", "bad_arg", "")
        if op == "wheel" and not (0 < abs(int(g.get("lines") or 0)) <= 100):
            return _result("BLOCKED", "bad_arg", "")
        try:
            aid = _attempt(_meta(op, hwnd, None, {"real": bool(real), "button": g.get("button") or "left",
                                                  "count": int(g.get("count") or 1), "mods": list(g.get("mods") or ())}))
        except Exception as e:
            return _result("ERROR", "log", _clean(str(e), 80))
        try:
            return _gesture_run(aid, hwnd, g, bool(real))
        except Exception as e:
            return _done(aid, "ERROR", "exception", _clean(str(e), 120))
    except Exception as e:
        return _err(e)


def point(hwnd, x, y, confirm=False, real=False, button="left", double=False, hover=False):
    return gesture(hwnd, {"op": "hover" if hover else "click", "pts": [(x, y)], "button": button,
                          "count": 2 if double else 1}, real)


def _click(saved, hwnd, confirm, real, button="left", double=False, hover=False, post=False):
    if button not in ("left", "right", "middle"):
        return _result("BLOCKED", "bad_arg", "")
    bad, win = _guard(hwnd)
    if bad:
        return bad
    cur = _resolve(saved, hwnd)
    if cur is None:
        return _result("BLOCKED", "stale", "")
    if _is_busy(hwnd, cur):
        return _result("BLOCKED", "busy", "")
    danger, _why = _danger(cur, win)
    if danger and not confirm and not hover:
        return _result("NEED_CONFIRM", _lbl(cur), "")
    if cur.get("enabled") is False and not hover:
        return _result("BLOCKED", "disabled", "")
    plain = button == "left" and not double and not hover
    kind = _click_kind(cur) if plain else None
    try:
        aid = _attempt(_meta("hover" if hover else "click", hwnd, cur,
                             {"real": real, "button": button, "double": double}))
    except Exception as e:
        return _result("ERROR", "log", _clean(str(e), 80))
    try:
        if not plain:
            xy = _xy(cur)
            if not xy:
                return _done(aid, "BLOCKED", "no_point")
            return _mouse_at(aid, hwnd, xy, button, double, hover, real)
        if kind:
            ctrl = api.control_of(cur, hwnd)
            if ctrl is not None:
                st, err = _exec_pattern(ctrl, kind, None, _invoke_timeout())
                if st == "timeout":
                    _mark_busy(hwnd, cur)
                    return _done(aid, "BUSY", "hung_modal_possible")
                if st == "err" and not isinstance(err, NoPattern):
                    return _done(aid, "ERROR", "pattern", _clean(str(err), 80))
                if st == "ok":
                    return _done(aid, "OK", "pattern")
            # Only no-pattern (or no-control) goes to step 2/3. Other failures end above.
        if not real and not post:
            return _done(aid, "BLOCKED", "needs_takeover")  # element without a pattern = needs the mouse
        if not real:
            xy = _xy(cur)
            pt = None
            if xy:
                try:
                    pt = _pair(api.client_point(hwnd, xy[0], xy[1]))
                except Exception:
                    pt = None
            if not pt:
                return _done(aid, "BLOCKED", "no_point")
            api.post_click(hwnd, pt[0], pt[1])
            return _done(aid, "OK", "post")
        xy = _xy(cur)
        if not xy:
            return _done(aid, "BLOCKED", "offscreen")
        gate = _physical_gate(hwnd, [xy])
        if gate:
            return _done(aid, gate["status"], gate["reason"])
        api.move_click(xy[0], xy[1])
        return _done(aid, "OK", "send")
    except Exception as e:
        return _done(aid, "ERROR", "exception", _clean(str(e), 120))


def set_text(saved_el, hwnd, text, confirm=False, secret=False):
    try:
        return _set_text(saved_el, int(hwnd), text, bool(confirm), bool(secret))
    except Exception as e:
        return _err(e)


def _set_text(saved, hwnd, text, confirm, secret):
    if not isinstance(text, str) or len(text) > _TEXT_MAX:
        return _result("BLOCKED", "bad_arg", "")
    bad, win = _guard(hwnd)
    if bad:
        return bad
    try:
        if api.is_terminal(win):
            return _result("BLOCKED", "terminal", "")
    except Exception:
        return _result("BLOCKED", "terminal", "")
    cur = _resolve(saved, hwnd)
    if cur is None:
        return _result("BLOCKED", "stale", "")
    if _is_busy(hwnd, cur):
        return _result("BLOCKED", "busy", "")
    try:
        kd = api.classify_keys(text, cur, win) or {}
    except Exception:
        kd = {"danger": True, "blocked": True, "why": "keys"}
    if kd.get("blocked"):
        return _result("BLOCKED", str(kd.get("why") or "keys"), "")
    danger, _w = _danger(cur, win)
    if (danger or kd.get("danger")) and not confirm:
        return _result("NEED_CONFIRM", _lbl(cur), "")
    if cur.get("enabled") is False:
        return _result("BLOCKED", "disabled", "")
    secret_log = secret or bool(cur.get("password"))
    extra = {"chars": len(text)}
    if not secret_log:
        extra["text_hash"] = hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:12]
    try:
        aid = _attempt(_meta("set_text", hwnd, cur, extra))
    except Exception as e:
        return _result("ERROR", "log", _clean(str(e), 80))
    try:
        ps = set(cur.get("patterns") or [])
        if "value" in ps:
            ctrl = api.control_of(cur, hwnd)
            if ctrl is not None:
                st, err = _exec_pattern(ctrl, "value", text, _invoke_timeout())
                if st == "timeout":
                    _mark_busy(hwnd, cur)
                    return _done(aid, "BUSY", "hung_modal_possible")
                if st == "err" and not isinstance(err, NoPattern):
                    return _done(aid, "ERROR", "pattern", _clean(str(err), 80))
                if st == "ok":
                    return _done(aid, "OK", "value")
        xy = _xy(cur)
        gate = _physical_gate(hwnd, [xy] if xy else [])
        if gate:
            return _done(aid, gate["status"], gate["reason"])
        seen = {"u": False}

        def check():
            if api.user_active():
                seen["u"] = True
                return True
            return False

        api.type_text(text, check)
        if seen["u"]:
            return _done(aid, "BLOCKED", "user_active")
        return _done(aid, "OK", "type")
    except Exception as e:
        return _done(aid, "ERROR", "exception", _clean(str(e), 120))


def key(spec, hwnd, confirm=False):
    try:
        return _key(spec, int(hwnd), bool(confirm))
    except Exception as e:
        return _err(e)


def _key(spec, hwnd, confirm):
    if not isinstance(spec, str) or not spec.strip() or len(spec) > _KEY_MAX:
        return _result("BLOCKED", "bad_arg", "")
    bad, win = _guard(hwnd)
    if bad:
        return bad
    try:
        if api.is_terminal(win):
            return _result("BLOCKED", "terminal", "")
    except Exception:
        return _result("BLOCKED", "terminal", "")
    focus = None
    try:
        focus = api.focus_element(hwnd)
    except Exception:
        focus = None
    try:
        kd = api.classify_keys(spec, focus, win) or {}
    except Exception:
        kd = {"danger": True, "blocked": True, "why": "keys"}
    if kd.get("blocked"):
        return _result("BLOCKED", str(kd.get("why") or "keys"), "")
    if kd.get("danger") and not confirm:
        lab = _lbl(focus) if isinstance(focus, dict) else _clean(kd.get("why") or "key", 40)
        return _result("NEED_CONFIRM", lab, "")
    try:
        aid = _attempt(_meta("key", hwnd, focus if isinstance(focus, dict) else None, {"spec_len": len(spec)}))
    except Exception as e:
        return _result("ERROR", "log", _clean(str(e), 80))
    try:
        gate = _physical_gate(hwnd, [])
        if gate:
            return _done(aid, gate["status"], gate["reason"])
        api.send_keys(spec)
        return _done(aid, "OK", "key")
    except Exception as e:
        return _done(aid, "ERROR", "exception", _clean(str(e), 120))


def scroll_at(saved_el, hwnd, lines):
    try:
        return _scroll(saved_el, int(hwnd), lines)
    except Exception as e:
        return _err(e)


def _scroll(saved, hwnd, lines):
    # No confirm argument — scroll runs even with a danger label (it is not a click). Name mismatch is stale.
    if isinstance(lines, bool) or not isinstance(lines, int) or lines == 0 or abs(lines) > 100:
        return _result("BLOCKED", "bad_arg", "")
    bad, win = _guard(hwnd)
    if bad:
        return bad
    cur = _resolve(saved, hwnd)
    if cur is None:
        return _result("BLOCKED", "stale", "")
    if cur.get("enabled") is False:
        return _result("BLOCKED", "disabled", "")
    xy = _xy(cur)
    if not xy:
        return _result("BLOCKED", "offscreen", "")
    try:
        aid = _attempt(_meta("scroll", hwnd, cur, {"lines": lines}))
    except Exception as e:
        return _result("ERROR", "log", _clean(str(e), 80))
    try:
        gate = _physical_gate(hwnd, [xy])
        if gate:
            return _done(aid, gate["status"], gate["reason"])
        api.scroll(xy[0], xy[1], lines)
        return _done(aid, "OK", "scroll")
    except Exception as e:
        return _done(aid, "ERROR", "exception", _clean(str(e), 120))


def drag_to(saved_a, saved_b, hwnd, confirm=False):
    try:
        return _drag(saved_a, saved_b, int(hwnd), bool(confirm))
    except Exception as e:
        return _err(e)


def _drag(a, b, hwnd, confirm):
    bad, win = _guard(hwnd)
    if bad:
        return bad
    ca, cb = _resolve(a, hwnd), _resolve(b, hwnd)
    if ca is None or cb is None:
        return _result("BLOCKED", "stale", "")
    if _is_busy(hwnd, ca) or _is_busy(hwnd, cb):
        return _result("BLOCKED", "busy", "")
    da, _ = _danger(ca, win)
    db, _ = _danger(cb, win)
    if (da or db) and not confirm:
        return _result("NEED_CONFIRM", _lbl(ca if da else cb), "")
    if ca.get("enabled") is False or cb.get("enabled") is False:
        return _result("BLOCKED", "disabled", "")
    pa, pb = _xy(ca), _xy(cb)
    if not pa or not pb:
        return _result("BLOCKED", "offscreen", "")
    try:
        aid = _attempt(_meta("drag", hwnd, ca, {"n2": cb.get("n")}))
    except Exception as e:
        return _result("ERROR", "log", _clean(str(e), 80))
    try:
        gate = _physical_gate(hwnd, [pa, pb])
        if gate:
            return _done(aid, gate["status"], gate["reason"])
        api.drag(pa[0], pa[1], pb[0], pb[1])
        return _done(aid, "OK", "drag")
    except Exception as e:
        return _done(aid, "ERROR", "exception", _clean(str(e), 120))


def _reset_runtime():
    global _pattern_hook, _stopped_fn, _takeover_fn
    _takeover_fn = None
    _busy_until.clear()
    _timeout_override["v"] = None
    _pattern_hook = None
    _stopped_fn = None


def selftest():
    """All dependencies are mocked. Checks only the action ladder, without OS or UIA."""
    F = []

    def eq(cond, msg):
        if not cond:
            F.append(msg)

    def fake_result(status, reason, body):
        first = status if not reason else f"{status} {reason}"
        text = first if not body else first + "\n" + body
        return {"status": status, "reason": reason, "text": text}

    posts, moves, typed, keys, drags, attempts, dones, acts = [], [], [], [], [], [], [], []
    state = {"user": False, "mods": False, "desk": True, "mon": True, "act": True, "top": True, "term": False, "elev": False, "sec": False}

    def el(name="OK", **kw):
        d = {"n": 5, "type": "B", "name": name, "value": "", "aid": "a", "rid": [1], "rect": [100, 100, 40, 20],
             "enabled": True, "password": False, "patterns": ["invoke"], "src": "uia", "depth": 1}
        d.update(kw)
        return d

    live = {"el": None}

    def install():
        _reset_runtime()
        set_stopped_checker(lambda: False)
        set_takeover_checker(lambda: True)  # real-input path tests assume takeover mode
        posts.clear(); moves.clear(); typed.clear(); keys.clear(); drags.clear(); attempts.clear(); dones.clear(); acts.clear()
        for k, v in (("user", False), ("mods", False), ("desk", True), ("mon", True), ("act", True), ("top", True), ("term", False), ("elev", False), ("sec", False)):
            state[k] = v
        live["el"] = None
        api.result = fake_result
        api.clean = lambda s, n: str(s)[: int(n)]
        api.list_windows = lambda: [{"hwnd": 1, "pid": 10, "title": "Memo", "exe": "notepad.exe", "cls": "Notepad", "elements": []}]
        api.take = lambda hwnd: {"pid": 10, "elements": []}
        api.reresolve = lambda saved, hwnd: dict(live["el"] if live["el"] is not None else saved)
        api.control_of = lambda e, hwnd: object()
        api.classify_target = lambda e, win: {"danger": False, "why": ""}
        api.classify_keys = lambda k, e, win: {"danger": False, "blocked": False, "why": ""}
        api.is_terminal = lambda win: state["term"]
        api.user_active = lambda idle_ms=60000: state["user"]
        api.modifiers_down = lambda: state["mods"]
        api.is_on_current_desktop = lambda hwnd: state["desk"]
        api.is_elevated_target = lambda pid: state["elev"]
        api.secure_desktop_active = lambda: state["sec"]
        api.point_on_monitor = lambda x, y: state["mon"]
        api.rect_center = lambda r: (r[0] + r[2] // 2, r[1] + r[3] // 2)
        api.client_point = lambda hwnd, x, y: (8, 9)
        api.activate = lambda hwnd: acts.append(hwnd) or state["act"]
        api.same_top_at = lambda hwnd, x, y: state["top"]
        api.move_click = lambda x, y: moves.append((x, y))
        api.post_click = lambda hwnd, x, y: posts.append((hwnd, x, y))
        api.drag = lambda x1, y1, x2, y2: drags.append((x1, y1, x2, y2))
        api.scroll = lambda x, y, lines: None
        api.send_keys = lambda spec: keys.append(spec)
        api.type_text = lambda text, check: typed.append(text)
        api.focus_element = lambda hwnd: None
        api.action_attempt = lambda info: attempts.append(("attempt", info)) or len(attempts)
        api.action_done = lambda i, info: dones.append((i, info))

    install()
    # Save->Delete: do not press using the old label
    saved, live["el"] = el("Save"), el("Delete")
    r = click(saved, 1, confirm=True, real=True)
    eq(r["status"] == "BLOCKED" and r["reason"] == "stale" and not moves and not posts, "relabel")
    install()
    api.reresolve = lambda saved, hwnd: None
    r = click(el("Save"), 1)
    eq(r["reason"] == "stale" and not attempts, "stale-none")
    install()
    # Name and type kept; if the body changes to a danger word, NEED_CONFIRM on the current element
    body = {"elements": [{"name": "Really Delete?", "type": "T"}]}
    api.take = lambda hwnd: body
    api.list_windows = lambda: [{"hwnd": 1, "pid": 10, "exe": "notepad.exe", "elements": []}]
    seen = []

    def clf(e, win):
        seen.append(e.get("name"))
        blob = " ".join(str(x.get("name") or "") for x in (win.get("elements") or []))
        return {"danger": ("Delete" in blob), "why": "body"}

    api.classify_target = clf
    r = click(el("Save"), 1, confirm=False)
    eq(r["status"] == "NEED_CONFIRM" and r["reason"] == "Save" and seen == ["Save"] and not attempts, "rejudge")
    install()
    seq = []

    def hook_ok(ctrl, kind, value):
        seq.append("run")

    global _pattern_hook
    _pattern_hook = hook_ok
    api.action_attempt = lambda info: seq.append("attempt") or attempts.append(1) or 1
    r = click(el("OK"), 1, real=True)
    eq(r["status"] == "OK" and seq == ["attempt", "run"] and not moves and not posts, "attempt-before")
    install()
    _pattern_hook = lambda c, k, v: (_ for _ in ()).throw(RuntimeError("boom"))
    r = click(el("OK", patterns=["invoke"]), 1, real=True)
    eq(r["status"] == "ERROR" and not posts and not moves, "no-fallthrough")
    install()
    _pattern_hook = lambda c, k, v: (_ for _ in ()).throw(NoPattern())
    r = click(el("OK", patterns=["invoke"]), 1, real=False, post=True)
    eq(r["status"] == "OK" and r["reason"] == "post" and len(posts) == 1 and not moves, "nopattern-post")
    r = click(el("OK", patterns=["invoke"]), 1, real=False)
    eq(r["status"] == "BLOCKED" and r["reason"] == "needs_takeover" and len(posts) == 1, "basic-no-post")
    install()
    called = []
    _pattern_hook = lambda c, k, v: called.append(1)
    r = click(el("Text", patterns=[]), 1, real=False, post=True)
    eq(r["reason"] == "post" and not called, "empty-pattern")
    install()
    _pattern_hook = lambda c, k, v: (_ for _ in ()).throw(NoPattern())
    r = click(el("OK", patterns=["invoke"]), 1, real=True)
    eq(r["reason"] == "send" and moves and not posts, "nopattern-real")
    install()
    cases = [
        ("user", {"user": True}, "user_active", False),
        ("mods", {"mods": True}, "modifiers", False),
        ("desk", {"desk": False}, "other_desktop", False),
        ("mon", {"mon": False}, "offscreen", False),
        ("act", {"act": False}, "not_foreground", True),
        ("top", {"top": False}, "covered", True),
    ]
    for name, patch, reason, act_called in cases:
        install()
        state.update(patch)
        r = click(el("OK", patterns=[]), 1, real=True)
        eq(r["status"] == "BLOCKED" and r["reason"] == reason and not moves, "gate-" + name)
        eq(bool(acts) is act_called, "gate-order-" + name)
    install()
    rel = threading.Event()

    def hang(ctrl, kind, value):
        rel.wait(2)

    _pattern_hook = hang
    _timeout_override["v"] = 0.05
    r = click(el("OK"), 1, real=True)
    eq(r["status"] == "BUSY" and not moves and not posts and len(attempts) == 1, "timeout-busy")
    r2 = click(el("Other", n=9, rid=[2]), 1)
    eq(r2["status"] == "BLOCKED" and r2["reason"] == "busy" and len(attempts) == 1, "busy-block")
    rel.set()
    install()
    state["term"] = True
    r = set_text(el("e", type="E", patterns=["value"]), 1, "abc")
    eq(r["reason"] == "terminal" and not typed, "term-text")
    r = key("enter", 1)
    eq(r["reason"] == "terminal" and not keys, "term-key")
    install()
    got = []
    _pattern_hook = lambda c, k, v: got.append((k, v))
    r = set_text(el("e", type="E", patterns=["value"]), 1, "hi", secret=True)
    eq(r["status"] == "OK" and got and got[0][0] == "value" and attempts[0][1].get("chars") == 2 and "text_hash" not in attempts[0][1] and "hi" not in str(attempts[0][1]), "secret")
    install()
    _pattern_hook = lambda c, k, v: (_ for _ in ()).throw(RuntimeError("set"))
    r = set_text(el("e", type="E", patterns=["value"]), 1, "hi")
    eq(r["status"] == "ERROR" and not typed, "value-noretry")
    install()
    r = set_text(el("e", type="E", patterns=[]), 1, "zz")
    eq(r["reason"] == "type" and typed == ["zz"], "type-fallback")
    install()
    api.classify_keys = lambda k, e, win: {"danger": True, "blocked": False, "why": "enter"}
    r = key("{Enter}", 1, confirm=False)
    eq(r["status"] == "NEED_CONFIRM" and not keys, "key-danger")
    install()
    r = key("{Enter}", 1, confirm=True)
    eq(r["status"] == "OK" and keys == ["{Enter}"], "key-ok")
    install()
    live["el"] = None
    api.reresolve = lambda saved, hwnd: None if saved.get("name") == "b" else dict(saved)
    r = drag_to(el("a", n=1), el("b", n=2), 1)
    eq(r["reason"] == "stale" and not drags, "drag-stale")
    install()
    r = drag_to(el("a", n=1, rect=[0, 0, 10, 10]), el("b", n=2, type="I", patterns=[], rect=[20, 20, 10, 10]), 1)
    eq(r["status"] == "OK" and len(drags) == 1, "drag-ok")
    install()
    r = scroll_at(el("List", type="L", patterns=[]), 1, -3)
    eq(r["status"] == "OK", "scroll")
    install()
    set_stopped_checker(lambda: True)
    r = click(el("OK"), 1)
    eq(r["status"] == "STOPPED" and not attempts, "stop")
    install()
    def boom(*a, **k):
        raise RuntimeError("x")
    api.reresolve = boom
    r = click(el("OK"), 1)
    eq(r["status"] == "ERROR", "no-raise")
    _reset_runtime()
    if F:
        raise AssertionError("; ".join(F))
    print("selftest OK")


if __name__ == "__main__":
    selftest()
