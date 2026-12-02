"""hands CLI. Sends a command to the daemon and prints its text as UTF-8. No side effects on import. Raises SystemExit instead of sys.exit."""
PROTO, MAX_SHORT, MAX_TEXT = 1, 300, 8000
import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
DAEMON_PY = _os.path.join(_HERE, "daemon.py")
_pw = _os.path.join(_os.path.dirname(_sys.executable), "pythonw.exe")
PYTHONW = _pw if _os.path.isfile(_pw) else _sys.executable
_NW, _DET = 0x08000000, 0x00000008  # CREATE_NO_WINDOW | DETACHED_PROCESS
_GOOD = ("OK", "CHANGED", "NOCHANGE")
_VALUE = {"--max": "max", "--max-chars": "max_chars", "--region": "region", "--width": "width", "--win": "win", "--until": "until", "--gone": "gone", "--timeout": "timeout", "--days": "days", "--count": "count", "--mod": "mod", "--root": "root", "--tail": "tail", "--grep": "grep"}
_BOOL = {"--ocr": "ocr", "--real": "real", "--confirm": "confirm", "--secret-stdin": "secret_stdin", "--resume": "resume", "--right": "right", "--double": "double", "--skeleton": "skeleton", "--post": "post"}
_ALLOW = {"ls": set(), "see": {"max", "ocr", "region", "root", "skeleton"}, "read": {"max_chars", "tail", "grep"}, "look": {"region", "width"}, "click": {"win", "real", "confirm", "right", "double", "count", "mod", "post"}, "hover": {"win", "real", "mod", "post"}, "type": {"secret_stdin", "confirm"}, "key": {"win", "confirm"}, "scroll": {"win", "real", "mod", "post"}, "drag": {"confirm", "win", "real", "right", "mod", "post"}, "takeover": set(), "ask": {"confirm"}, "wait": {"until", "gone", "timeout"}, "do": {"confirm"}, "run": {"win", "confirm", "resume"}, "rec": set(), "recipes": set(), "stop": set(), "status": set(), "monitors": set(), "stats": {"days"}}
_RESUME = "ERROR\nThere is no command to release a stop. A human must press Ctrl+Alt+Shift+F12 or delete the STOP file."
_ZERO = ("ls", "recipes", "stop", "status", "monitors")

def cap(s, n, label):
    if not isinstance(s, str) or "\x00" in s or len(s) > n or not s.strip():
        raise ValueError(label + " rejected (length or content)")
    return s

def as_int(s, name, lo, hi):
    try: v = int(str(s).strip(), 10)
    except ValueError: raise ValueError(name + " is not an integer") from None
    if v < lo or v > hi: raise ValueError(name + " out of range")
    return v

def as_timeout(s):
    s = cap(str(s), 20, "timeout")
    try: v = float(s)
    except ValueError: raise ValueError("timeout is not a number") from None
    if not (0 < v <= 3600): raise ValueError("timeout out of range")
    return v

def parse_region(s):
    # Virtual screen: left/top can be negative.
    p = cap(s, 80, "region").split(",")
    if len(p) != 4: raise ValueError("region must be l,t,w,h")
    return [as_int(x, "region", *((-100000, 100000) if i < 2 else (1, 20000))) for i, x in enumerate(p)]

def exit_code(text):
    # Only the word before the parenthesis counts, e.g. NOCHANGE(unclear if pressed).
    first = text.splitlines()[0].strip() if isinstance(text, str) and text else "ERROR"
    return 0 if first.split(" ", 1)[0].split("(", 1)[0] in _GOOD else 1

def render(resp):
    if not isinstance(resp, dict): return "ERROR\nbad response format"
    text = resp.get("text")
    if isinstance(text, str) and text.strip(): return text
    raw = resp.get("status") if isinstance(resp.get("status"), str) else ""
    status = (raw.split() or ["ERROR"])[0]
    reason = resp.get("reason")
    reason = " ".join(reason.split())[:200] if isinstance(reason, str) else ""
    if status == "BLOCKED" and reason: return "BLOCKED " + reason
    return status + ("\n" + reason if reason else "")

