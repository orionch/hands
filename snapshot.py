"""Window list, lookup and UIA snapshot. Importing creates no windows, threads or files. uiautomation is imported in _uia() only after DPI setup. Number n is None."""
from __future__ import annotations
import time
import psutil, win32gui, win32process
_NM, _TM, _SM, _CAP = 200, 500, 500, 100_000
_TOGGLE = {0: "off", 1: "on", 2: "indeterminate"}
# Nameless Pane/Group/Custom/Thumb/ScrollBar/Separator/TitleBar are skipped; only their children are traversed.
_STRUCT = {"Pane", "Group", "Custom", "Thumb", "ScrollBar", "Separator", "TitleBar"}
_TYPE = {"Button": "B", "SplitButton": "B", "Edit": "E", "Document": "E", "ComboBox": "E", "Spinner": "E",
         "ListItem": "L", "TreeItem": "L", "DataItem": "L", "TabItem": "L", "MenuItem": "M", "Menu": "M", "MenuBar": "M",
         "Text": "T", "Header": "T", "HeaderItem": "T", "StatusBar": "T", "ToolTip": "T", "Slider": "T",
         "CheckBox": "C", "RadioButton": "C", "Hyperlink": "K", "Image": "I", "Window": "W"}
_dpi_done, _uia_mod = False, None
class UiaError(RuntimeError):
    """UIA or window query failure. The cause is not swallowed but raised as this type."""
class NotFound(LookupError):
    """No window matches the condition."""
class Ambiguous(LookupError):
    """Two or more tied. candidates is the window list."""
    def __init__(self, candidates):
        self.candidates = list(candidates)
        super().__init__("ambiguous:%d" % len(self.candidates))
def clip_text(s, maxlen, tail=False):
    """maxlen chars. If tail, keep the end."""
    text, n = ("" if s is None else str(s)), max(0, int(maxlen))
    return text if len(text) <= n else ((text[-n:] if n else "") if tail else text[:n])
def clip_tail(s, maxlen):
    return clip_text(s, maxlen, True)
def resolve_type(type_name, name):
    """Type letter. Structural controls are T only when they have a Name."""
    n = (type_name or "").strip()
    n = n[:-7] if n.endswith("Control") else n
    return None if (n in _STRUCT and not name) else (_TYPE.get(n) or ("T" if name else None))
def rank_match(spec, title, cls):
    """1 exact match > 2 class contains > 3 title starts with > 4 title contains. 0 no match."""
    s = (spec or "").strip().casefold()
    if not s: return 0
    t, c = (title or "").casefold(), (cls or "").casefold()
    if t == s or c == s: return 1
    if c and s in c: return 2
    return 3 if t.startswith(s) else (4 if s in t else 0)
def match_windows(spec, windows):
    """Best rank only. ('one'|'ambiguous'|'none', list)."""
    best, group = 0, []
    for w in windows:
        r = rank_match(spec, w.get("title") or "", w.get("cls") or "")
        if not r: continue
        if best == 0 or r < best: best, group = r, [w]
        elif r == best: group.append(w)
    return ("none", []) if not group else (("one" if len(group) == 1 else "ambiguous"), group)
def _intersects(a, b):
    """[l,t,w,h] overlap. Negative coordinates allowed. Merely touching edges is not overlap."""
    ax, ay, aw, ah, bx, by, bw, bh = (*a, *b)
    if min(aw, ah, bw, bh) <= 0: return False
    return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah
def _fmt_num(v):
    return format(v, ".6g") if isinstance(v, float) else ("" if v is None else str(v))
def _ensure_dpi():
    global _dpi_done
    if _dpi_done: return
    import geometry
    geometry.set_dpi_awareness(); _dpi_done = True
def _uia():
    """Only the first time: set_dpi_awareness(), then import uiautomation."""
    global _uia_mod
    if _uia_mod is None:
        _ensure_dpi()
        import uiautomation as uia
        _uia_mod = uia
    return _uia_mod
def _session(fn):
    uia = _uia()
    try:
        with uia.UIAutomationInitializerInThread(): return fn(uia)
    except (UiaError, NotFound, Ambiguous): raise
    except Exception as e: raise UiaError(str(e)) from e
def _exe_name(pid):
    # A permission failure gives an empty exe. Enumeration continues.
    if not pid: return ""
    try: return psutil.Process(int(pid)).name() or ""
    except Exception: return ""
