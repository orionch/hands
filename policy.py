# policy.py - decides which actions are dangerous and which windows may be sent to an AI helper.
"""Looks at labels and the current element only. The window title is never evidence of danger.
OCR clicks are always dangerous.

Defaults are deliberately generic. Override or extend them in config.json (see config.example.json):
  danger_words, generic_confirm, external_ok_exe, external_deny_exe, external_deny_title, log_labels.
Config lookup order: $HANDS_CONFIG, $HANDS_BASE/config.json, %LOCALAPPDATA%/hands/config.json,
then config.json next to this file. Words containing non-ASCII letters match as substrings, so
you can add labels in your own language.
"""
from __future__ import annotations

import hashlib
import json
import os
import re

_HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(_HERE, "config.json")
_MAX = 4000
_PREFIXES = ("button", "btn", "cmd", "menu", "mnu", "item", "lbl", "chk", "rad", "tsb")
_DANGER = (
    "delete", "remove", "send", "submit", "pay", "purchase", "buy", "format", "overwrite",
    "erase", "reset", "uninstall", "discard", "wipe", "transfer", "permanently",
)
_CONFIRM = ("yes", "ok", "confirm", "continue", "proceed", "don't save")
_EXE_OK = ("notepad.exe", "calc.exe", "mspaint.exe")
# Sensitive apps whose windows are never sent to an AI helper: password managers,
# mail and chat clients. Everything else is allowed unless the title matches below.
_EXE_DENY = (
    "keepass.exe", "keepassxc.exe", "1password.exe", "bitwarden.exe", "lastpass.exe", "dashlane.exe",
    "outlook.exe", "olk.exe", "thunderbird.exe",
    "slack.exe", "discord.exe", "whatsapp.exe", "telegram.exe", "signal.exe",
)
# Windows that cannot be told apart by exe (browsers, terminals): matched by title, lowercase substring.
_TITLE_DENY = (
    "password", "sign in", "log in", "login", "banking", "bank of", "payment", "checkout", "paypal",
    "credit card", "wallet", "gmail", "outlook", "inbox", "sudo", "administrator:",
)
_TERM = {
    "windowsterminal", "windowsterminal.exe", "pwsh", "pwsh.exe", "powershell",
    "powershell.exe", "cmd", "cmd.exe", "claude", "claude.exe", "node",
    "node.exe", "conhost", "conhost.exe",
}


def _defaults():
    return {
        "danger_words": list(_DANGER),
        "generic_confirm": list(_CONFIRM),
        "external_ok_exe": list(_EXE_OK),
        "external_deny_exe": list(_EXE_DENY),
        "external_deny_title": list(_TITLE_DENY),
        "log_labels": False,
    }


def _strs(items, n, m):
    out = []
    if not isinstance(items, list):
        return out
    for it in items[:n]:
        if isinstance(it, str) and it.strip():
            out.append(it.strip()[:m])
    return out


def _config_candidates():
    out = []
    env = os.environ.get("HANDS_CONFIG")
    if env:
        out.append(env)
    base = os.environ.get("HANDS_BASE")
    if base:
        out.append(os.path.join(base, "config.json"))
    root = os.environ.get("LOCALAPPDATA")
    if root:
        out.append(os.path.join(root, "hands", "config.json"))
    out.append(CONFIG_PATH)
    return out


def load_config(path=None):
    """Built-in defaults when config.json is missing or broken. Reads only, never creates files."""
    cfg = _defaults()
    data = None
    for cand in ([path] if path is not None else _config_candidates()):
        try:
            with open(cand, "r", encoding="utf-8-sig") as f:
                data = json.loads(f.read(262144))
            break
        except (OSError, json.JSONDecodeError, UnicodeError, ValueError):
            continue
    if data is None:
        return cfg
    if not isinstance(data, dict):
        return cfg
    if isinstance(data.get("danger_words"), list):
        cfg["danger_words"] = _strs(data["danger_words"], 200, 64)
    if isinstance(data.get("generic_confirm"), list):
        cfg["generic_confirm"] = _strs(data["generic_confirm"], 80, 64)
    if isinstance(data.get("external_ok_exe"), list):
        cfg["external_ok_exe"] = _strs(data["external_ok_exe"], 80, 260)
    if isinstance(data.get("external_deny_exe"), list):
        cfg["external_deny_exe"] = _strs(data["external_deny_exe"], 200, 260)
    if isinstance(data.get("external_deny_title"), list):
        cfg["external_deny_title"] = _strs(data["external_deny_title"], 200, 80)
    if isinstance(data.get("log_labels"), bool):
        cfg["log_labels"] = data["log_labels"]
    return cfg


