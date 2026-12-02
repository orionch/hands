# -*- coding: utf-8 -*-
"""hands logs and stats. Creates no files or threads on import.
base_dir() honours HANDS_BASE. The usd of claude_p goes to the nominal column only.
chain_usd counts once per non-shadow decision_id. Percentile = ceil(p/100*n)-1.
Confirmed evidence is only user_override|error_text; anything else is kept apart as assumed.
Unless log_labels is set, the raw name is replaced by label_hash (first 12 chars of sha1) and name_len."""
from __future__ import annotations
import hashlib, json, math, os, tempfile, threading, time, uuid
_LOCK = threading.RLock()
_MAX, _LINE_MAX = 2000, 65536
def base_dir() -> str:
    env = os.environ.get("HANDS_BASE")
    if env:
        return env
    root = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    return os.path.join(root, "hands")
def _cap(s, n=_MAX) -> str:
    s = str(s)
    return s if len(s) <= n else (s[:n - 1] + "…")
def _labels_on() -> bool:
    cfg = read_json(os.path.join(base_dir(), "config.json"), None)
    return isinstance(cfg, dict) and cfg.get("log_labels") is True
def _scrub(obj, depth=0, redact_name=False):
    if depth > 8: return None
    if isinstance(obj, str): return _cap(obj)
    if isinstance(obj, float): return obj if math.isfinite(obj) else None
    if isinstance(obj, (int, bool)) or obj is None: return obj
    if isinstance(obj, list): return [_scrub(x, depth + 1, redact_name) for x in obj[:200]]
    if not isinstance(obj, dict): return _cap(obj, 200)
    pwd, out = obj.get("password") is True, {}
    for k, v in list(obj.items())[:200]:
        ks = _cap(k, 80)
        if pwd and ks == "value": continue
        if redact_name and ks == "name" and isinstance(v, str):
            out["name_len"] = len(v)
            if "label_hash" not in obj and "label_hash" not in out:
                out["label_hash"] = hashlib.sha1(v.encode("utf-8", "replace")).hexdigest()[:12]
            continue
        out[ks] = _scrub(v, depth + 1, redact_name)
    return out
def _path(name: str) -> str:
    base = os.path.basename(str(name).replace("\\", "/"))
    if not base or base in (".", ".."): raise ValueError("bad log name")
    if not base.endswith(".jsonl"): base += ".jsonl"
    return os.path.join(base_dir(), base)
def _atomic_replace(path: str, data: bytes) -> None:
    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".hands-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data); f.flush(); os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try: os.unlink(tmp)
        except OSError: pass
        raise
def atomic_write_json(path, obj) -> None:
    body = _scrub(obj) if isinstance(obj, (dict, list)) else obj
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") + b"\n"
    with _LOCK: _atomic_replace(path, data)
def read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f: return json.loads(f.read())
    except (OSError, json.JSONDecodeError, UnicodeError, ValueError):
        return default
def append_jsonl(name, obj) -> None:
    """Append one line (lock, flush, fsync). Adds a newline first if the file does not end with one."""
    if not isinstance(obj, dict): raise TypeError("obj must be dict")
    rec = _scrub(obj, redact_name=not _labels_on())
    line = json.dumps(rec, ensure_ascii=False, separators=(",", ":"))
    if len(line) > _LINE_MAX:
        line = json.dumps({"ts": rec.get("ts"), "error": "line_too_long"}, separators=(",", ":"))
    path = _path(name)
    with _LOCK:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tail = b""
        if os.path.exists(path) and os.path.getsize(path):
            with open(path, "rb") as r:
                r.seek(-1, os.SEEK_END); tail = r.read(1)
        with open(path, "ab") as f:
            if tail and tail != b"\n": f.write(b"\n")
            f.write((line + "\n").encode("utf-8"))
            f.flush(); os.fsync(f.fileno())
def read_jsonl(name, since=None):
    path, out = _path(name), []
    with _LOCK:
        if not os.path.isfile(path): return out
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                s = line.strip()
                if not s: continue
                try: obj = json.loads(s)
                except json.JSONDecodeError: continue
                if not isinstance(obj, dict): continue
                ts = obj.get("ts")
                if since is not None and (type(ts) not in (int, float) or ts < since): continue
                out.append(obj)
    return out