def _one_window(hwnd):
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    _thread, pid = win32process.GetWindowThreadProcessId(hwnd); pid = int(pid)
    return {"hwnd": int(hwnd), "pid": pid, "title": clip_text(win32gui.GetWindowText(hwnd) or "", _TM),
            "cls": clip_text(win32gui.GetClassName(hwnd) or "", _TM), "exe": _exe_name(pid),
            "rect": [int(left), int(top), int(right - left), int(bottom - top)],
            "visible": bool(win32gui.IsWindowVisible(hwnd)), "minimized": bool(win32gui.IsIconic(hwnd))}
def list_windows():
    """Top-level windows of all processes."""
    _ensure_dpi(); out, err = [], []
    def cb(hwnd, _):
        try: out.append(_one_window(int(hwnd)))
        except Exception as e:
            err.append(e); return False
        return True
    try: win32gui.EnumWindows(cb, None)
    except Exception as e: raise UiaError("list_windows") from e
    if err: raise UiaError("list_windows") from err[0]
    return out
def find_window(spec):
    """#hwnd, @focus, title/class. Ambiguous if tied."""
    if spec is None or not str(spec).strip(): raise NotFound("empty")
    spec = str(spec).strip()
    if len(spec) > _SM: raise UiaError("spec too long")
    if spec.casefold() == "@focus" or spec.startswith("#"):
        _ensure_dpi()
        try:
            hwnd = int(win32gui.GetForegroundWindow() or 0) if spec.casefold() == "@focus" else int(spec[1:].strip(), 0)
        except ValueError as e: raise NotFound(spec) from e
        if hwnd <= 0 or not win32gui.IsWindow(hwnd): raise NotFound(spec)
        return int(hwnd)
    wins = [w for w in list_windows() if w["visible"] or w["minimized"]]  # exclude hidden IME
    kind, group = match_windows(spec, wins)
    if kind != "one": raise Ambiguous(group) if kind == "ambiguous" else NotFound(spec)
    return int(group[0]["hwnd"])
def _region(region):
    if region is None: return None
    try: left, top, width, height = (int(x) for x in region)
    except (TypeError, ValueError) as e: raise UiaError("region") from e
    return [left, top, width, height]
def _rect(ctrl):
    try:
        r = ctrl.BoundingRectangle
        wfn, hfn = getattr(r, "width", None), getattr(r, "height", None)
        width = wfn() if callable(wfn) else r.right - r.left
        height = hfn() if callable(hfn) else r.bottom - r.top
        return [int(r.left), int(r.top), int(width), int(height)]
    except Exception as e: raise UiaError("rect") from e
def _rid(ctrl):
    try: rid = ctrl.GetRuntimeId()
    except Exception as e: raise UiaError("runtime id") from e
    return [] if not rid else [int(x) for x in rid]
def _password(ctrl, uia):
    # An unsupported property means not a password. If True, value is not read.
    try:
        if ctrl.GetPropertyValue(30019): return True
    except Exception: pass
    try:
        leg = ctrl.GetPattern(uia.PatternId.LegacyIAccessiblePattern)
        raw = getattr(leg, "pattern", None) if leg else None
        return bool(raw is not None and getattr(raw, "CurrentIsPassword", False))
    except Exception: return False
def _pval(ctrl, uia, password, max_chars):
    p = uia.PatternId
    order = (("invoke", p.InvokePattern), ("toggle", p.TogglePattern), ("value", p.ValuePattern),
             ("select", p.SelectionItemPattern), ("expand", p.ExpandCollapsePattern))
    got = {n: pat for n, pid in order if (pat := ctrl.GetPattern(pid)) is not None}
    names = [n for n, _pid in order if n in got]
    if password: return "", names
    if "value" in got:
        raw = got["value"].Value
        return clip_text("" if raw is None else str(raw), max_chars), names
    rng = ctrl.GetPattern(p.RangeValuePattern)  # value only, not put in the pattern name
    if rng is not None: return clip_text(_fmt_num(rng.Value), max_chars), names
    if "toggle" not in got: return "", names
    st = int(got["toggle"].ToggleState)
    return _TOGGLE.get(st, str(st)), names