def _clip(s, n=_MAX):
    if s is None:
        return ""
    if not isinstance(s, str):
        s = str(s)
    return s if len(s) <= n else s[:n]


def _nonascii(s):
    return any(ord(c) > 127 for c in s)


def _fold(s):
    return _clip(s).casefold().replace("’", "'").replace("‘", "'").replace("`", "'")


def _camel(s):
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", s)
    return re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", s)


def _ko_forms(word):
    return (word.replace(" ", ""),)


def _en_hit(text, word):
    tokens = set(re.findall(r"[a-z0-9]+", _camel(text).casefold()))
    if word in tokens:
        return True
    g = re.sub(r"[^a-z0-9]", "", _camel(text).casefold())
    for _ in range(6):
        nxt = next((g[len(p):] for p in _PREFIXES if g.startswith(p) and len(g) > len(p)), None)
        if nxt is None:
            break
        g = nxt
    return g == word or (g.startswith(word) and g[len(word):].isdigit())


def _hit(text, words):
    if not text:
        return None
    raw, flat = _clip(text), _fold(text).replace(" ", "")
    for w in words:
        wl = _fold(w).strip()
        if not wl:
            continue
        if _nonascii(wl):
            if any(form and form in flat for form in _ko_forms(wl)):
                return w
        elif _en_hit(raw, wl):
            return w
    return None


def _clean(s, maxlen):
    """Same sanitising as fmtutil.clean. Runs of 6+ digits become ######."""
    buf = []
    for ch in _clip(s, 8000):
        o = ord(ch)
        buf.append(" " if ch in "\r\n\t" or o < 32 or o == 127 else "⟦" if ch == "[" else "⟧" if ch == "]" else ch)
    text = re.sub(r" {2,}", " ", "".join(buf)).strip()
    text = re.sub(r"\d{6,}", "######", text)
    if maxlen > 0 and len(text) > maxlen:
        text = text[: maxlen - 1].rstrip() + "…"
    return text


def _exe(exe):
    return _clip(exe, 520).strip().strip('"').replace("/", "\\").split("\\")[-1].casefold()


def _parts(el):
    return (
        _clip(el.get("name") or ""),
        _clip(el.get("aid") or ""),
        _clip(el.get("tooltip") or el.get("help") or el.get("helptext") or ""),
    )