def log_action(rec) -> None:
    if not isinstance(rec, dict): raise TypeError("rec must be dict")
    row = dict(rec); row.setdefault("ts", time.time()); append_jsonl("actions.jsonl", row)
def action_attempt(kind, target="", **fields) -> str:
    """Log phase=attempt before acting and return the action_id."""
    aid = uuid.uuid4().hex
    rec = dict(fields)
    rec.update(phase="attempt", action_id=aid, ts=time.time(), kind=_cap(kind, 80), target=_cap(target, 200))
    log_action(rec)
    return aid
def action_done(action_id, status, reason="", **fields) -> None:
    rec = dict(fields)
    rec.update(phase="done", action_id=_cap(action_id, 80), ts=time.time(), status=_cap(status, 40), reason=_cap(reason, 300))
    log_action(rec)
def log_decision(rec) -> None:
    if not isinstance(rec, dict): raise TypeError("rec must be dict")
    row = dict(rec); row.setdefault("ts", time.time()); append_jsonl("decisions.jsonl", row)
def log_outcome(decision_id, outcome, evidence) -> None:
    oc, evs = {"ok", "fail", "overridden"}, {"user_override", "error_text", "no_change", "assumed"}
    append_jsonl("outcomes.jsonl", {"ts": time.time(), "decision_id": _cap(decision_id, 80),
        "outcome": outcome if outcome in oc else "fail", "evidence": evidence if evidence in evs else "assumed"})
def _est_tokens(text: str) -> int:
    try:
        import fmtutil
        return int(fmtutil.est_tokens(text))
    except Exception:
        pass
    hangul = alnum = other = 0
    for ch in text:
        o = ord(ch)
        if "\uac00" <= ch <= "\ud7a3" or 0x1100 <= o <= 0x11FF or 0x3130 <= o <= 0x318F: hangul += 1
        elif ch.isascii() and ch.isalnum(): alnum += 1
        else: other += 1
    return hangul + (alnum + 3) // 4 + other
def log_tokens(cmd, text) -> None:
    body = text if isinstance(text, str) else str(text)
    append_jsonl("tokens.jsonl", {"ts": time.time(), "cmd": _cap(cmd, 80), "est_tokens": _est_tokens(body)})
def _num(v):
    if type(v) not in (int, float): return None
    x = float(v)
    return x if math.isfinite(x) else None
def _money(row):
    usd, nom = _num(row.get("usd")), _num(row.get("nominal_usd"))
    if str(row.get("route") or "") == "claude_p":
        v = nom if nom is not None else usd
        return 0.0, 0.0 if v is None else v
    real = 0.0 if usd is None or row.get("cost_known") is False else usd
    return real, 0.0 if nom is None else nom
def _pct(vals, p):
    if not vals: return None
    xs = sorted(vals)
    return xs[max(0, min(len(xs) - 1, math.ceil(p / 100.0 * len(xs)) - 1))]