def _el(ctrl, uia, depth, region, max_chars):
    rect, name = _rect(ctrl), clip_text(getattr(ctrl, "Name", "") or "", _NM)
    typ = resolve_type(getattr(ctrl, "ControlTypeName", "") or "", name)
    if typ is None or rect[2] <= 0 or rect[3] <= 0 or (region and not _intersects(rect, region)):
        return None  # zero size or outside the region. Off-screen is handled by the caller
    password = _password(ctrl, uia)
    value, patterns = _pval(ctrl, uia, password, max_chars)
    try:
        enabled, aid = bool(ctrl.IsEnabled), clip_text(getattr(ctrl, "AutomationId", "") or "", _NM)
    except Exception as e: raise UiaError("element props") from e
    return {"n": None, "type": typ, "name": name, "value": value, "aid": aid, "rid": _rid(ctrl), "rect": rect,
            "src": "uia", "enabled": enabled, "password": bool(password), "patterns": patterns, "depth": int(depth)}
def _kids(ctrl):
    try: return list(ctrl.GetChildren() or [])
    except Exception as e: raise UiaError("children") from e
def _dfs(root, node_budget, time_budget, max_depth, state):
    """Stack traversal. Budget per child. If IsOffscreen, children are skipped too (negative coordinates are kept)."""
    deadline, stack = time.monotonic() + float(time_budget), [(root, 0)]
    while stack:
        if state["n"] >= node_budget or time.monotonic() >= deadline:
            state["truncated"] = True; return
        ctrl, depth = stack.pop(); state["n"] += 1
        try: off = bool(ctrl.IsOffscreen)
        except Exception as e: raise UiaError("offscreen") from e
        yield ctrl, depth, off
        if off or depth >= max_depth: continue  # root = 0. Nodes at the limit are included, their children are cut
        buf = []
        for ch in _kids(ctrl):
            if state["n"] + len(buf) >= node_budget or time.monotonic() >= deadline:
                state["truncated"] = True; break
            buf.append(ch)
        stack.extend((ch, depth + 1) for ch in reversed(buf))
def _root(uia, hwnd):
    if not win32gui.IsWindow(hwnd): raise UiaError("invalid hwnd")
    ctrl = uia.ControlFromHandle(int(hwnd))
    if not ctrl: raise UiaError("no control")
    return ctrl
def take(hwnd, max_elements=150, node_budget=2500, time_budget=8.0, max_depth=14, region=None, max_value_chars=80):
    """Snapshot. region=[l,t,w,h]. value comes from Value -> RangeValue -> Toggle, max_value_chars."""
    def run(uia):
        hwnd_i = int(hwnd)
        _thread, pid = win32process.GetWindowThreadProcessId(hwnd_i); pid = int(pid)
        title = clip_text(win32gui.GetWindowText(hwnd_i) or "", _TM)
        cls = clip_text(win32gui.GetClassName(hwnd_i) or "", _TM)
        elements, state = [], {"n": 0, "truncated": False}
        cap, mvc, reg = max(0, int(max_elements)), max(0, int(max_value_chars)), _region(region)
        walk = _dfs(_root(uia, hwnd_i), int(node_budget), float(time_budget), int(max_depth), state)
        for ctrl, depth, off in walk:
            if off: continue
            el = _el(ctrl, uia, depth, reg, mvc)
            if el is None: continue
            if len(elements) >= cap:
                state["truncated"] = True; break
            elements.append(el)
        return {"hwnd": hwnd_i, "pid": pid, "title": title, "cls": cls, "exe": _exe_name(pid), "ts": time.time(),
                "truncated": bool(state["truncated"]), "elements": elements}
    return _session(run)
def _tail(raw, n):
    """Last n chars of the document. Start=0 End=1, Character=0."""
    if n <= 0: return ""
    try:
        clone = raw.Clone()
        clone.MoveEndpointByRange(0, raw, 1); clone.MoveEndpointByUnit(0, 0, -int(n))
        return clone.GetText(int(n)) or ""
    except Exception as e: raise UiaError("text tail") from e
def body_text(hwnd, max_chars=8000):
    """Tail of the longest TextPattern. If it hits 100k chars, the real tail of that document."""
    def run(uia):
        mc, state, best_len, best = max(0, min(int(max_chars), _CAP)), {"n": 0, "truncated": False}, -1, ""
        for ctrl, _d, off in _dfs(_root(uia, int(hwnd)), 2500, 8.0, 14, state):
            if off: continue
            pat = ctrl.GetPattern(uia.PatternId.TextPattern)
            if not pat: continue
            doc = pat.DocumentRange; probe = doc.GetText(_CAP) or ""
            length, text = (_CAP, _tail(doc.pattern, mc)) if len(probe) >= _CAP else (len(probe), probe)
            if length > best_len: best_len, best = length, text
        return "" if best_len < 0 else clip_tail(best, mc)
    return _session(run)