def _norm_phrase(raw):
    s = _fold(raw).replace("&", " ")
    s = re.sub(r"\([^)]{0,12}\)", " ", s)
    s = re.sub(r"[….?!]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _confirm_sets(phrases):
    exact, compact = set(), set()
    for p in phrases:
        n = _norm_phrase(p)
        if n:
            exact.add(n)
            compact.add(n.replace(" ", "").replace("'", ""))
    return exact, compact


def _aid_label(aid):
    toks = re.sub(r"[^\w ]", " ", _camel(aid)).split()
    while toks and toks[0].casefold() in _PREFIXES:
        toks = toks[1:]
    return " ".join(toks)


def _is_generic(el, phrases):
    name, aid, tip = _parts(el)
    n = _norm_phrase(name.strip() or _aid_label(aid) or tip.strip())
    if not n:
        return False
    exact, compact = _confirm_sets(phrases)
    return n in exact or n.replace(" ", "").replace("'", "") in compact


def _body_hit(win, words, skip_n):
    """Body name/value only. Skips text equal to the title, windows (W) and password values."""
    if not isinstance(win, dict) or not isinstance(win.get("elements"), list):
        return None
    title = _clip(win.get("title") or "").strip()
    for el in win["elements"][:300]:
        if not isinstance(el, dict) or el.get("type") == "W":
            continue
        if skip_n is not None and el.get("n") == skip_n:
            continue
        fields = [_clip(el.get("name") or "")]
        if not el.get("password"):
            fields.append(_clip(el.get("value") or ""))
        for t in fields:
            if title and t.strip() == title:
                continue
            hit = _hit(t, words)
            if hit:
                return hit
    return None


def classify_target(el, win, config=None):
    """name/aid/tooltip plus current state. A dangerous label stays dangerous even when enabled. OCR and type O are always dangerous."""
    cfg = config or load_config()
    words = cfg.get("danger_words") or []
    if not isinstance(el, dict):
        return {"danger": False, "why": "bad_element"}
    if el.get("src") == "ocr" or el.get("type") == "O":
        return {"danger": True, "why": "ocr_unverified"}
    for part in _parts(el):
        hit = _hit(part, words)
        if hit:
            return {"danger": True, "why": "danger_word:" + hit.casefold()}
    if _is_generic(el, cfg.get("generic_confirm") or []):
        hit = _body_hit(win, words, el.get("n"))
        if hit:
            return {"danger": True, "why": "confirm_body:" + hit.casefold()}
    return {"danger": False, "why": ""}


def is_terminal(win):
    """True when the exe is a terminal or the title contains "claude" (case-insensitive)."""
    if not isinstance(win, dict):
        return False
    if _exe(win.get("exe") or "") in _TERM:
        return True
    return "claude" in _clip(win.get("title") or "", 500).casefold()


def _risky(raw):
    if any(c in raw for c in ("\n", "\r", "\u2028", "\u2029")):
        return True, "newline"
    s = re.sub(r"\s+", "", _fold(raw).strip().replace("{", "").replace("}", ""))
    parts = [p for p in s.split("+") if p]
    if "f4" in parts and "alt" in parts:
        return True, "alt+f4"
    base = parts[-1] if parts else ""
    if base in ("enter", "return"):
        return True, "enter"
    if base in ("delete", "del"):
        return True, "delete"
    return False, ""


def _key_result(danger, blocked, why):
    # blocked wins (a terminal is refused, not confirmed). Only dangerous keys need confirmation.
    status = "BLOCKED" if blocked else "NEED_CONFIRM" if danger else "OK"
    return {"danger": danger, "blocked": blocked, "why": why, "status": status}


def classify_keys(keys_or_text, focus_el, win, config=None):
    """All terminal input is refused. Enter/Delete/Alt+F4/newline are dangerous only when the focused element is."""
    cfg = config or load_config()
    if is_terminal(win):
        return _key_result(True, True, "terminal")
    if isinstance(keys_or_text, (list, tuple)):
        raw = "+".join(_clip(x, 80) for x in list(keys_or_text)[:30])
    else:
        raw = _clip(keys_or_text)
    risky, kind = _risky(raw)
    if risky and isinstance(focus_el, dict) and classify_target(focus_el, win, config=cfg)["danger"]:
        return _key_result(True, False, kind)
    return _key_result(False, False, "")


def allow_external(win, elements, config=None):
    """Refuses only sensitive apps and windows. Unknown process = refuse. The allow list is weaker than the deny list."""
    cfg = config or load_config()
    if not isinstance(win, dict) or (elements is not None and not isinstance(elements, (list, tuple))):
        return {"allow": False, "why": "bad_input"}
    base = _exe(win.get("exe") or "")
    if not base:
        return {"allow": False, "why": "unknown_exe"}
    deny = {_exe(x) for x in cfg.get("external_deny_exe") or []}
    if base in deny or base + ".exe" in deny:
        return {"allow": False, "why": "denied_exe"}
    title = _clip(win.get("title") or "", 520).casefold()
    for word in cfg.get("external_deny_title") or []:
        if str(word).casefold() in title:
            return {"allow": False, "why": "denied_title"}
    return {"allow": True, "why": "default_allow"}


def external_view(elements, win=None, config=None):
    """Only type, index (element n), name (40 chars) and danger. Never value, title or path."""
    cfg = config or load_config()
    els = elements if isinstance(elements, list) else []
    if not isinstance(win, dict):
        ctx = {"title": "", "exe": "", "elements": els}
    elif isinstance(win.get("elements"), list) and win["elements"]:
        ctx = win
    else:
        ctx = dict(win)
        ctx["elements"] = els
    out = []
    for i, el in enumerate(els[:300]):
        if not isinstance(el, dict):
            continue
        n = el.get("n")
        out.append({
            "type": _clip(el.get("type") or "", 8),
            "index": n if isinstance(n, int) else i,
            "name": _clean(el.get("name") or "", 40),
            "danger": bool(classify_target(el, ctx, config=cfg)["danger"]),
        })
    return out


def label_hash(s):
    """First 12 hex chars of sha1."""
    text = _clip(s if isinstance(s, str) else ("" if s is None else str(s)))
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:12]


def label_for_log(s, config=None):
    """Hash and length only by default; sanitised text only when log_labels is true."""
    cfg = config or load_config()
    text = s if isinstance(s, str) else ("" if s is None else str(s))
    text = text[:_MAX]
    rec = {"label_hash": label_hash(text), "len": len(text)}
    if cfg.get("log_labels") is True:
        rec["text"] = _clean(text, 200)
    return rec


