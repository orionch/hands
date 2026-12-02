# daemon.py — resident hands daemon. Request {"proto","cmd","args"} -> Result.
"""Resident process. python daemon.py run. Importing creates no windows, threads or files."""
import importlib, json, os, queue, sys, tempfile, threading, time, traceback
import ctypes
from ctypes import wintypes
from multiprocessing.connection import Listener

PROTO = 1
READS = frozenset({"ls", "see", "read", "look", "status", "monitors", "stats", "recipes", "wait"})
MUTATE = frozenset({"click", "type", "key", "scroll", "drag", "hover"})
_FAIL = frozenset({"BLOCKED", "ERROR", "STOPPED", "NEED_CONFIRM", "AMBIGUOUS"})


def M(name):
    return importlib.import_module(name)


def _dir():
    """State dir: $HANDS_BASE if set, else %LOCALAPPDATA%\\hands."""
    env = os.environ.get("HANDS_BASE")
    if env and env.strip():
        return env.strip()
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    return os.path.join(base, "hands")


def _tag():
    """Suffix for the pipe and mutex names. Empty by default; with HANDS_BASE set,
    a short hash of the state dir so two daemons with different state dirs never collide."""
    env = os.environ.get("HANDS_BASE")
    if not (env and env.strip()):
        return ""
    import hashlib
    return "_" + hashlib.md5(os.path.abspath(env.strip()).casefold().encode("utf-8")).hexdigest()[:8]


def _pythonw():
    """pythonw.exe next to the running interpreter when present (no console window), else sys.executable."""
    cand = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return cand if os.path.isfile(cand) else sys.executable


def _user():
    u = os.environ.get("USERNAME") or os.environ.get("USER") or "user"
    return "".join(c for c in u if c.isalnum() or c in "._-")[:40] or "user"