def _same_rid(a, b):
    try: return bool(a) and bool(b) and [int(x) for x in a] == [int(x) for x in b]
    except (TypeError, ValueError): return False
def _locate(uia, hwnd, saved, want_ctrl):
    alts = []
    for ctrl, depth, off in _dfs(_root(uia, int(hwnd)), 2500, 8.0, 14, {"n": 0, "truncated": False}):
        if off: continue
        el = _el(ctrl, uia, depth, None, 80)
        if el is None: continue
        same = el["type"] == saved.get("type") and el["name"] == (saved.get("name") or "")
        item = ctrl if want_ctrl else el
        if _same_rid(el["rid"], saved.get("rid")):
            if same: return item
            continue  # If type or name changes, the RuntimeId is discarded
        if same and el["aid"] == (saved.get("aid") or ""): alts.append(item)
    return alts[0] if len(alts) == 1 else None
def reresolve(saved_el, hwnd):
    """RuntimeId + type + name, otherwise only when aid + type + name is unique."""
    if not isinstance(saved_el, dict): return None
    return _session(lambda uia: _locate(uia, int(hwnd), saved_el, False))
def control_of(el, hwnd):
    """Current UIA control. UiaError if none or several."""
    if not isinstance(el, dict): raise UiaError("element")
    found = _session(lambda uia: _locate(uia, int(hwnd), el, True))
    if found is None: raise UiaError("control not found")
    return found
def selftest():
    """Rank, type and clipping without the OS."""
    rows = [("Notepad", "Notepad", "Notepad", 1), ("NOTEPAD", "x", "Notepad", 1), ("pad", "Notepad", "Notepad", 2),
            ("Note", "Notepad", "X", 3), ("pad", "Notepad", "X", 4), ("zzz", "Notepad", "Notepad", 0)]
    assert all(rank_match(a, b, c) == d for a, b, c, d in rows)
    calc = [{"hwnd": 1, "title": "Calc", "cls": "CalcFrame"},
            {"hwnd": 2, "title": "Calculator", "cls": "ApplicationFrameWindow"}]
    kind, group = match_windows("Calc", calc)
    assert kind == "one" and group[0]["hwnd"] == 1
    duo = [{"hwnd": 1, "title": "Notepad", "cls": "Notepad"}, {"hwnd": 2, "title": "Notepad", "cls": "Notepad"}]
    assert match_windows("Notepad", duo)[0] == "ambiguous" and match_windows("nowindow", calc)[0] == "none"
    kind, group = match_windows("no", [{"hwnd": 7, "title": "nope", "cls": "Window"}, {"hwnd": 8, "title": "zzz", "cls": "Notebook"}])
    assert kind == "one" and group[0]["hwnd"] == 8
    types = [("Button", "OK", "B"), ("EditControl", "", "E"), ("CheckBox", "", "C"), ("Hyperlink", "a", "K"),
             ("Image", "", "I"), ("Window", "Title", "W"), ("MenuItem", "File", "M"), ("ListItem", "", "L"), ("Slider", "", "T"),
             ("Pane", "", None), ("Group", "", None), ("TitleBar", "", None), ("Thumb", "", None), ("Separator", "", None),
             ("ScrollBar", "", None), ("Custom", "", None), ("Pane", "Body", "T"), ("Unknown", "", None), ("Unknown", "txt", "T")]
    assert all(resolve_type(a, b) == c for a, b, c in types)
    assert clip_text("abcdefghij", 4) == "abcd" and clip_tail("abcd", 2) == "cd" and clip_text(None, 3) == ""
    assert clip_tail("ab", 0) == "" and _fmt_num(1.25) == "1.25" and len(Ambiguous([1, 2]).candidates) == 2
    assert _intersects([-100, -20, 50, 40], [-80, -10, 10, 10]) and not _intersects([0, 0, 10, 10], [10, 0, 5, 5])
    assert not _intersects([0, 0, 0, 5], [0, 0, 2, 2]); print("selftest ok")
if __name__ == "__main__":
    selftest()