def decode_secret(data):
    # Byte cap assumes 4-byte UTF-8 characters. Character cap is MAX_TEXT.
    if not isinstance(data, (bytes, bytearray)) or len(data) > MAX_TEXT * 4 + 2:
        raise ValueError("secret text too long")
    try: text = bytes(data).decode("utf-8")
    except UnicodeDecodeError: raise ValueError("secret text encoding") from None
    if text.endswith("\r\n"): text = text[:-2]
    elif text.endswith(("\n", "\r")): text = text[:-1]
    return cap(text, MAX_TEXT, "secret text")

def tokenize(argv):
    flags, bools, pos, i = {}, set(), [], 0
    while i < len(argv):
        a = argv[i]
        if a in _VALUE:
            if i + 1 >= len(argv) or _VALUE[a] in flags: raise ValueError(a + " needs a value")
            flags[_VALUE[a]] = argv[i + 1]; i += 2; continue
        if a in _BOOL:
            if _BOOL[a] in bools: raise ValueError(a + " given twice")
            bools.add(_BOOL[a]); i += 1; continue
        if isinstance(a, str) and a.startswith("--"): raise ValueError("unknown argument")
        pos.append(a); i += 1
    if len(pos) > 40: raise ValueError("too many arguments")
    return flags, bools, pos

def _opt(a, flags, bools, *keys):
    if "win" in keys and "win" in flags: a["win"] = cap(flags["win"], MAX_SHORT, "window")
    if "region" in keys and "region" in flags: a["region"] = parse_region(flags["region"])
    if "confirm" in keys and "confirm" in bools: a["confirm"] = True
    return a

def _num(s):
    return as_int(s, "number", 0, 2_000_000_000)

def _mods(s):
    m = [x.strip().lower() for x in cap(s, 40, "mod").split(",") if x.strip()]
    if not m or any(x not in ("ctrl", "shift", "alt") for x in m) or len(set(m)) != len(m):
        raise ValueError("--mod takes ctrl,shift,alt")
    return m

def _mouse_opts(a, flags, bools):
    if "real" in bools: a["real"] = True
    if "post" in bools: a["post"] = True  # window messages only (use only in apps you have tested)
    if "right" in bools: a["button"] = "right"
    if "double" in bools: a["count"] = 2
    if "count" in flags:
        if "double" in bools: raise ValueError("--double and --count cannot be combined")
        a["count"] = as_int(flags["count"], "count", 1, 3)
    if "mod" in flags: a["mods"] = _mods(flags["mod"])
    return a

def _target(t):
    # @x,y = pixel coordinates in the last look image. Digits = element number. Anything else = name.
    if t.startswith("@"):
        p = t[1:].split(",")
        if len(p) != 2: raise ValueError("@x,y")
        return {"at": [as_int(p[0], "x", 0, 20000), as_int(p[1], "y", 0, 20000)]}
    return {"n": _num(t)} if t.isdigit() else {"name": cap(t, MAX_SHORT, "name")}