def stats(days=7) -> str:
    """Per backend/route: call count, acceptance rate, p50/p95, usd, nominal_usd, chain per 1000, shadow agreement, outcome."""
    since = time.time() - float(days) * 86400.0
    decs, outs = read_jsonl("decisions.jsonl", since=since), read_jsonl("outcomes.jsonl", since=since)
    groups = {}
    for r in decs:
        key = (_cap(r.get("backend") or "-", 40).replace(" ", "_"), _cap(r.get("route") or "-", 40).replace(" ", "_"))
        groups.setdefault(key, []).append(r)
    def tail(rows):
        flags = [r["accepted"] for r in rows if isinstance(r.get("accepted"), bool)]
        acc = None if not flags else 100.0 * sum(1 for x in flags if x) / len(flags)
        lats = [x for x in (_num(r.get("latency_ms")) for r in rows) if x is not None]
        real = nom = 0.0
        for r in rows:
            a, b = _money(r); real += a; nom += b
        def ms(v):
            return "-" if v is None else (str(int(round(v))) if abs(v - round(v)) < 1e-6 else f"{v:.1f}")
        acc_s = "-" if acc is None else f"{acc:.1f}"
        return len(rows), f"{len(rows)} {acc_s} {ms(_pct(lats, 50))} {ms(_pct(lats, 95))} {real:.6f} {nom:.6f}"
    lines, warns, all_rows = ["backend route n accept p50_ms p95_ms usd nominal_usd"], [], []
    for k in sorted(groups):
        all_rows += groups[k]
        n, t = tail(groups[k]); lines.append(f"{k[0]} {k[1]} {t}")
        if n < 30: warns.append(f"WARN sample<30 backend={k[0]} route={k[1]} n={n}")
    n, t = tail(all_rows); lines.append(f"TOTAL * {t}")
    if n < 30: warns.append(f"WARN sample<30 backend=TOTAL route=* n={n}")
    chain, prim = {}, {}
    for r in decs:
        if r.get("shadow_of"): continue
        did = str(r.get("decision_id") or "")
        if not did: continue
        c = _num(r.get("chain_usd"))
        if did not in chain: chain[did] = 0.0
        if c is not None: chain[did] = c
        prev = prim.get(did)
        if prev is None or (prev.get("fallback_from") and not r.get("fallback_from")): prim[did] = r
    nd = len(chain)
    per = (sum(chain.values()) / nd * 1000.0) if nd else 0.0
    lines.append(f"per_1000_chain_usd={per:.6f} n_decisions={nd}")
    agree = pairs = 0
    for r in decs:
        base = prim.get(str(r.get("shadow_of") or ""))
        if not base: continue
        if r.get("q_hash") and base.get("q_hash") and r["q_hash"] != base["q_hash"]: continue
        pairs += 1; agree += int(r.get("choice") == base.get("choice"))
    rate = (100.0 * agree / pairs) if pairs else 0.0
    lines.append(f"shadow_agree={agree}/{pairs} rate={rate:.1f}")
    for title, want in (("outcomes_confirmed", True), ("outcomes_assumed", False)):
        cnt, m = {"ok": 0, "fail": 0, "overridden": 0}, 0
        for r in outs:
            hit = str(r.get("evidence") or "") in ("user_override", "error_text")
            oc = str(r.get("outcome") or "")
            if hit == want and oc in cnt:
                cnt[oc] += 1; m += 1
        lines.append(f"{title} ok={cnt['ok']} fail={cnt['fail']} overridden={cnt['overridden']} n={m}")
    if pairs < 30: warns.append(f"WARN sample<30 shadow n={pairs}")
    if nd < 30: warns.append(f"WARN sample<30 decisions n={nd}")
    return "\n".join(lines + warns) + "\n"
def prune(days=90) -> int:
    """Remove lines older than `days` and broken lines. Returns the number of removed lines."""
    root = base_dir()
    if not os.path.isdir(root): return 0
    cutoff, removed = time.time() - float(days) * 86400.0, 0
    with _LOCK:
        try: names = [fn for fn in os.listdir(root) if fn.endswith(".jsonl")]
        except OSError: return 0
        for fn in names:
            path = os.path.join(root, fn)
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as f: raw = f.read().splitlines()
            except OSError: continue
            kept = []
            for s in raw:
                s = s.strip()
                if not s: continue
                try: obj = json.loads(s)
                except json.JSONDecodeError:
                    removed += 1; continue
                ts = obj.get("ts") if isinstance(obj, dict) else None
                if type(ts) in (int, float) and ts < cutoff:
                    removed += 1; continue
                kept.append(s)
            _atomic_replace(path, (("\n".join(kept) + "\n") if kept else "").encode("utf-8"))
    return removed
def selftest() -> str:
    import shutil
    td, old = tempfile.mkdtemp(prefix="hands-logs-"), os.environ.get("HANDS_BASE")
    os.environ["HANDS_BASE"] = td
    try: _selftest_body()
    finally:
        if old is None: os.environ.pop("HANDS_BASE", None)
        else: os.environ["HANDS_BASE"] = old
        shutil.rmtree(td, ignore_errors=True)
    return "selftest ok"