class Daemon:
    """Ticket numbers, command routing, UIA worker thread. There is no resume command."""

    def __init__(self, state_dir=None):
        self.state_dir = state_dir or _dir()
        os.makedirs(self.state_dir, exist_ok=True)
        self.refs, self.key2n, self.snaps = {}, {}, {}
        self.last_see = None
        self.busy_until, self.recipes, self.recording = {}, {}, None
        self.next_n = self.reserved = 0
        self.req_timeout, self.idle_sec = 30.0, 1800.0
        self.ocr_min, self.max_elements, self.max_value = 5, 150, 80
        self.settle_max, self.settle_stable, self.snap_budget, self.diff_max = 1.5, 0.15, 3.0, 12
        self._lk, self._gen, self._q = threading.RLock(), 0, queue.Queue()
        self._worker = self.listener = self._mutex = None
        self._shut = False
        self._inbox = queue.Queue()
        self.last_activity = time.time()
        self._ocr_inst = None
        self._cur_cmd = ""
        self._load_cfg()
        self._load_seq()  # the number ceiling is raised only once, at construction
        self.recipes = self._read_json(self._p("recipes.json"), {}) or {}
        if not isinstance(self.recipes, dict):
            self.recipes = {}
        self._handlers = {
            "ls": self._cmd_ls, "see": self._cmd_see, "read": self._cmd_read, "look": self._cmd_look,
            "click": lambda a: self._mutate("click", a), "type": lambda a: self._mutate("type", a),
            "key": lambda a: self._mutate("key", a), "scroll": lambda a: self._mutate("scroll", a),
            "drag": lambda a: self._mutate("drag", a), "hover": lambda a: self._mutate("hover", a), "ask": self._cmd_ask, "wait": self._cmd_wait,
            "do": self._cmd_do, "rec_start": self._cmd_rec_start, "rec_stop": self._cmd_rec_stop,
            "run": self._cmd_run, "recipes": self._cmd_recipes, "status": self._cmd_status,
            "monitors": self._cmd_monitors, "stats": self._cmd_stats, "takeover": self._cmd_takeover,
        }

    def _p(self, name):
        return os.path.join(self.state_dir, name)

    def _read_json(self, path, default):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.loads(f.read())
        except Exception:
            return default

    def _atomic_write(self, path, blob):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix="h.", dir=os.path.dirname(path) or ".")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(blob)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except Exception:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise

    def _atomic_json(self, path, obj):
        self._atomic_write(path, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def _jsonl_add(self, path, obj):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "ab") as f:
            f.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())

    def _jsonl_read(self, path):
        if not os.path.isfile(path):
            return []
        raw = open(path, "rb").read()
        lines = raw.split(b"\n")
        if raw and not raw.endswith(b"\n"):
            lines = lines[:-1]  # drop a corrupted last line
        out = []
        for ln in lines:
            if not ln.strip():
                continue
            try:
                out.append(json.loads(ln.decode("utf-8")))
            except Exception:
                continue
        return out

    def _log_exc(self, e):
        try:
            blob = (time.strftime("%Y-%m-%dT%H:%M:%S ") + traceback.format_exc() + "\n").encode("utf-8", "replace")
            with open(self._p("daemon.log"), "ab") as f:
                f.write(blob)
                f.flush()
                os.fsync(f.fileno())
        except Exception:
            pass

    def _load_cfg(self):
        cfg = self._read_json(self._p("config.json"), {})
        self.cfg = cfg if isinstance(cfg, dict) else {}
        for k, attr, cast in (("req_timeout", "req_timeout", float), ("ocr_min_elements", "ocr_min", int),
                              ("max_elements", "max_elements", int), ("idle_sec", "idle_sec", float)):
            if k in self.cfg:
                setattr(self, attr, cast(self.cfg[k]))

    def _load_seq(self):
        obj = self._read_json(self._p("seq.json"), {})
        try:
            ceiling = max(0, int((obj or {}).get("ceiling") or 0))
        except (TypeError, ValueError):
            ceiling = 0
        self.next_n = ceiling + 1000
        self.reserved = ((self.next_n // 100) + 1) * 100
        self._atomic_json(self._p("seq.json"), {"ceiling": self.reserved})

    def _alloc(self):
        n, nxt = self.next_n, self.next_n + 1
        need = ((nxt // 100) + 1) * 100
        if need > self.reserved:
            self.reserved = need
            self._atomic_json(self._p("seq.json"), {"ceiling": self.reserved})
        self.next_n = nxt
        return n

    def _clean(self, s, maxlen):
        return M("fmtutil").clean("" if s is None else str(s), int(maxlen))

    def _result(self, status, reason, text):
        reason = "" if reason is None else str(reason)
        body = "" if text is None else str(text)
        head = {"BLOCKED": f"BLOCKED {reason}".strip(), "ERROR": f"ERROR {reason}".strip(),
                "NOCHANGE": "NOCHANGE(unclear if pressed)"}.get(status, status)
        if not body.startswith(head):
            body = head + ("\n" + body if body else "")
        res = M("fmtutil").result(status, reason, body)
        out = {"status": status, "reason": reason, "text": body}
        if isinstance(res, dict):
            if res.get("status") not in (None, ""):
                out["status"] = res.get("status")
            if res.get("reason") is not None:
                out["reason"] = res.get("reason")
            got = res.get("text")
            if isinstance(got, str) and got.startswith(head) and got.count("\n" + head + "\n") == 0:
                out["text"] = got if got == body or len(got) <= len(body) else body
        M("logs").log_tokens(self._cur_cmd or "", out["text"])
        return out

    def _coerce(self, res):
        # The module-level Result returns status/reason/text as is.
        if not isinstance(res, dict) or res.get("status") is None:
            return self._result("ERROR", "action", "")
        status = str(res.get("status"))
        reason = "" if res.get("reason") is None else str(res.get("reason"))
        if res.get("text") is None:
            body = "" if res.get("body") is None else str(res.get("body"))
            return self._result(status, reason, body)
        text = str(res.get("text"))
        M("logs").log_tokens(self._cur_cmd or "", text)
        return {"status": status, "reason": reason, "text": text}

    def _blocked(self, reason):
        return self._result("BLOCKED", reason, "")

    def _fmt_el(self, n, el):
        name = self._clean(el.get("name") or "", 80)
        t = (el.get("type") or "O")[:1]
        if el.get("password"):
            return f"[{n}]{t} {name} =•••"
        val = el.get("value") or ""
        return f"[{n}]{t} {name} ={self._clean(val, 80)}" if val != "" else f"[{n}]{t} {name}"

    def _assign(self, el, hwnd, seen=None):
        # With an aid the key is (hwnd, type, aid). A WinForms Edit changes Name along with its label
        # (`E waiting` -> `E saved:`), so name is not part of the key.
        # Without an aid it is (hwnd, type, "", clean name). hwnd keeps numbers from mixing across windows.
        # If the same key appears again within one snapshot (several unnamed icons, etc.) the order of appearance is appended
        # so each gets a distinct number. Otherwise several elements share one number and the wrong one gets clicked.
        hwnd = int(hwnd)
        typ = str(el.get("type") or "")
        aid = str(el.get("aid") or "")
        if aid:
            key = (hwnd, typ, aid)
        else:
            key = (hwnd, typ, "", self._clean(el.get("name") or "", 200))
        if seen is not None:
            k = seen.get(key, 0)
            seen[key] = k + 1
            if k:
                key = key + ("#", k)
        n = self.key2n.get(key)
        if n is None:
            n = self._alloc()
            self.key2n[key] = n
        e2 = dict(el)
        e2["n"] = n
        e2["name"] = el.get("name") or ""
        if e2.get("password"):
            e2["value"] = ""
        self.refs[n] = {"el": e2, "hwnd": hwnd, "ts": time.time()}
        self._sync_saved_el(e2, hwnd)
        return n

    def _absorb(self, snap):
        hwnd = int(snap["hwnd"])
        els, seen = [], {}
        for el in snap.get("elements") or []:
            n = self._assign(el, hwnd, seen)
            e2 = dict(self.refs[n]["el"])
            if e2.get("value") and not e2.get("password"):
                e2["value"] = self._clean(e2["value"], self.max_value)
                self.refs[n]["el"] = e2
            self._sync_saved_el(e2, hwnd)
            els.append(e2)
        out = dict(snap)
        out["hwnd"], out["elements"] = hwnd, els
        self.snaps[hwnd] = out
        self.last_see = hwnd
        return out

    def _busy(self, hwnd):
        return time.time() < self.busy_until.get(int(hwnd), 0)

    def _win(self, hwnd):
        s = self.snaps.get(int(hwnd)) or {}
        return {"hwnd": int(hwnd), "title": s.get("title") or "", "exe": s.get("exe") or "", "pid": s.get("pid") or 0}

    def _hwnd_from_found(self, found):
        if found is None:
            return None, self._blocked("not_found")
        if isinstance(found, bool):
            return None, self._blocked("not_found")
        if isinstance(found, int):
            return int(found), None
        if isinstance(found, dict):
            if found.get("hwnd") in (None, ""):
                return None, self._blocked("not_found")
            return int(found["hwnd"]), None
        if isinstance(found, (list, tuple)):
            if len(found) != 1:
                return None, self._result("AMBIGUOUS", "window", "")
            return self._hwnd_from_found(found[0])
        try:
            return int(found), None
        except (TypeError, ValueError):
            return None, self._blocked("not_found")

    def _resolve_hwnd(self, window):
        # An integer hwnd is used without window search. Only specs such as a title go through find_window.
        if window in (None, ""):
            if self.last_see is None:
                return None, self._blocked("stale")
            return int(self.last_see), None
        if isinstance(window, bool):
            return None, self._blocked("stale")
        if isinstance(window, int):
            return int(window), None
        if isinstance(window, str) and window.strip().lstrip("-").isdigit():
            return int(window.strip()), None
        if isinstance(window, dict) and window.get("hwnd") not in (None, ""):
            return int(window["hwnd"]), None
        sn = M("snapshot")
        try:
            found = sn.find_window(window)
        except Exception as e:
            err = self._lookup_window_error(sn, e)
            if err is not None:
                return None, err
            raise
        if found is None or found == {} or found == [] or found == ():
            return None, self._blocked("not_found")
        err = self._lookup_window_error(sn, found)
        if err is not None:
            return None, err
        return self._hwnd_from_found(found)

    def _restore(self, hwnd):
        # A minimized window is restored, as a person would open it from the taskbar, and then read.
        # SW_SHOWNOACTIVATE(4): restore to the original size without stealing focus. The mouse is not used.
        try:
            import ctypes
            u = ctypes.windll.user32
            if not u.IsIconic(int(hwnd)):
                return
            u.ShowWindow(int(hwnd), 4)
            end = time.time() + 1.5
            while u.IsIconic(int(hwnd)) and time.time() < end:
                time.sleep(0.05)
            time.sleep(0.15)  # wait for painting right after restore
        except Exception:
            pass  # if it cannot be restored, the capture below stops with BLOCKED minimized

    def _take(self, hwnd, max_elements=None, region=None, time_budget=None, node_budget=None, max_depth=None):
        self._restore(hwnd)
        kw ={"max_elements": int(max_elements or self.max_elements), "max_value_chars": int(self.max_value)}
        if region is not None:
            kw["region"] = region
        if time_budget is not None:
            kw["time_budget"] = float(time_budget)
        if node_budget is not None:
            kw["node_budget"] = int(node_budget)
        if max_depth is not None:
            kw["max_depth"] = int(max_depth)
        snap = M("snapshot").take(int(hwnd), **kw)
        if not isinstance(snap, dict):
            raise RuntimeError("bad snapshot")
        snap = dict(snap)
        snap["hwnd"] = int(hwnd if snap.get("hwnd") in (None, "") else snap["hwnd"])
        return snap

    def _resolve(self, args):
        if args.get("n") not in (None, ""):
            try:
                n = int(args["n"])
            except (TypeError, ValueError):
                return None, self._blocked("stale")
            ref = self.refs.get(n)
            return (ref, None) if ref else (None, self._blocked("stale"))
        if args.get("name") in (None, ""):
            return None, self._blocked("stale")
        hwnd = args.get("window") if args.get("window") not in (None, "") else self.last_see
        if hwnd is None:
            return None, self._blocked("stale")
        hwnd, err = self._resolve_hwnd(hwnd)
        if err:
            return None, err
        want = str(args["name"])
        hits = [r for r in self.refs.values() if int(r["hwnd"]) == int(hwnd) and (r["el"].get("name") or "") == want]
        if not hits:
            # That name is not in the list seen (e.g. truncated by --max). Not an old number, so not stale.
            return None, self._blocked("not_found")
        if len(hits) > 1:
            body = "\n".join(self._fmt_el(r["el"]["n"], r["el"]) for r in hits[:6])
            return None, self._result("AMBIGUOUS", "name", "AMBIGUOUS\n" + body)
        return hits[0], None

    def _reinterpret(self, ref):
        el0 = ref["el"]
        self._restore(int(ref["hwnd"]))  # restore a minimized window, then search again (otherwise stale)
        sn = M("snapshot")
        try:
            got = sn.reresolve(el0, int(ref["hwnd"]))
        except Exception as e:
            if type(e).__name__ in ("NotFound", "Ambiguous"):
                return None
            raise
        if not got:
            return None
        got = dict(got)
        got["n"] = el0.get("n")
        if got.get("password"):
            got["value"] = ""
        return got

    def _need(self, el):
        return self._result("NEED_CONFIRM", "danger", "NEED_CONFIRM\n" + self._fmt_el(el.get("n") or 0, el))

    def _ocr(self):
        if self._ocr_inst is None:
            self._ocr_inst = M("ocr").Ocr()
        return self._ocr_inst

    def _ocr_elems(self, img, shot):
        ocr = self._ocr()
        lines = ocr.recognize(img) or []
        # to_elements(lines, shot). If not self, go through the class once more.
        try:
            got = ocr.to_elements(lines, shot)
        except TypeError as e:
            if "argument" not in str(e):
                raise
            got = type(ocr).to_elements(lines, shot)
        return list(got or [])

    def _shot_image(self, grab):
        if not isinstance(grab, dict):
            return grab
        for k in ("image", "img", "pil", "im"):
            if grab.get(k) is not None:
                return grab[k]
        return None

    def _grab(self, hwnd, region):
        # A minimized window is blocked, not an error (cannot capture = safe stop).
        self._restore(hwnd)
        try:
            return M("capture").grab(int(hwnd), region), None
        except Exception as e:
            if type(e).__name__ == "CaptureError" and str(e) == "minimized":
                return None, self._blocked("minimized")
            raise

    def _with_ocr(self, snap, region, force):
        uia = [e for e in (snap.get("elements") or []) if e.get("src") != "ocr"]
        if len(uia) >= int(self.ocr_min) and not force:
            return snap, "", None
        grab, err = self._grab(snap["hwnd"], region)
        if err:
            return None, "", err
        if not isinstance(grab, dict):
            grab = {"image": grab}
        if grab.get("covered"):
            return None, "", self._blocked("covered")
        note = ""
        img = self._shot_image(grab)
        if "partial_black" in grab:
            note = "partial_black" if grab.get("partial_black") else ""
        elif img is not None and M("capture").is_partial_black(img):
            note = "partial_black"
        oels = self._ocr_elems(img, grab) if img is not None else []
        if not oels and len(uia) < int(self.ocr_min):
            return None, "", self._blocked("need_look")  # if UIA is sufficient and only OCR is empty, keep UIA
        snap = dict(snap)
        snap["elements"] = list(uia) + list(oels)
        return snap, note, None

    def _spawn(self):
        self._gen += 1
        self._q = queue.Queue()
        gen, q = self._gen, self._q
        t = threading.Thread(target=self._worker_main, args=(gen, q), name=f"hands-uia-{gen}", daemon=True)
        self._worker = t
        t.start()

    def _start_worker(self):
        with self._lk:
            if self._worker is not None and self._worker.is_alive():
                return
            self._spawn()

    def _replace_worker(self):
        with self._lk:
            self._spawn()  # drop the stuck old thread and replace it with a new UIA thread

    def _worker_main(self, gen, q):
        ctx = None
        try:
            ctx = importlib.import_module("uiautomation").UIAutomationInitializerInThread()
            ctx.__enter__()
        except Exception:
            ctx = None
        try:
            while gen == self._gen:
                try:
                    item = q.get(timeout=0.2)
                except queue.Empty:
                    if self._shut:
                        return
                    continue
                if item is None or gen != self._gen:
                    if item not in (None,) and len(item) == 3:
                        item[1]["res"] = self._result("ERROR", "dropped", "")
                        item[2].set()
                    return
                fn, box, ev = item
                try:
                    box["res"] = fn()
                except Exception as e:
                    self._log_exc(e)
                    box["res"] = self._result("ERROR", "exception", "ERROR " + (str(e).splitlines() or ["error"])[0][:160])
                finally:
                    ev.set()
        finally:
            if ctx is not None:
                try:
                    ctx.__exit__(None, None, None)
                except Exception:
                    pass

    def _submit(self, fn, timeout):
        self._start_worker()
        ev, box = threading.Event(), {}
        with self._lk:
            q = self._q
        q.put((fn, box, ev))
        if ev.wait(timeout):
            return box.get("res")
        self._replace_worker()
        return None

    def _clamp(self, args):
        out = {}
        if not isinstance(args, dict):
            return out
        for i, (k, v) in enumerate(args.items()):
            if i >= 40:
                break
            ks = str(k)[:40]
            if isinstance(v, str):
                out[ks] = v[:8000]
            elif isinstance(v, (bool, int, float)) or v is None:
                out[ks] = v
            elif isinstance(v, list):
                out[ks] = [x[:2000] if isinstance(x, str) else x for x in v[:40]]
            elif isinstance(v, dict):
                out[ks] = v
            else:
                out[ks] = str(v)[:500]
        return out

    def dispatch(self, req):
        self.last_activity = time.time()
        res = self._dispatch(req)
        try:
            cmd = req.get("cmd") if isinstance(req, dict) else "?"
            self._jsonl_add(self._p("audit.jsonl"), {"ts": time.time(), "cmd": str(cmd)[:64], "status": str(res.get("status"))[:32]})
        except Exception:
            pass
        return res

    def _dispatch(self, req):
        if not isinstance(req, dict):
            self._cur_cmd = ""
            return self._result("ERROR", "bad_request", "")
        try:
            proto = int(req.get("proto") or 0)
        except (TypeError, ValueError):
            proto = 0
        if proto != PROTO:
            self._shut = True
            self._cur_cmd = ""
            return self._result("ERROR", "proto", "")
        cmd = str(req.get("cmd") or "")[:64]
        self._cur_cmd = cmd
        args = self._clamp(req.get("args") if isinstance(req.get("args"), dict) else {})
        if cmd == "stop":
            return self._cmd_stop(args)  # does not go through the queue. Release only by hotkey or deleting the STOP file.
        if cmd not in self._handlers:
            return self._result("ERROR", "unknown", "")
        if self._stopped() and cmd not in READS:
            return self._result("STOPPED", "stop", "")
        got = self._submit(lambda: self._exec(cmd, args), self.req_timeout)
        return got if got is not None else self._result("ERROR", "timeout", "")

    def _exec(self, cmd, args):
        self._cur_cmd = cmd
        try:
            return self._handlers[cmd](args)
        except Exception as e:
            self._log_exc(e)
            line = (str(e).splitlines() or [type(e).__name__])[0]
            return self._result("ERROR", "exception", "ERROR " + self._clean(line, 160))

    def _stop_path(self):
        # Stop marker = %TEMP%\hands\STOP (Windows temp disk). It may disappear on reboot.
        # A daemon given a test state_dir (selftest) uses that folder, so the real stop marker is not touched.
        d = os.path.join(tempfile.gettempdir(), "hands") if self.state_dir == _dir() else self.state_dir
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, "STOP")

    def _stopped(self):
        return os.path.exists(self._stop_path())

    def _cmd_stop(self, args=None):
        self._takeover_off()
        if not self._stopped():
            self._atomic_write(self._stop_path(), b"stop\n")
        return self._result("STOPPED", "stop", "")

    def _takeover_path(self):
        return self._p("TAKEOVER")

    def _takeover_on(self):
        until = getattr(self, "_takeover_until", 0)
        if until and time.time() > until:
            self._takeover_off()
            return False
        return bool(until) and not self._stopped()

    def _takeover_off(self):
        self._takeover_until = 0
        try:
            os.remove(self._takeover_path())  # the notice window closes itself when this file disappears
        except OSError:
            pass

    def _cmd_takeover(self, args):
        op = str(args.get("op") or "")
        if op == "off":
            self._takeover_off()
            return self._result("OK", "", "OK\nmode=basic")
        if op != "on":
            return self._result("ERROR", "bad_request", "")
        if self._stopped():
            return self._result("STOPPED", "stop", "")
        self._takeover_until = float("inf")  # no time limit. Ways to end it: takeover off, emergency-stop key, daemon exit
        self._atomic_write(self._takeover_path(), b"on\n")
        try:
            import subprocess
            subprocess.Popen([_pythonw(), os.path.join(os.path.dirname(os.path.abspath(__file__)), "overlay.py"),
                              str(os.getpid()), self._takeover_path()], creationflags=0x08000000)
        except Exception as e:
            self._log_exc(e)
            self._takeover_off()
            return self._result("ERROR", "overlay", "ERROR overlay")  # never take over without the notice window
        return self._result("OK", "", "OK\nmode=takeover")

    def _toggle_stop(self):
        if getattr(self, "_takeover_until", 0):
            # Emergency-stop key during takeover mode = end takeover + stop (press again to release the stop)
            self._takeover_off()
            self._atomic_write(self._stop_path(), b"stop\n")
            return
        if self._stopped():
            try:
                os.remove(self._stop_path())
            except OSError:
                pass
        else:
            self._atomic_write(self._stop_path(), b"stop\n")

    def _cmd_see(self, args):
        window = args.get("window") if args.get("window") not in (None, "") else self.last_see
        hwnd, err = self._resolve_hwnd(window)
        if err:
            return err
        try:
            mx = int(args.get("max") or self.max_elements)
        except (TypeError, ValueError):
            mx = self.max_elements
        force = bool(args.get("ocr"))
        region = args.get("region")
        root, skel = args.get("root"), bool(args.get("skeleton"))
        # Chunked reading: scan broadly, then only shrink the output (output decides the tokens).
        take_mx = max(mx, 500) if (root not in (None, "") or skel) else mx
        snap = self._take(hwnd, max_elements=take_mx, region=region)
        snap, note, err = self._with_ocr(snap, region, force)
        if err:
            return err
        snap = self._absorb(snap)
        els = snap["elements"]
        extra = {}
        if root not in (None, ""):
            idx = next((i for i, e in enumerate(els) if e["n"] == int(root)), None)
            if idx is None:
                return self._blocked("not_found")
            d0 = int(els[idx].get("depth") or 0)
            sub = [els[idx]]
            for e in els[idx + 1:]:
                if int(e.get("depth") or 0) <= d0 or e.get("src") == "ocr":
                    break
                sub.append(e)
            els = sub
        if skel and els:
            # Only the top two layers, with the hidden child count (+k) at line end. Below that: see --root <n>.
            base = min(int(e.get("depth") or 0) for e in els if e.get("src") != "ocr") if any(
                e.get("src") != "ocr" for e in els) else 0
            keep, last = [], None
            for e in els:
                dep = int(e.get("depth") or 0)
                if e.get("src") == "ocr" or dep <= base + 1:
                    keep.append(e)
                    last = e["n"] if e.get("src") != "ocr" else None
                elif last is not None:
                    extra[last] = extra.get(last, 0) + 1
            els = keep
        truncated = snap.get("truncated") or len(els) > mx
        els = els[:mx]
        body = "\n".join(self._fmt_el(e["n"], e) + (f" +{extra[e['n']]}" if extra.get(e["n"]) else "") for e in els)
        snap = dict(snap, truncated=truncated)
        if note:
            body = (body + "\n" + note).strip()
        if snap.get("truncated"):
            body += "\ntruncated"
        return self._result("OK", "", "OK\n" + body if body else "OK")

    def _sig(self, hwnd):
        snap = self._take(hwnd, max_elements=40, time_budget=0.35, node_budget=400, max_depth=8)
        els = snap.get("elements") or []
        return tuple(
            (e.get("type"), str(e.get("aid") or ""), e.get("name"), "" if e.get("password") else e.get("value"))
            for e in els[:40]
        )

    def _settle(self, hwnd, t0):
        # Stable when the element signature stays the same for settle_stable. Upper bound is settle_max.
        last = stable = None
        while time.monotonic() - t0 < self.settle_max:
            if time.monotonic() - t0 > self.snap_budget:
                return
            fp = self._sig(hwnd)
            now = time.monotonic()
            if fp == last:
                stable = now if stable is None else stable
                if now - stable >= self.settle_stable:
                    return
            else:
                last, stable = fp, None
            time.sleep(0.05)

    def _hung(self, hwnd):
        # A hung window is detected by win32gui.IsHungAppWindow. If unavailable, the same user32 API.
        h = int(hwnd)
        try:
            import win32gui
            return bool(win32gui.IsHungAppWindow(h))
        except Exception:
            try:
                u = ctypes.WinDLL("user32", use_last_error=True)
                u.IsHungAppWindow.argtypes = (wintypes.HWND,)
                u.IsHungAppWindow.restype = wintypes.BOOL
                return bool(u.IsHungAppWindow(h))
            except Exception:
                return False

    def _invoke(self, kind, saved, hwnd, args, saved_b):
        act = M("actions")
        hwnd = int(hwnd)
        confirm = bool(args.get("confirm"))
        real = self._takeover_on()
        if kind in ("click", "hover"):
            return act.click(saved, hwnd, confirm=confirm, real=real,
                             button=str(args.get("button") or "left"), double=bool(args.get("double")),
                             hover=kind == "hover", post=bool(args.get("post")))
        if kind == "gesture":
            return act.gesture(hwnd, args["g"], real=real)
        if kind == "type":
            text = "" if args.get("text") is None else str(args.get("text"))
            return act.set_text(saved, hwnd, text, confirm=confirm, secret=bool(args.get("secret")))
        if kind == "key":
            return act.key(str(args.get("spec") or "")[:200], hwnd, confirm=confirm)
        if kind == "scroll":
            raw = args.get("lines") if args.get("lines") not in (None, "") else args.get("delta")
            return act.scroll_at(saved, hwnd, int(raw))
        if kind == "drag":
            return act.drag_to(saved, saved_b, hwnd, confirm=confirm)
        raise RuntimeError("kind")

    def _pixels(self, hwnd):
        # Window pixel image (for local comparison, never leaves the machine). None if it cannot be captured.
        try:
            g, err = self._grab(hwnd, None)
            if err or not isinstance(g, dict):
                return None
            img = self._shot_image(g)
            return img.convert("RGB") if img is not None else None
        except Exception:
            return None

    def _same_pixels(self, a, b):
        if a is None or b is None:
            return False
        try:
            from PIL import ImageChops
            return a.size == b.size and ImageChops.difference(a, b).getbbox() is None
        except Exception:
            return False

    def _mouse_kind(self, kind, args):
        # Mouse actions without element patterns. If the window message has no effect (screen unchanged), fall back to real input.
        return kind == "gesture" and (args.get("g") or {}).get("op") != "hover"

    def _act(self, kind, saved, hwnd, args, saved_b=None):
        t0 = time.monotonic()
        before = self._take(hwnd)
        bw = M("snapshot").list_windows() or []
        px0 = self._pixels(hwnd) if kind == "gesture" else None  # for detecting changes (selection, drawing) not in the element list
        out = self._invoke(kind, saved, hwnd, args, saved_b)
        if out is None:
            out = {}
        if not isinstance(out, dict):
            return self._result("ERROR", "action", "")
        st = str(out.get("status") or "")
        if st == "BUSY" or out.get("hung") or out.get("reason") in ("hung", "busy"):
            self.busy_until[int(hwnd)] = time.time() + 30
            if st == "BUSY":
                return self._coerce(out)
            return self._result("BUSY", "hung", "")  # BUSY is a separate status outside the Result enum
        if st in _FAIL:
            return self._coerce(out)
        self._settle(hwnd, t0)
        if time.monotonic() - t0 > self.snap_budget:
            return self._result("BUSY", "budget", "")
        after = self._take(hwnd)
        aw = M("snapshot").list_windows() or []
        before = self._absorb(before)  # number both sides first so the diff gets real numbers
        after = self._absorb(after)
        d = M("diffing").diff(before, after, self.diff_max) or {}
        if not isinstance(d, dict):
            d = {"changed": True, "text": str(d)}
        nw = M("diffing").new_windows(bw, aw) or []
        extra = str(d.get("text") or "")[:500] if d.get("changed") else ""
        if extra.startswith("CHANGED"):
            extra = extra[len("CHANGED"):].lstrip("\n")
        if nw:
            extra = (extra + f"\nnew_windows={len(nw)}").strip()
        if d.get("changed") or nw:
            return self._result("CHANGED", "", ("CHANGED\n" + extra).strip())
        if px0 is not None and not self._same_pixels(px0, self._pixels(hwnd)):
            # Even if the element list shows nothing (selection area, drawing), the screen image changed.
            return self._result("CHANGED", "screen", "CHANGED screen")
        return self._result("NOCHANGE", "unknown", "")

    def _drag_target(self, to, hwnd):
        if isinstance(to, dict):
            return to, None
        if to in (None, ""):
            return None, self._blocked("stale")
        if isinstance(to, int) or (isinstance(to, str) and str(to).strip().lstrip("-").isdigit()):
            ref = self.refs.get(int(to))
            return (ref["el"], None) if ref else (None, self._blocked("stale"))
        ref, err = self._resolve({"name": str(to), "window": hwnd})
        if err:
            return None, err
        return ref["el"], None

    def _mutate(self, kind, args, dry=False):
        if self._is_gesture(kind, args):
            return self._gesture(kind, args, dry)
        saved_b = None
        bare_key = kind == "key" and args.get("n") in (None, "") and not args.get("name")
        if bare_key:
            hwnd = args.get("window") if args.get("window") not in (None, "") else self.last_see
            if hwnd in (None, ""):
                return self._blocked("stale")
            hwnd, err = self._resolve_hwnd(hwnd)
            if err:
                return err
            saved = {"n": 0, "type": "W", "name": "", "value": "", "aid": "", "password": False}
            el = None
        else:
            ref, err = self._resolve(args)
            if err:
                return err
            hwnd = int(ref["hwnd"])
            if self._busy(hwnd):
                return self._blocked("busy")
            if ref["el"].get("src") == "ocr" and kind == "click":
                return self._gesture(kind, args, dry)  # an element known only by text position is clicked at that spot
            el = self._reinterpret(ref)
            if el is None:
                return self._blocked("stale")
            saved = ref["el"]  # pass the saved copy kept in refs to the operation
        if self._busy(hwnd):
            return self._blocked("busy")
        if kind == "drag":
            saved_b, err = self._drag_target(args.get("to"), hwnd)
            if err:
                return err
            nb = saved_b.get("n") if isinstance(saved_b, dict) else None
            refb = self.refs.get(nb) if nb not in (None, "") else None
            if refb is not None and self._reinterpret(refb) is None:
                return self._blocked("stale")
        got, raw, win = self._keys_win(hwnd)
        ck = None
        focus_el = el
        if kind in ("type", "key"):
            sample = args.get("spec") if kind == "key" else (args.get("text") or "")
            if sample is None:
                sample = ""
            if bare_key:
                focus_el = self._focus_in(win, raw)
            else:
                focus_el = self._el_in(win, el)
            ck = self._rejudge(sample, focus_el, win)
            if ck.get("terminal") or ck.get("blocked"):
                return self._blocked("terminal")
            danger = bool(ck.get("danger"))
        elif kind == "hover":
            danger = False  # hovering presses nothing
        else:
            danger = bool(M("policy").classify_target(el, got).get("danger"))
        human = bool(args.get("confirm")) and args.get("n") not in (None, "")
        if danger and not human:
            if kind in ("type", "key") and focus_el is None:
                return self._result("NEED_CONFIRM", "", (ck or {}).get("body") or "")
            return self._need(focus_el if kind in ("type", "key") and focus_el is not None else el)
        if dry:
            return None
        if args.get("real") and self._hung(hwnd):
            return self._blocked("not_responding")
        res = self._act(kind, saved, hwnd, args, saved_b)
        if self.recording is not None and res.get("status") in ("OK", "CHANGED", "NOCHANGE"):
            self.recording["steps"].append(self._recall(kind, args))
        return res

    def _el_at(self, sx, sy):
        # UIA element under the coordinates (for danger judgment). None if unavailable.
        try:
            import uiautomation as auto
            with auto.UIAutomationInitializerInThread():
                c = auto.ControlFromPoint(int(sx), int(sy))
                if c is None:
                    return None
                return {"n": 0, "type": "B", "name": str(c.Name or "")[:200], "value": "",
                        "aid": str(c.AutomationId or ""), "password": False, "rect": None}
        except Exception:
            return None

    def _is_gesture(self, kind, args):
        # What element patterns (press, set value) cannot do = done with mouse actions.
        if kind in ("hover", "drag", "scroll"):
            return True
        if kind != "click":
            return False
        return (args.get("at") not in (None, "") or (args.get("button") or "left") != "left"
                or int(args.get("count") or 1) > 1 or bool(args.get("mods")))

    def _spec(self, v, hwnd=None):
        # drag target "to" etc.: dict / [x,y] / "@x,y" / number / name -> target dict
        if isinstance(v, dict):
            return dict(v)
        if isinstance(v, (list, tuple)) and len(v) == 2:
            return {"at": [int(v[0]), int(v[1])]}
        if isinstance(v, int) and not isinstance(v, bool):
            return {"n": v}
        v = str(v or "").strip()
        if v.startswith("@") and "," in v:
            x, y = v[1:].split(",", 1)
            return {"at": [int(x), int(y)]}
        if v.isdigit():
            return {"n": int(v)}
        return {"name": v, "window": hwnd} if v else {}

    def _point_of(self, spec):
        """Target -> (hwnd, (sx,sy) physical screen point, element|None, err). @x,y is a pixel of the last look image."""
        if spec.get("at") not in (None, ""):
            lk = getattr(self, "last_look", None)
            if not lk:
                return None, None, None, self._blocked("no_look")
            try:
                px, py = int(spec["at"][0]), int(spec["at"][1])
            except (TypeError, ValueError, IndexError):
                return None, None, None, self._result("ERROR", "bad_request", "")
            if not (0 <= px < int(lk["w"]) and 0 <= py < int(lk["h"])):
                return None, None, None, self._blocked("outside_look")
            sx = int(round(lk["origin"][0] + px / lk["scale"]))
            sy = int(round(lk["origin"][1] + py / lk["scale"]))
            return int(lk["hwnd"]), (sx, sy), None, None
        ref, err = self._resolve(spec)
        if err:
            return None, None, None, err
        el = ref["el"]
        if el.get("src") != "ocr":
            el = self._reinterpret(ref)  # find it again at its current position
            if el is None:
                return None, None, None, self._blocked("stale")
        r = el.get("rect") or []
        if len(r) < 4:
            return None, None, None, self._blocked("no_point")
        c = M("geometry").rect_center(r)
        return int(ref["hwnd"]), (int(c[0]), int(c[1])), el, None

    def _gesture(self, kind, args, dry=False):
        # click (coordinates, right-click, multiple, modifiers) / hover / drag / scroll as one mouse action.
        src = {k: args[k] for k in ("at", "n", "name", "window") if args.get(k) not in (None, "")}
        hwnd, p0, el0, err = self._point_of(src)
        if err:
            return err
        pts, els = [p0], [el0]
        if kind == "drag":
            to = self._spec(args.get("to"), hwnd)
            if not to:
                return self._blocked("stale")
            h2, p1, el1, err = self._point_of(to)
            if err:
                return err
            if int(h2) != int(hwnd):
                return self._blocked("cross_window")
            pts.append(p1)
            els.append(el1)
        if self._busy(hwnd):
            return self._blocked("busy")
        if kind in ("click", "drag"):
            got, _raw, _win = self._keys_win(hwnd)
            for i, e in enumerate(els):
                e = e if e is not None else self._el_at(*pts[i])
                if e and M("policy").classify_target(e, got).get("danger") and not args.get("confirm"):
                    return self._need(e)
        lines = 0
        if kind == "scroll":
            raw = args.get("lines") if args.get("lines") not in (None, "") else args.get("delta")
            try:
                lines = int(raw)
            except (TypeError, ValueError):
                return self._result("ERROR", "bad_request", "")
        g = {"op": {"scroll": "wheel"}.get(kind, kind), "pts": pts, "button": args.get("button") or "left",
             "count": int(args.get("count") or (2 if args.get("double") else 1)),
             "mods": list(args.get("mods") or []), "lines": lines}
        if not self._takeover_on() and not args.get("post"):
            return self._blocked("needs_takeover")  # mouse actions steal focus
        if dry:
            return None
        if self._takeover_on() and self._hung(hwnd):
            return self._blocked("not_responding")
        a = dict(args)
        a["g"] = g
        res = self._act("gesture", None, hwnd, a)
        if self.recording is not None and res.get("status") in ("OK", "CHANGED", "NOCHANGE"):
            self.recording["steps"].append(self._recall(kind, args))
        return res

    def _recall(self, kind, args):
        if kind == "type":
            return f"type {args.get('n')} {'•••' if args.get('secret') else str(args.get('text') or '')[:80]}"
        if kind == "key":
            return f"key {args.get('spec')}"
        def tgt(d):
            d = self._spec(d)
            if d.get("at") not in (None, ""):
                return "@%d,%d" % (int(d["at"][0]), int(d["at"][1]))
            return str(d.get("n") if d.get("n") not in (None, "") else d.get("name"))
        ex = ""
        if args.get("button") not in (None, "", "left"):
            ex += " --" + str(args["button"])
        if int(args.get("count") or 1) > 1:
            ex += " --count %d" % int(args["count"])
        if args.get("mods"):
            ex += " --mod " + ",".join(args["mods"])
        src = {k: args[k] for k in ("at", "n", "name") if args.get(k) not in (None, "")}
        if kind in ("click", "hover"):
            return kind + " " + tgt(src) + ex
        if kind == "scroll":
            return f"scroll {tgt(src)} {args.get('delta') if args.get('delta') not in (None, '') else args.get('lines')}" + ex
        return f"drag {tgt(src)} {tgt(args.get('to'))}" + ex

    def _parse_step(self, s):
        parts = s.strip().split(" ")
        if not parts or parts[0] not in self._handlers:
            return None
        cmd = parts[0]
        if cmd in ("click", "hover", "drag", "scroll"):
            try:
                req = M("hands").build_request(parts)
                return req["cmd"], req["args"]
            except Exception:
                return None
        if cmd in ("click", "hover") and len(parts) >= 2:
            ex = {}
            if "--right" in parts:
                ex["button"] = "right"
            if "--double" in parts:
                ex["double"] = True
            t = " ".join(p for p in parts[1:] if p not in ("--right", "--double"))
            if t.startswith("@") and t[1:].replace(",", "", 1).isdigit():
                x, y = t[1:].split(",")
                return cmd, dict(ex, at=[int(x), int(y)])
            return cmd, (dict(ex, n=int(t)) if t.isdigit() else dict(ex, name=t))
        if cmd == "type" and len(parts) >= 3 and parts[1].isdigit():
            return cmd, {"n": int(parts[1]), "text": " ".join(parts[2:])}
        if cmd == "key":
            return cmd, {"spec": " ".join(parts[1:])}
        if cmd == "scroll":
            a = {}
            if len(parts) == 2:
                a["delta"] = parts[1]
            elif len(parts) >= 3 and parts[1].isdigit():
                a = {"n": int(parts[1]), "delta": parts[2]}
            return cmd, a
        if cmd == "drag" and len(parts) >= 2:
            a = {"to": " ".join(parts[2:])} if len(parts) >= 3 else {}
            a.update({"n": int(parts[1])} if parts[1].isdigit() else {"name": parts[1]})
            return cmd, a
        return cmd, {}

    def _cmd_do(self, args):
        steps = args.get("steps")
        if isinstance(steps, str):  # form like "click 3; type 4 abc"
            steps = [s.strip() for s in steps.split(";") if s.strip()]
        if not isinstance(steps, list) or not steps:
            return self._result("ERROR", "steps", "")
        last = None
        for raw in steps[:30]:
            parsed = self._parse_step(str(raw)[:2000])
            if not parsed:
                return self._result("ERROR", "step", "")
            cmd, a = parsed
            if cmd in MUTATE:
                pre = self._mutate(cmd, a, dry=True)
                if pre is not None:
                    return pre  # a dangerous step is not executed; stop just before it
                last = self._mutate(cmd, a, dry=False)
            else:
                last = self._handlers[cmd](a)
            if last["status"] not in ("OK", "CHANGED", "NOCHANGE"):
                return last
        return last

    def _as_n(self, ans, els):
        if isinstance(ans, bool) or ans is None:
            return None
        if isinstance(ans, int):
            return ans
        if isinstance(ans, str) and ans.strip().lstrip("-").isdigit():
            return int(ans.strip())
        if isinstance(ans, dict):
            if ans.get("n") not in (None, ""):
                try:
                    return int(ans["n"])
                except (TypeError, ValueError):
                    return None
            for e in els:
                if not isinstance(e, dict):
                    continue
                same = e is ans or (
                    ans.get("aid") not in (None, "")
                    and e.get("aid") == ans.get("aid")
                    and e.get("type") == ans.get("type")
                    and e.get("name") == ans.get("name")
                )
                if same and e.get("n") not in (None, ""):
                    try:
                        return int(e["n"])
                    except (TypeError, ValueError):
                        return None
        return None

    def _cmd_ask(self, args):
        window = args.get("window") if args.get("window") not in (None, "") else self.last_see
        if window in (None, ""):
            return self._blocked("need_look")
        hwnd, err = self._resolve_hwnd(window)
        if err:
            return err
        snap = self.snaps.get(int(hwnd))
        if not snap:
            return self._blocked("need_look")
        els = list(snap.get("elements") or [])  # judge.pick narrows to 6 candidates
        ans = M("judge").pick(self._clean(args.get("goal") or "", 200), self._win(hwnd), els) or {}
        if isinstance(ans, dict) and isinstance(ans.get("el"), dict):
            ans = dict(ans["el"], status=ans.get("status"), decision_id=ans.get("decision_id"))  # judge puts the element inside el
        if isinstance(ans, dict) and ans.get("status") in _FAIL and ans.get("n") in (None, "") and ans.get("text"):
            return self._coerce(ans)
        n = self._as_n(ans, els)
        if n is None:
            return self._result("AMBIGUOUS", "ask", "")
        ref = self.refs.get(n)
        if not ref:
            return self._blocked("stale")
        cur = self._reinterpret(ref)
        if cur is None:
            return self._blocked("stale")
        if M("policy").classify_target(cur, self._win(hwnd)).get("danger"):
            return self._need(cur)  # confirm is not applied to a dangerous element chosen by the model
        return self._act("click", ref["el"], int(hwnd), {"confirm": False, "real": False})

    def _cmd_wait(self, args):
        window = args.get("window") if args.get("window") not in (None, "") else self.last_see
        hwnd, err = self._resolve_hwnd(window)
        if err:
            return err
        raw_to = args.get("timeout")
        if raw_to in (None, ""):
            timeout = 5.0
        else:
            try:
                timeout = min(float(raw_to), 120.0)
            except (TypeError, ValueError):
                timeout = 5.0
        until, gone = args.get("until"), args.get("gone")
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            snap = self._take(hwnd)
            if until:
                hit = self._wait_match(snap, until)
                if hit is not None:
                    self._absorb(snap)
                    return self._result("OK", "", self._wait_element_line(hit))
            if gone and self._wait_match(snap, gone) is None:
                self._absorb(snap)
                return self._result("OK", "", f"gone {gone}")
            if time.monotonic() >= deadline:
                return self._blocked("timeout")
            time.sleep(0.1)

    def _cmd_read(self, args):
        window = args.get("window") if args.get("window") not in (None, "") else self.last_see
        hwnd, err = self._resolve_hwnd(window)
        if err:
            return err
        try:
            mc = max(1, min(int(args.get("max_chars") or 4000), 20000))
        except (TypeError, ValueError):
            mc = 4000
        self._restore(hwnd)
        tail, pat = args.get("tail"), args.get("grep")
        if tail in (None, "") and not pat:
            raw = str(M("snapshot").body_text(int(hwnd), mc)).replace("\x00", "")[:mc]  # read body keeps line breaks
            return self._result("OK", "", "OK\n" + raw)
        # Port of the old screen.py term --tail/--grep. Take plenty of body and filter per line.
        import re
        try:
            rx = re.compile(str(pat), re.I) if pat else None
        except re.error:
            return self._result("ERROR", "bad_request", "ERROR\ngrep regex error")
        body = str(M("snapshot").body_text(int(hwnd), 100000)).replace("\x00", "")
        lines = [ln.rstrip() for ln in body.splitlines()]
        if rx:
            lines = [ln for ln in lines if rx.search(ln)]
        else:
            sq = []
            for ln in lines:  # terminals have runs of blank lines. Collapse them.
                if ln or (sq and sq[-1]):
                    sq.append(ln)
            lines = sq
        try:
            n = int(tail) if tail not in (None, "") else 0
        except (TypeError, ValueError):
            n = 0
        picked = lines[-n:] if n > 0 else lines
        out = "\n".join(picked)
        if len(out) > mc:
            out = out[-mc:]
        return self._result("OK", "", "OK\n" + out)

    def _crop_text(self, saved):
        if isinstance(saved, str):
            return saved
        if isinstance(saved, dict):
            for k in ("text", "path", "file", "png"):
                if saved.get(k):
                    return str(saved[k])
            return "look"
        return str(saved) if saved is not None else "look"

    def _cmd_look(self, args):
        if args.get("n") not in (None, ""):
            ref, err = self._resolve({"n": args["n"]})
            if err:
                return err
            hwnd, region = ref["hwnd"], args.get("region") or ref["el"].get("rect")
        else:
            window = args.get("window") if args.get("window") not in (None, "") else self.last_see
            hwnd, err = self._resolve_hwnd(window)
            if err:
                return err
            region = args.get("region")
        try:
            width = int(args.get("width") or 0) or 800
        except (TypeError, ValueError):
            width = 800
        shot, err = self._grab(hwnd, region)
        if err:
            return err
        if not isinstance(shot, dict):
            shot = {"image": shot}
        saved = M("capture").save_crop(shot, region, width)
        size = ""
        if isinstance(saved, dict) and saved.get("origin") and saved.get("scale"):
            self.last_look = {"hwnd": int(hwnd), "origin": list(saved["origin"]), "scale": float(saved["scale"]),
                              "w": int(saved.get("w") or 0), "h": int(saved.get("h") or 0)}
            size = f" {self.last_look['w']}x{self.last_look['h']}"  # click @x,y uses this image's pixels
        return self._result("OK", "", "OK\n" + self._clean(self._crop_text(saved), 400) + size)

    def _cmd_ls(self, args):
        lines = [f"{w.get('hwnd')} {self._clean(w.get('title') or '', 60)}" for w in (M("snapshot").list_windows() or [])[:60]]
        return self._result("OK", "", "OK\n" + "\n".join(lines) if lines else "OK")

    def _cmd_monitors(self, args):
        lines = [f"{i} {self._clean(str(m), 120)}" for i, m in enumerate(M("geometry").monitors() or [], 1)]
        return self._result("OK", "", "OK\n" + "\n".join(lines) if lines else "OK")

    def _cmd_stats(self, args):
        try:
            days = int(args.get("days") or 7)
        except (TypeError, ValueError):
            days = 7
        try:
            t = M("logs").stats(days)
        except Exception as e:
            self._log_exc(e)
            t = "calls=0"
        if not isinstance(t, str):
            try:
                t = json.dumps(t, ensure_ascii=False, default=str)
            except Exception:
                t = str(t)
        return self._result("OK", "", "OK\n" + str(t)[:800])

    def _cmd_status(self, args):
        body = f"proto={PROTO} next={self.next_n} reserved={self.reserved} refs={len(self.refs)} stopped={int(self._stopped())} hotkey={int(bool(getattr(self, "hotkey_ok", False)))} mode={'takeover' if self._takeover_on() else 'basic'}"
        return self._result("OK", "", "OK\n" + body)

    def _cmd_recipes(self, args):
        lines = [f"{self._clean(k, 40)} {len(v)}" for k, v in self.recipes.items()]
        return self._result("OK", "", "OK\n" + "\n".join(lines) if lines else "OK")

    def _cmd_rec_start(self, args):
        rec = self._recorder()
        app = self._clean(str(args.get("app") or ""), 80)
        name = self._clean(str(args.get("name") or "default"), 40)
        rec.start(app, name)
        self._rec_on = True
        return self._result("OK", "", "OK")

    def _cmd_rec_stop(self, args):
        rec = getattr(self, "recorder", None)
        if rec is None or not getattr(self, "_rec_on", False):
            return self._result("NOCHANGE", "none", "")
        path = rec.stop()
        self._rec_on = False
        return self._result("OK", "" if path is None else str(path), "OK")

    def _cmd_run(self, args):
        import recipes
        app = self._clean(str(args.get("app") or ""), 80)
        name = self._clean(str(args.get("name") or ""), 40)
        if not name:
            return self._blocked("no_recipe")
        window_spec = args.get("window")
        confirm = self._as_bool(args.get("confirm"))
        resume = self._as_bool(args.get("resume"))
        ops = {
            "find_window": self._op_find_window,
            "take": self._op_take,
            "click": self._op_click,
            "set_text": self._op_set_text,
            "key": self._op_key,
            "wait": self._op_wait,
        }
        judge = getattr(self, "judge", None)
        if judge is None:
            judge = getattr(self, "_judge", None)
        out = recipes.Runner(ops, judge).run(app, name, window_spec, confirm, resume)
        if isinstance(out, dict) and "status" in out:
            return out
        return self._result("OK", "" if out is None else str(out), "OK")

    def _clean_tmp(self):
        p = self._p("tmp")
        if not os.path.isdir(p):
            return
        for nm in os.listdir(p):
            fp = os.path.join(p, nm)
            try:
                if os.path.isfile(fp):
                    os.remove(fp)
            except OSError:
                pass

    def _authkey(self):
        path = self._p("daemon.json")
        obj = self._read_json(path, {})
        addr = rf"\\.\pipe\hands_{_user()}{_tag()}"
        try:
            b = bytes.fromhex(str((obj or {}).get("authkey") or ""))
            if len(b) != 32:
                b = os.urandom(32)
        except Exception:
            b = os.urandom(32)
        # hands.py reads address from this file. Always written, even if the key is unchanged.
        self._atomic_json(path, {"authkey": b.hex(), "proto": PROTO, "address": addr})
        return b

    def _acquire_mutex(self):
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
        k.CreateMutexW.restype = ctypes.c_void_p
        k.CloseHandle.argtypes = (ctypes.c_void_p,)
        h = k.CreateMutexW(None, 0, "Local\\hands_daemon" + _tag())
        err = ctypes.get_last_error()
        if not h:
            raise OSError("CreateMutexW failed")
        if err == 183:
            k.CloseHandle(h)
            raise RuntimeError("daemon already running")
        self._mutex = h

    def _hotkey_alarm(self, code):
        # Do not silently ignore an emergency-stop key registration failure: log it once per day
        # and report hotkey=0 in status.
        try:
            mark = self._p("hotkey_fail.txt")
            day = time.strftime("%Y-%m-%d")
            if os.path.exists(mark) and open(mark, encoding="utf-8").read().strip() == day:
                return
            open(mark, "w", encoding="utf-8").write(day)
            msg = (f"hands: the emergency-stop key was not registered. Another program may already use "
                   f"Ctrl+Alt+Shift+F12 (error {int(code)}). To stop hands, create a STOP file in the "
                   f"hands folder under the temp folder, or run `hands.py stop`.")
            try:
                sys.stderr.write(msg + "\n")
            except Exception:
                pass
            with open(self._p("daemon.log"), "ab") as f:
                f.write((time.strftime("%Y-%m-%dT%H:%M:%S ") + msg + "\n").encode("utf-8", "replace"))
        except Exception as e:
            self._log_exc(e)

    def _hotkey_main(self):
        u = ctypes.WinDLL("user32", use_last_error=True)
        if not u.RegisterHotKey(None, 1, 0x0001 | 0x0002 | 0x0004, 0x7B):
            self.hotkey_ok = False
            self._hotkey_alarm(ctypes.get_last_error())
            return
        self.hotkey_ok = True
        msg = wintypes.MSG()
        try:
            while not self._shut:
                if u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                    if msg.message == 0x0312:
                        self._toggle_stop()
                    u.TranslateMessage(ctypes.byref(msg))
                    u.DispatchMessageW(ctypes.byref(msg))
                else:
                    time.sleep(0.05)
        finally:
            u.UnregisterHotKey(None, 1)

    def _accept_loop(self):
        while not self._shut:
            try:
                self._inbox.put(self.listener.accept())
            except Exception:
                if self._shut:
                    return
                time.sleep(0.1)

    def _on_conn(self, conn):
        try:
            res = self.dispatch(conn.recv())
            conn.send(res)
        except EOFError:
            return
        except Exception as e:
            self._log_exc(e)
            try:
                conn.send(self._result("ERROR", "exception", "ERROR " + (str(e).splitlines() or ["error"])[0][:160]))
            except Exception:
                pass
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _serve(self):
        self.listener = Listener(rf"\\.\pipe\hands_{_user()}{_tag()}", "AF_PIPE", authkey=self._authkey())
        threading.Thread(target=self._accept_loop, name="hands-accept", daemon=True).start()
        while not self._shut:
            if time.time() - self.last_activity > self.idle_sec and not self._takeover_on():  # takeover mode never idles out
                break
            try:
                conn = self._inbox.get(timeout=0.5)
            except queue.Empty:
                continue
            self._on_conn(conn)

    def shutdown(self):
        self._shut = True
        self._takeover_off()
        try:
            self._q.put_nowait(None)
        except Exception:
            pass
        try:
            if self.listener is not None:
                self.listener.close()
        except Exception:
            pass
        try:
            M("inputs").release_all()
        except Exception as e:
            self._log_exc(e)
        inst = self._ocr_inst
        self._ocr_inst = None
        if inst is not None:
            try:
                inst.close()
            except Exception:
                pass

    def _keys_win(self, hwnd):
        got = self._win(hwnd)
        raw = got if isinstance(got, dict) else {}
        els = raw.get("elements") if isinstance(raw.get("elements"), list) else []
        win = {"title": raw.get("title"), "exe": raw.get("exe"), "elements": els}
        return got, raw, win

    def _focus_in(self, win, raw):
        els = [e for e in (win.get("elements") or []) if isinstance(e, dict)]
        found = None
        if isinstance(raw, dict):
            for key in ("focus", "focused", "focus_n", "focused_n"):
                ref = raw.get(key)
                if isinstance(ref, bool) or ref in (None, ""):
                    continue
                if isinstance(ref, dict):
                    found = ref
                    break
                if isinstance(ref, (int, str)):
                    for e in els:
                        if e.get("n") == ref or str(e.get("n")) == str(ref):
                            found = e
                            break
                    break
        if found is None:
            flags = ("focused", "focus", "is_focused", "has_focus", "keyboard_focus", "has_keyboard_focus")
            for e in els:
                hit = False
                for f in flags:
                    v = e.get(f)
                    if v is True or v == 1 or (isinstance(v, str) and v.lower() in ("1", "true", "yes")):
                        hit = True
                        break
                if hit:
                    found = e
                    break
        if not isinstance(found, dict):
            return None
        if str(found.get("type") or "") in ("W", "Window", "Pane", "Desktop"):
            return None
        return found

    def _el_in(self, win, el):
        if not isinstance(el, dict):
            return None
        n = el.get("n")
        if n not in (None, ""):
            for e in win.get("elements") or []:
                if isinstance(e, dict) and (e.get("n") == n or str(e.get("n")) == str(n)):
                    return e
        return el

    def _rejudge(self, text, focus_el, win):
        ck = M("policy").classify_keys(text, focus_el, win)
        if not isinstance(ck, dict):
            ck = {"danger": bool(ck), "terminal": False}
        else:
            ck = dict(ck)
        body = ""
        for k in ("body", "text", "detail", "message", "msg", "why", "reason"):
            v = ck.get(k)
            if v not in (None, ""):
                body = str(v)
                break
        ck["body"] = body
        return ck

    def _sync_saved_el(self, e2, hwnd):
        # With the same number, or the same (type, aid) in the same window, pass the latest element as saved_el.
        se = getattr(self, "saved_el", None)
        if not isinstance(se, dict):
            return
        hwnd = int(hwnd)
        aid = str(e2.get("aid") or "")
        typ = str(e2.get("type") or "")
        same = e2.get("n") is not None and se.get("n") == e2.get("n")
        if not same and aid and str(se.get("aid") or "") == aid and str(se.get("type") or "") == typ:
            try:
                same = int(se.get("hwnd", hwnd)) == hwnd
            except (TypeError, ValueError):
                same = False
        if not same:
            return
        latest = dict(e2)
        latest["name"] = e2.get("name") or ""
        if "hwnd" in se:
            latest["hwnd"] = hwnd
        self.saved_el = latest

    def _lookup_window_error(self, sn, obj):
        not_found = getattr(sn, "NotFound", None)
        ambiguous = getattr(sn, "Ambiguous", None)
        chain = [obj]
        cause = getattr(obj, "__cause__", None)
        if cause is not None and cause is not obj:
            chain.append(cause)
        for item in chain:
            name = type(item).__name__
            if name == "NotFound" or (isinstance(not_found, type) and isinstance(item, not_found)):
                return self._blocked("not_found")
            if name == "Ambiguous" or (isinstance(ambiguous, type) and isinstance(item, ambiguous)):
                return self._result("AMBIGUOUS", "window", self._format_ambiguous(item))
        if isinstance(obj, dict):
            code = str(obj.get("error") or obj.get("code") or "")
            if code in ("NotFound", "not_found"):
                return self._blocked("not_found")
            if code in ("Ambiguous", "ambiguous"):
                return self._result("AMBIGUOUS", "window", self._format_ambiguous(obj))
        return None

    def _format_ambiguous(self, obj):
        raw = None
        if isinstance(obj, dict):
            for key in ("candidates", "matches", "windows", "items", "hits", "choices"):
                if obj.get(key):
                    raw = obj.get(key)
                    break
        else:
            for attr in ("candidates", "matches", "windows", "items", "hits", "choices"):
                val = getattr(obj, attr, None)
                if val:
                    raw = val
                    break
            if raw is None:
                args = getattr(obj, "args", None) or ()
                if args and isinstance(args[0], (list, tuple, dict)):
                    raw = args[0]
        lines = []
        if isinstance(raw, dict) and "hwnd" not in raw and "title" not in raw:
            pairs = list(raw.items())
        else:
            pairs = list(raw or [])
        for c in pairs:
            hwnd, title = self._candidate_hwnd_title(c)
            lines.append(f"#{hwnd} {title}".rstrip())
        return "\n".join(lines)

    def _candidate_hwnd_title(self, c):
        if isinstance(c, dict):
            hwnd = c.get("hwnd", "")
            title = c.get("title")
            if title in (None, ""):
                title = c.get("name") or c.get("text") or ""
            return hwnd, title
        if isinstance(c, (list, tuple)) and len(c) == 2 and not isinstance(c[0], (list, tuple, dict)):
            return c[0], c[1]
        hwnd = getattr(c, "hwnd", "")
        title = getattr(c, "title", None)
        if title in (None, ""):
            title = getattr(c, "name", None) or getattr(c, "text", "") or ""
        return hwnd, title

    def _wait_field(self, el, key):
        if not isinstance(el, dict):
            return None
        if key in el:
            return el.get(key)
        alt = key[:1].upper() + key[1:]
        if alt in el:
            return el.get(alt)
        return None

    def _wait_match(self, snap, needle):
        want = str(needle)
        if want == "":
            return None
        for el in snap.get("elements") or []:
            if not isinstance(el, dict):
                continue
            for key in ("name", "value"):
                val = self._wait_field(el, key)
                if val is None:
                    continue
                text = str(val)
                if want == text or want in text:
                    return el
        return None

    def _wait_element_line(self, el):
        role = self._wait_field(el, "role")
        if role in (None, ""):
            role = self._wait_field(el, "control_type") or self._wait_field(el, "type") or ""
        name = self._wait_field(el, "name")
        value = self._wait_field(el, "value")
        name_s = "" if name is None else str(name)
        value_s = "" if value is None else str(value)
        parts = []
        if str(role).strip():
            parts.append(str(role).strip())
        if name_s:
            parts.append(name_s)
        if value_s and value_s != name_s:
            parts.append(value_s)
        return " ".join(parts).strip()

    def _as_bool(self, v):
        if isinstance(v, str):
            return v.strip().lower() in ("1", "true", "yes", "y", "on")
        return bool(v)

    def _mut_ok(self, res):
        if isinstance(res, dict):
            return res.get("status") == "OK"
        if isinstance(res, (tuple, list)) and res:
            return res[0] == "OK"
        return False

    def _recorder(self):
        import recipes
        rec = getattr(self, "recorder", None)
        if rec is None:
            rec = recipes.Recorder()
            self.recorder = rec
        self._hook_mutate()
        return rec

    def _hook_mutate(self):
        if getattr(self, "_rec_hook", False):
            return
        raw = self._mutate

        def _mutate(*a, **k):
            res = raw(*a, **k)
            if not getattr(self, "_rec_on", False) or not self._mut_ok(res):
                return res
            kind = a[0] if a and isinstance(a[0], str) else (k.get("op") or k.get("kind"))
            el = k.get("el")
            win = k.get("win")
            ad = {}
            if len(a) > 1 and isinstance(a[1], dict):
                ad = a[1]
            elif len(a) > 1 and not callable(a[1]):
                el = a[1] if el is None else el
                if len(a) > 2 and not callable(a[2]) and not isinstance(a[2], dict):
                    win = a[2] if win is None else win
            if isinstance(k.get("args"), dict):
                ad = k["args"]
            if el is None:
                el = ad.get("el")
            if win is None:
                win = ad.get("win", ad.get("window"))
            if isinstance(res, dict):
                if el is None:
                    el = res.get("el")
                if win is None:
                    win = res.get("win", res.get("window"))
            secret = self._as_bool(ad.get("secret") if "secret" in ad else k.get("secret"))
            extra = {}
            if not secret and ("text" in ad or "text" in k):
                extra["text"] = ad["text"] if "text" in ad else k.get("text")
            for key in ("spec", "name", "delta", "lines", "to", "ms"):
                if ad.get(key) not in (None, ""):
                    extra[key] = ad[key]
                elif k.get(key) not in (None, ""):
                    extra[key] = k[key]
            if secret:
                extra.pop("text", None)
                extra["secret"] = True
            op = "set_text" if kind == "type" else kind
            rec = getattr(self, "recorder", None)
            if rec is not None and op:
                rec.add(op, el, win, **extra)
            return res

        self._mutate = _mutate
        self._rec_hook = True

    def _op_find_window(self, spec):
        return self._find_window(spec)

    def _op_take(self, win):
        return self._take(win)

    def _op_click(self, el):
        return self._click(el)

    def _op_set_text(self, el, text=""):
        return self._set_text(el, "" if text is None else text)

    def _op_key(self, spec):
        return self._key(spec)

    def _op_wait(self, ms=0):
        return self._wait(ms)

    def run(self):
        try:
            M("geometry").set_dpi_awareness()
            M("inputs").release_all()
            M("actions").set_stopped_checker(self._stopped)
            M("actions").set_takeover_checker(self._takeover_on)
            self._takeover_off()  # takeover left over from a previous run is not inherited
            self._clean_tmp()
            self._acquire_mutex()
            self._start_worker()
            threading.Thread(target=self._hotkey_main, name="hands-hotkey", daemon=True).start()
            self._serve()
        finally:
            self.shutdown()


def selftest():
    import copy, types
    root = tempfile.mkdtemp(prefix="hands-daemon-")
    box = {"els": []}
    for aid in ("a", "b"):
        box["els"].append({"n": 0, "type": "B", "name": "Go", "value": "", "aid": aid, "rid": [1],
                           "rect": [0, 0, 10, 10], "src": "uia", "enabled": True, "password": False,
                           "patterns": ["invoke"], "depth": 1})
    fm, lg, sn = types.ModuleType("fmtutil"), types.ModuleType("logs"), types.ModuleType("snapshot")

    def clean(s, maxlen=60):
        s = "" if s is None else str(s)
        for a, b in (("\r", " "), ("\n", " "), ("\t", " "), ("[", "⟦"), ("]", "⟧")):
            s = s.replace(a, b)
        s = " ".join(s.split())
        maxlen = int(maxlen)
        return s if len(s) <= maxlen else s[:max(0, maxlen - 1)] + "…"

    def result(status, reason="", body=""):
        return {"status": status, "reason": reason or "", "text": "" if body is None else str(body)}

    fm.clean, fm.est_tokens, fm.result = clean, (lambda t: max(1, (len(t) + 3) // 4)), result
    lg.rows = []

    def log_tokens(cmd, text):
        lg.rows.append((cmd, text))

    def stats(days=7):
        return {"days": int(days), "calls": 0}

    lg.log_tokens, lg.stats = log_tokens, stats

    def take(hwnd, max_elements=150, node_budget=2500, time_budget=8.0, max_depth=14, region=None, max_value_chars=80):
        return {"hwnd": int(hwnd), "pid": 1, "title": "t", "cls": "C", "exe": "notepad.exe",
                "ts": time.time(), "truncated": False, "elements": [copy.deepcopy(e) for e in box["els"]]}

    def list_windows():
        return [{"hwnd": 7, "title": "t", "pid": 1}]

    def find_window(spec):
        if isinstance(spec, dict) and spec.get("hwnd") not in (None, ""):
            return {"hwnd": int(spec["hwnd"]), "title": "t"}
        if isinstance(spec, int) or (isinstance(spec, str) and str(spec).strip().lstrip("-").isdigit()):
            return {"hwnd": int(spec), "title": "t"}
        raise sn.NotFound(str(spec))

    def body_text(hwnd, max_chars=8000):
        return "body"

    def reresolve(saved_el, hwnd):
        return dict(saved_el)

    class _NF(Exception):
        pass

    class _AM(Exception):
        pass

    sn.NotFound, sn.Ambiguous = _NF, _AM
    sn.take, sn.list_windows, sn.find_window = take, list_windows, find_window
    sn.body_text, sn.reresolve = body_text, reresolve
    sn.UiaError = type("UiaError", (Exception,), {})
    sys.modules["fmtutil"], sys.modules["logs"], sys.modules["snapshot"] = fm, lg, sn
    d = Daemon(root)
    d.ocr_min = 0
    a, b = d._exec("see", {"window": 7}), d._exec("see", {"window": 7})
    assert a["status"] == "OK" and a["text"] == b["text"] and set(d.refs) == {1000, 1001}
    used, top = max(d.refs), d.reserved
    d2 = Daemon(root)
    assert d2.next_n >= top + 1000 and d2.next_n > used
    st = d._exec("click", {"n": used + 99999})
    assert st["status"] == "BLOCKED" and st["reason"] == "stale" and st["text"].startswith("BLOCKED stale")
    am = d._exec("click", {"name": "Go", "window": 7})
    assert am["status"] == "AMBIGUOUS" and "[1000]" in am["text"] and "[1001]" in am["text"]
    icon = {"type": "I", "name": "", "value": "", "aid": "", "rect": [0, 0, 1, 1], "src": "uia"}
    dup = {"hwnd": 8, "elements": [dict(icon), dict(icon), dict(icon)]}
    n1 = [e["n"] for e in d._absorb(copy.deepcopy(dup))["elements"]]
    n2 = [e["n"] for e in d._absorb(copy.deepcopy(dup))["elements"]]
    assert len(set(n1)) == 3 and n1 == n2, (n1, n2)
    nf = d._exec("click", {"name": "Nope", "window": 7})
    assert nf["status"] == "BLOCKED" and nf["reason"] == "not_found"
    cap, real_cap = types.ModuleType("capture"), sys.modules.get("capture")
    cap.CaptureError = type("CaptureError", (Exception,), {})

    def grab_min(hwnd, region=None):
        raise cap.CaptureError("minimized")

    cap.grab = grab_min
    sys.modules["capture"] = cap
    try:
        g, ge = d._grab(7, None)
        assert g is None and ge["status"] == "BLOCKED" and ge["reason"] == "minimized"
    finally:
        if real_cap is None:
            sys.modules.pop("capture", None)
        else:
            sys.modules["capture"] = real_cap
    d.req_timeout = 0.25
    gate = threading.Event()
    g0 = d._gen
    assert d._submit(lambda: gate.wait(3) or {"status": "OK", "reason": "", "text": "OK"}, d.req_timeout) is None
    assert d._gen > g0
    assert d._submit(lambda: {"status": "OK", "reason": "", "text": "OK"}, 2)["status"] == "OK"
    gate.set()
    started, gate2 = threading.Event(), threading.Event()

    def block():
        started.set()
        gate2.wait(3)
        return {"status": "OK", "reason": "", "text": "OK"}

    th = threading.Thread(target=lambda: d._submit(block, 5))
    th.start()
    assert started.wait(2)
    t1 = time.time()
    rs = d.dispatch({"proto": 1, "cmd": "stop", "args": {}})
    assert time.time() - t1 < 0.8 and rs["status"] == "STOPPED" and d._stopped()
    t2 = time.time()
    rr = d.dispatch({"proto": 1, "cmd": "resume", "args": {}})
    assert time.time() - t2 < 0.8 and rr["status"] == "ERROR" and rr["reason"] == "unknown"
    assert "resume" not in d._handlers
    p = d._p("t.jsonl")
    d._jsonl_add(p, {"a": 1})
    open(p, "ab").write(b'{"broken"')
    assert d._jsonl_read(p) == [{"a": 1}] and lg.rows
    gate2.set()
    th.join(2)
    print("selftest OK")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "run":
        Daemon().run()
    else:
        selftest()