def _args(cmd, flags, bools, pos):
    if (set(flags) | bools) - _ALLOW[cmd]: raise ValueError("argument not valid for this command")
    if cmd in _ZERO:
        if pos: raise ValueError(cmd)
        return {}
    if cmd == "takeover":
        if len(pos) != 1 or pos[0] not in ("on", "off"): raise ValueError("takeover on|off")
        return {"op": pos[0]}
    if cmd == "stats":
        if pos: raise ValueError("stats")
        return {"days": as_int(flags["days"], "days", 1, 3650)} if "days" in flags else {}
    if cmd == "see":
        if len(pos) != 1: raise ValueError("see <window>")
        a = {"win": cap(pos[0], MAX_SHORT, "window")}
        if "max" in flags: a["max"] = as_int(flags["max"], "max", 1, 500)
        if "ocr" in bools: a["ocr"] = True
        if "root" in flags: a["root"] = _num(flags["root"])
        if "skeleton" in bools: a["skeleton"] = True
        return _opt(a, flags, bools, "region")
    if cmd == "read":
        if len(pos) != 1: raise ValueError("read <window>")
        a = {"win": cap(pos[0], MAX_SHORT, "window")}
        if "max_chars" in flags: a["max_chars"] = as_int(flags["max_chars"], "max-chars", 1, 200000)
        if "tail" in flags: a["tail"] = as_int(flags["tail"], "tail", 0, 5000)  # last N lines (0 = all), blank lines collapsed
        if "grep" in flags: a["grep"] = cap(flags["grep"], MAX_SHORT, "grep")  # only lines matching this regex (case-insensitive)
        return a
    if cmd == "look":
        if len(pos) != 1: raise ValueError("look <window|n>")  # a numeric token is an element number
        a = {"n": _num(pos[0])} if pos[0].isdigit() else {"win": cap(pos[0], MAX_SHORT, "window")}
        if "width" in flags: a["width"] = as_int(flags["width"], "width", 16, 4096)
        return _opt(a, flags, bools, "region")
    if cmd in ("click", "hover"):
        if len(pos) != 1: raise ValueError(cmd + " <n|name|@x,y>")
        a = _mouse_opts(_target(pos[0]), flags, bools)
        return _opt(a, flags, bools, "win", "confirm")
    if cmd == "type":
        if "secret_stdin" in bools:  # plain text is filled from stdin only
            if len(pos) != 1: raise ValueError("type <n> --secret-stdin")
            a = {"n": _num(pos[0]), "secret_stdin": True}
        elif len(pos) == 2:
            a = {"n": _num(pos[0]), "text": cap(pos[1], MAX_TEXT, "text")}
        else:
            raise ValueError("type <n> <text>")
        return _opt(a, flags, bools, "confirm")
    if cmd == "key":
        if len(pos) != 1: raise ValueError("key <spec>")
        return _opt({"spec": cap(pos[0], 200, "key")}, flags, bools, "win", "confirm")
    if cmd == "scroll":
        if len(pos) != 2: raise ValueError("scroll <n|name|@x,y> <lines>")
        lines = as_int(pos[1], "lines", -100, 100)
        if lines == 0: raise ValueError("lines must not be 0")
        a = _mouse_opts(_target(pos[0]), flags, bools)
        a["lines"] = lines
        return _opt(a, flags, bools, "win")
    if cmd == "drag":
        if len(pos) != 2: raise ValueError("drag <n|name|@x,y> <n|name|@x,y>")
        a = _mouse_opts(_target(pos[0]), flags, bools)
        b = _target(pos[1])
        a["m"] = b["n"] if "n" in b else (b.get("name") or "@%d,%d" % tuple(b["at"]))
        return _opt(a, flags, bools, "win", "confirm")
    if cmd == "ask":
        if len(pos) < 2: raise ValueError("ask <window> <text>")  # split tokens are joined with spaces
        return _opt({"win": cap(pos[0], MAX_SHORT, "window"), "text": cap(" ".join(pos[1:]), 2000, "text")}, flags, bools, "confirm")
    if cmd == "wait":
        if len(pos) != 1 or (("until" in flags) == ("gone" in flags)):
            raise ValueError("wait <window> (--until R | --gone R)")
        key = "until" if "until" in flags else "gone"
        a = {"win": cap(pos[0], MAX_SHORT, "window"), key: cap(flags[key], MAX_SHORT, key)}
        if "timeout" in flags: a["timeout"] = as_timeout(flags["timeout"])
        return a
    if cmd == "do":
        if not pos: raise ValueError("do")  # split tokens are joined with spaces
        return _opt({"script": cap(" ".join(pos), MAX_TEXT, "script")}, flags, bools, "confirm")
    if cmd == "rec":
        if len(pos) == 1 and pos[0] == "stop": return {"op": "stop"}
        if len(pos) == 3 and pos[0] == "start":
            return {"op": "start", "app": cap(pos[1], MAX_SHORT, "app"), "name": cap(pos[2], MAX_SHORT, "name")}
        raise ValueError("rec start <app> <name> | rec stop")
    if cmd == "run":
        if len(pos) != 2: raise ValueError("run <app> <name>")  # --resume is for recipes; it does not release a stop
        a = {"app": cap(pos[0], MAX_SHORT, "app"), "name": cap(pos[1], MAX_SHORT, "name")}
        if "resume" in bools: a["resume"] = True
        return _opt(a, flags, bools, "win", "confirm")
    raise ValueError("unknown command")

def build_request(argv):
    if not argv or not isinstance(argv[0], str) or argv[0] not in _ALLOW:
        raise ValueError("usage: hands <command> ...")
    flags, bools, pos = tokenize(argv[1:])
    return _wire(argv[0], _args(argv[0], flags, bools, pos))