def _selftest_body() -> None:
    os.makedirs(base_dir(), exist_ok=True)
    rp = _path("round.jsonl")
    open(rp, "w", encoding="utf-8", newline="\n").write('{"ts":1,"a":1}\nNOTJSON\n{"ts":2,"a":2}\n{"ts":3,"a":')
    assert [r["a"] for r in read_jsonl("round")] == [1, 2] and read_jsonl("round", since=2)[0]["a"] == 2
    append_jsonl("round", {"ts": 4, "a": 4})
    assert [r["a"] for r in read_jsonl("round")] == [1, 2, 4]
    aid = action_attempt("click", "12"); action_done(aid, "OK", "fine")
    assert [r["phase"] for r in read_jsonl("actions") if r.get("action_id") == aid] == ["attempt", "done"]
    log_action({"password": True, "value": "secret-pw", "name": "element-raw"})
    blob = open(_path("actions.jsonl"), encoding="utf-8").read()
    assert "secret-pw" not in blob and "element-raw" not in blob
    p = os.path.join(base_dir(), "s.json"); atomic_write_json(p, {"k": 1}); assert read_json(p, {}) == {"k": 1}
    p = os.path.join(base_dir(), "bad.json"); open(p, "w", encoding="utf-8").write("{no"); assert read_json(p, {"d": 1}) == {"d": 1}
    now = time.time()
    spec = [
        ("d1", "primary", "primary", 100, 0.5, None, True, 1.0, "1", None, None, "q1", 0, True),
        ("d2", "primary", "primary", 300, 0.5, None, False, 2.0, "2", None, None, "q2", 0, True),
        ("d2", "haiku", "api", 200, 1.0, None, True, 2.0, "2", "primary", None, "q2", 0, True),
        ("d3", "haiku", "claude_p", 400, 9.0, 8.0, True, 3.0, "1", None, None, None, 0, False),
        ("s1", "haiku", "api", 150, 0.0, None, None, None, "1", None, "d1", "q1", 0, True),
        ("s2", "haiku", "api", 500, 0.0, None, None, None, "3", None, "d2", "q2", 0, True),
        ("old7", "primary", "primary", 1, 100.0, None, True, 100.0, "1", None, None, None, 10, True),
    ]
    for did, b, rt, lat, usd, nom, acc, chain, ch, fb, sh, qh, age, known in spec:
        rec = {"ts": now - age * 86400, "decision_id": did, "backend": b, "route": rt, "latency_ms": lat, "usd": usd, "choice": ch, "cost_known": known}
        if nom is not None: rec["nominal_usd"] = nom
        if acc is not None: rec["accepted"] = acc
        if chain is not None: rec["chain_usd"] = chain
        if fb: rec["fallback_from"] = fb
        if sh: rec["shadow_of"] = sh
        if qh: rec["q_hash"] = qh
        log_decision(rec)
    log_outcome("d1", "ok", "user_override"); log_outcome("d2", "fail", "error_text")
    log_outcome("d3", "ok", "assumed"); log_outcome("dx", "overridden", "no_change")
    secret = "dummy-secret"; log_tokens("see", secret)
    assert secret not in open(_path("tokens.jsonl"), encoding="utf-8").read()
    text = stats(7)
    need = ["haiku api 3 100.0 200 500 1.000000 0.000000", "haiku claude_p 1 100.0 400 400 0.000000 8.000000",
            "primary primary 2 50.0 100 300 1.000000 0.000000", "TOTAL * 6 75.0 200 500 2.000000 8.000000",
            "per_1000_chain_usd=2000.000000 n_decisions=3", "shadow_agree=1/2 rate=50.0",
            "outcomes_confirmed ok=1 fail=1 overridden=0 n=2", "outcomes_assumed ok=1 fail=0 overridden=1 n=2",
            "WARN sample<30 backend=primary route=primary n=2", "WARN sample<30 shadow n=2", "WARN sample<30 decisions n=3"]
    for s in need:
        if s not in text: raise AssertionError(s)
    assert "9.000000" not in text and "100.000000" not in text
    append_jsonl("old.jsonl", {"ts": now - 100 * 86400, "a": "gone"})
    append_jsonl("old.jsonl", {"ts": now, "a": "stay"})
    assert prune(90) >= 1 and [r["a"] for r in read_jsonl("old")] == ["stay"]
    ids = [r.get("decision_id") for r in read_jsonl("decisions")]
    assert "d1" in ids and "old7" in ids
if __name__ == "__main__":
    print(selftest())