def selftest():
    cfg = _defaults()

    def el(**kw):
        base = {
            "n": 1, "type": "B", "name": "", "value": "", "aid": "", "rid": [1],
            "rect": [0, 0, 8, 8], "src": "uia", "enabled": True, "password": False,
            "patterns": ["invoke"], "depth": 1,
        }
        base.update(kw)
        return base

    danger = el(aid="btnDelete", name="")
    win = {"title": "Document", "exe": "app.exe", "elements": [danger]}
    r = classify_target(danger, win, config=cfg)
    assert r["danger"] and r["why"] == "danger_word:delete", r

    yes, body = el(n=2, name="Yes", aid="btnYes"), el(n=3, type="T", name="Do you want to overwrite?")
    r = classify_target(yes, {"title": "Notice", "exe": "app.exe", "elements": [body, yes]}, config=cfg)
    assert r["danger"] and r["why"].startswith("confirm_body:"), r

    ok, wel = el(n=4, name="OK", aid="btnOK"), el(n=5, type="W", name="delete-list.xlsx")
    title_win = {"title": "delete-list.xlsx", "exe": "excel.exe", "elements": [wel, ok]}
    assert classify_target(ok, title_win, config=cfg)["danger"] is False
    assert classify_target(el(n=6, name="Don't Save"), title_win, config=cfg)["danger"] is False

    r = classify_keys("Enter", danger, win, config=cfg)
    assert r["danger"] and not r["blocked"] and r["why"] == "enter" and r["status"] == "NEED_CONFIRM", r
    assert classify_keys("Alt+F4", danger, win, config=cfg)["why"] == "alt+f4"
    assert classify_keys("save\ncontinue", danger, win, config=cfg)["why"] == "newline"
    safe = el(n=9, name="Name", type="E", patterns=["value"])
    safe_win = {"title": "t", "exe": "app.exe", "elements": [safe]}
    assert classify_keys("Enter", safe, safe_win, config=cfg)["danger"] is False
    assert classify_keys("a\nb", safe, safe_win, config=cfg)["danger"] is False

    term = {"title": "x", "exe": "C:/Windows/System32/cmd.exe", "elements": []}
    assert is_terminal(term) and classify_keys("a", safe, term, config=cfg)["status"] == "BLOCKED"
    claude = {"title": "Claude", "exe": "notepad.exe", "elements": []}
    assert is_terminal(claude) and classify_keys("hi", safe, claude, config=cfg)["why"] == "terminal"

    assert allow_external({"title": "b", "exe": "chrome.exe"}, [], config=cfg)["allow"] is True
    assert allow_external({"title": "b", "exe": ""}, [], config=cfg)["allow"] is False
    assert allow_external({"title": "b", "exe": "KeePass.exe"}, [], config=cfg)["allow"] is False
    assert allow_external({"title": "Gmail - Inbox", "exe": "chrome.exe"}, [], config=cfg)["allow"] is False
    assert allow_external({"title": "Online Banking", "exe": "chrome.exe"}, [], config=cfg)["allow"] is False
    custom = dict(cfg, external_deny_title=["internal-wiki"])
    assert allow_external({"title": "Internal-Wiki home", "exe": "chrome.exe"}, [], config=custom)["allow"] is False

    view = external_view([
        el(n=8, name="Account [1234567]", value="dummy-secret"),
        el(n=21, name="12345"),
        danger,
        el(n=11, type="O", name="Overwrite", src="ocr"),
        el(n=20, type="E", name="Password", value="delete123456", password=True),
    ], config=cfg)
    assert "######" in view[0]["name"] and "1234567" not in view[0]["name"] and "\u27e6" in view[0]["name"]
    assert view[1]["name"] == "12345" and "value" not in view[0] and "dummy-secret" not in str(view)
    assert view[2]["danger"] and view[2]["index"] == 1 and view[3]["danger"] and "123456" not in str(view)
    assert classify_target(view and el(src="ocr", name="OK"), safe_win, config=cfg)["why"] == "ocr_unverified"

    assert label_hash("delete") == label_hash("delete") and len(label_hash("delete")) == 12
    assert label_hash("delete") != label_hash("remove") and "text" not in label_for_log("delete", config=cfg)
    loaded = load_config(path=os.path.join(_HERE, "__no_such_policy_config__.json"))
    assert loaded["log_labels"] is False and "delete" in loaded["danger_words"]
    assert "notepad.exe" in loaded["external_ok_exe"]
    print("selftest OK")


if __name__ == "__main__":
    selftest()