def _wire(cmd, a):
    # Rename to the daemon-side argument names. Tests (_args table) see the CLI names unchanged.
    a = dict(a)
    if "win" in a: a["window"] = a.pop("win")
    if cmd == "ask": a["goal"] = a.pop("text")
    if cmd == "do": a["steps"] = a.pop("script")
    if cmd == "drag": a["to"] = a.pop("m")
    if cmd == "rec": cmd = "rec_" + a.pop("op")
    return {"proto": PROTO, "cmd": cmd, "args": a}

def prepare(argv):
    """resume only prints guidance and is never sent to the daemon."""
    if list(argv[:1]) == ["resume"]:
        if len(argv) != 1: raise ValueError("there is no resume command")
        return 1, _RESUME
    return None, build_request(argv)

def read_info():
    import json, os
    base = os.environ.get("HANDS_BASE", "").strip()
    if not base:
        local = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
        base = os.path.join(local, "hands")
    with open(os.path.join(base, "daemon.json"), "r", encoding="utf-8") as f:
        data = json.load(f)
    addr = data.get("address") if isinstance(data, dict) else None
    if isinstance(addr, list) and len(addr) == 2:
        addr = (str(addr[0]), int(addr[1]))  # [host, port] means TCP
    elif not isinstance(addr, str) or not addr:
        raise ValueError("address")
    key = data.get("authkey")  # even-length hex, a byte list, otherwise utf-8
    if isinstance(key, str) and key:
        hd = set("0123456789abcdefABCDEF")
        key_b = bytes.fromhex(key) if len(key) % 2 == 0 and set(key) <= hd else key.encode("utf-8")
    elif isinstance(key, list) and key and all(isinstance(i, int) and 0 <= i <= 255 for i in key):
        key_b = bytes(key)
    else:
        raise ValueError("authkey")
    return addr, key_b

def spawn_daemon():
    import subprocess
    subprocess.Popen([PYTHONW, DAEMON_PY, "run"], creationflags=_NW | _DET, close_fds=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

def transact(payload, info):
    from multiprocessing.connection import Client
    args = payload.get("args") or {}
    timeout = 90.0
    if payload.get("cmd") == "wait": timeout = min(3700.0, float(args.get("timeout") or 60) + 20)
    elif payload.get("cmd") == "do": timeout = 180.0
    conn = Client(info[0], authkey=info[1])
    try:
        conn.send(payload)  # pickle {proto,cmd,args}
        if not conn.poll(timeout): raise TimeoutError("daemon response timed out")
        return conn.recv()
    finally:
        conn.close()

def roundtrip(payload, info, retry):
    # If the proto differs, resend once on a new connection.
    resp = transact(payload, info)
    ok = lambda r: isinstance(r, dict) and "status" in r and r.get("reason") != "proto"
    if retry and not ok(resp):
        resp = transact(payload, info)
    if ok(resp): return resp
    return {"proto": PROTO, "status": "ERROR", "text": "ERROR\nprotocol mismatch"}

def call_daemon(payload):
    import time
    try:
        return roundtrip(payload, read_info(), True)
    except Exception as first:
        last = str(first).splitlines()[0][:160]
    try:
        spawn_daemon()
    except Exception as e:
        return {"proto": PROTO, "status": "ERROR", "text": "ERROR\ncould not start the daemon: " + str(e).splitlines()[0][:160]}
    end = time.monotonic() + 8.0
    while time.monotonic() < end:
        time.sleep(0.2)
        try:
            return roundtrip(payload, read_info(), True)
        except Exception as e:
            last = str(e).splitlines()[0][:160]
    return {"proto": PROTO, "status": "ERROR", "text": "ERROR\ncould not connect to the daemon: " + last}

def emit(text):
    import sys
    if len(text) > 200000: text = text[:200000] + "\n…"
    if not text.endswith("\n"): text += "\n"
    try:
        sys.stdout.buffer.write(text.encode("utf-8", "replace")); sys.stdout.buffer.flush()
    except BrokenPipeError:
        raise SystemExit(1) from None

def main(argv=None):
    import sys
    if argv is None: argv = sys.argv[1:]
    try:
        code, obj = prepare(argv)
        if code is not None:
            emit(obj); return code
        if obj["args"].pop("secret_stdin", False):
            obj["args"]["text"] = decode_secret(sys.stdin.buffer.read(MAX_TEXT * 4 + 3))
            obj["args"]["secret"] = True
        text = render(call_daemon(obj))
        emit(text)
        return exit_code(text)
    except Exception as e:
        emit("ERROR\n" + str(e).replace("\n", " ")[:300])
        return 1

def selftest():
    def ok(argv, cmd, **kw):
        req = build_request(argv)
        assert req == _wire(cmd, kw), (argv, req)
        return req
    ok(["ls"], "ls"); ok(["recipes"], "recipes"); ok(["stop"], "stop"); ok(["status"], "status"); ok(["monitors"], "monitors")
    ok(["see", "Notepad", "--max", "10", "--ocr", "--region", "-10,0,100,200"], "see", win="Notepad", max=10, ocr=True, region=[-10, 0, 100, 200])
    ok(["read", "Note", "--max-chars", "100"], "read", win="Note", max_chars=100)
    ok(["read", "Note", "--tail", "30", "--grep", "err"], "read", win="Note", tail=30, grep="err")
    ok(["look", "9", "--width", "320"], "look", n=9, width=320); ok(["look", "win1"], "look", win="win1")
    ok(["click", "12", "--win", "Note", "--real", "--confirm"], "click", n=12, win="Note", real=True, confirm=True)
    ok(["click", "save"], "click", name="save"); ok(["type", "4", "hello"], "type", n=4, text="hello")
    assert "text" not in ok(["type", "3", "--secret-stdin"], "type", n=3, secret_stdin=True)["args"]
    ok(["key", "ctrl+s", "--win", "Note"], "key", spec="ctrl+s", win="Note")
    ok(["scroll", "5", "-3"], "scroll", n=5, lines=-3)
    ok(["drag", "1", "2", "--confirm"], "drag", n=1, m=2, confirm=True)
    ok(["drag", "@10,20", "@30,40", "--mod", "shift"], "drag", at=[10, 20], m="@30,40", mods=["shift"])
    ok(["scroll", "@5,6", "3", "--mod", "ctrl"], "scroll", at=[5, 6], lines=3, mods=["ctrl"])
    ok(["click", "@1,2", "--count", "3", "--right"], "click", at=[1, 2], count=3, button="right")
    ok(["see", "win1", "--root", "12", "--skeleton"], "see", win="win1", root=12, skeleton=True)
    ok(["takeover", "on"], "takeover", op="on")
    ok(["takeover", "off"], "takeover", op="off")
    ok(["click", "3", "--post"], "click", n=3, post=True)
    ok(["ask", "win1", "a", "b"], "ask", win="win1", text="a b")
    ok(["wait", "Notepad", "--until", "save", "--timeout", "2.5"], "wait", win="Notepad", until="save", timeout=2.5)
    ok(["wait", "Notepad", "--gone", "dialog"], "wait", win="Notepad", gone="dialog")
    ok(["do", "click 3; type 4 abc", "--confirm"], "do", script="click 3; type 4 abc", confirm=True)
    ok(["rec", "start", "app", "name"], "rec", op="start", app="app", name="name"); ok(["rec", "stop"], "rec", op="stop")
    ok(["run", "app", "name", "--resume", "--win", "Note"], "run", app="app", name="name", resume=True, win="Note")
    ok(["stats", "--days", "7"], "stats", days=7); ok(["stats"], "stats")
    assert prepare(["resume"]) == (1, _RESUME)
    assert exit_code("OK") == exit_code("CHANGED") == exit_code("NOCHANGE(unclear if pressed)") == 0
    assert exit_code("BLOCKED busy") == exit_code("NEED_CONFIRM") == exit_code("AMBIGUOUS") == exit_code("STOPPED") == exit_code("ERROR") == 1
    assert decode_secret("\uac00\r\n".encode()) == "\uac00" and render({"text": "OK\nbody"}) == "OK\nbody"
    assert render({"status": "BLOCKED", "reason": "terminal"}) == "BLOCKED terminal"
    for bad in ([], ["nope"], ["ls", "--ocr"], ["resume", "x"], ["wait", "a", "--until", "b", "--gone", "c"],
                ["type", "1", "x", "--secret-stdin"], ["scroll", "1", "0"], ["see", "a", "--region", "0,0,0,1"], ["rec"]):
        try: prepare(bad)
        except ValueError: continue
        raise AssertionError(bad)
    print("selftest OK")

if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["--selftest"]: selftest()
    else: raise SystemExit(main(sys.argv[1:]))
