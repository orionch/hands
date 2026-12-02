"""hands output safety utilities.

Strings from the screen are untrusted. Pass them through clean before display.
Importing this module creates no windows, threads or files.
"""

from __future__ import annotations

__all__ = [
    "clean",
    "est_tokens",
    "element_line",
    "snapshot_text",
    "result",
    "selftest",
]

# Cap on external string processing. Separate from the returned length (maxlen).
_HARD_CAP = 100_000
_BODY_CAP = 20_000
_STATUSES = (
    "OK",
    "CHANGED",
    "NOCHANGE",
    "BLOCKED",
    "NEED_CONFIRM",
    "BUSY",
    "AMBIGUOUS",
    "STOPPED",
    "ERROR",
)
_TYPES = frozenset("BELMTCKOIW")
_PASSWORD_MASK = "•••"

# Zero-width, bidi and Unicode line breaks become spaces to prevent display injection.
_EXTRA_CONTROLS = frozenset(
    {
        0x85,
        0x2028,
        0x2029,
        0xFEFF,
        0x200B,
        0x200C,
        0x200D,
        0x2060,
        0x200E,
        0x200F,
        0x202A,
        0x202B,
        0x202C,
        0x202D,
        0x202E,
        0x2066,
        0x2067,
        0x2068,
        0x2069,
    }
)


def _is_control(ch: str) -> bool:
    o = ord(ch)
    return o < 32 or o == 127 or o in _EXTRA_CONTROLS


def _as_int(v, default: int = 0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _limit(maxlen, default: int) -> int:
    try:
        return int(maxlen)
    except (TypeError, ValueError):
        return default


def clean(s, maxlen: int = 60) -> str:
    """Control chars, newlines, tabs -> space; [] -> ⟦⟧; collapse repeated spaces; length cap.

    Length including the ellipsis `…` never exceeds maxlen. Leading and trailing spaces are stripped.
    """
    if s is None:
        return ""
    if not isinstance(s, str):
        s = str(s)
    if len(s) > _HARD_CAP:
        s = s[:_HARD_CAP]
    limit = _limit(maxlen, 60)
    if limit < 1:
        return ""
    buf: list[str] = []
    for ch in s:
        if _is_control(ch):
            buf.append(" ")
        elif ch == "[":
            buf.append("⟦")
        elif ch == "]":
            buf.append("⟧")
        else:
            buf.append(ch)
    collapsed = " ".join("".join(buf).split())
    if len(collapsed) <= limit:
        return collapsed
    if limit == 1:
        return "…"
    return collapsed[: limit - 1] + "…"


def est_tokens(text) -> int:
    """Hangul (syllables and jamo) 1 each, ASCII alphanumerics 1 per 4 chars (rounded up), other chars 1. An overestimate."""
    if text is None:
        return 0
    if not isinstance(text, str):
        text = str(text)
    extra = 0
    if len(text) > _HARD_CAP:
        extra = len(text) - _HARD_CAP
        text = text[:_HARD_CAP]
    hangul = 0
    alnum = 0
    other = 0
    for ch in text:
        o = ord(ch)
        if 0xAC00 <= o <= 0xD7A3 or 0x1100 <= o <= 0x11FF or 0x3130 <= o <= 0x318F:
            hangul += 1
        elif o < 128 and ch.isalnum():
            alnum += 1
        else:
            other += 1
    return hangul + (alnum + 3) // 4 + other + extra


def _type_char(el: dict) -> str:
    t = el.get("type")
    if isinstance(t, str) and t in _TYPES:
        return t
    return "?"


def element_line(el: dict) -> str:
    """`[<n>]<type> <name>[ =<value>]`. If password is True the value is `=•••`."""
    if not isinstance(el, dict):
        raise TypeError("element must be dict")
    n = _as_int(el.get("n"), 0)
    kind = _type_char(el)
    name = clean(el.get("name") or "", 60)
    head = f"[{n}]{kind} {name}" if name else f"[{n}]{kind}"
    # Only password == True is masked.
    if el.get("password") is True:
        return f"{head} ={_PASSWORD_MASK}"
    raw = el.get("value")
    if raw is None:
        return head
    if not isinstance(raw, str):
        raw = str(raw)
    val = clean(raw, 60)
    if not val:
        return head
    return f"{head} ={val}"


def snapshot_text(snap: dict, max_lines: int = 40) -> str:
    """First line `OK <title> #<hwnd> <shown>/<total>`, plus ` TRUNCATED` if truncated is True.

    max_lines caps element lines (header line excluded). Non-dict items are skipped.
    """
    if not isinstance(snap, dict):
        raise TypeError("snapshot must be dict")
    title = clean(snap.get("title") or "", 60)
    hwnd = _as_int(snap.get("hwnd"), 0)
    els = snap.get("elements")
    if isinstance(els, (list, tuple)):
        good = [el for el in els if isinstance(el, dict)]
    else:
        good = []
    cap = _limit(max_lines, 40)
    if cap < 0:
        cap = 0
    total = len(good)
    shown = good[:cap]
    flag = " TRUNCATED" if snap.get("truncated") is True else ""
    head = f"OK {title} #{hwnd} {len(shown)}/{total}{flag}"
    if not shown:
        return head
    body = "\n".join(element_line(el) for el in shown)
    return head + "\n" + body


def result(status: str, reason: str = "", body: str = "") -> dict:
    """Result dict. First line of text is status, or `status reason` if reason is set."""
    if status not in _STATUSES:
        label = status if isinstance(status, str) else repr(status)
        if len(label) > 40:
            label = label[:39] + "…"
        raise ValueError("bad status: " + label)
    reason_s = clean(reason, 80) if reason else ""
    if body is None:
        body_s = ""
    elif not isinstance(body, str):
        body_s = str(body)
    else:
        body_s = body
    body_s = body_s.replace("\r\n", "\n").replace("\r", "\n")
    if len(body_s) > _BODY_CAP:
        body_s = body_s[: _BODY_CAP - 1] + "…"
    text = f"{status} {reason_s}" if reason_s else status
    if body_s:
        text = text + "\n" + body_s
    return {"status": status, "reason": reason_s, "text": text}


def selftest() -> None:
    assert clean("a\nb\t[c]") == "a b ⟦c⟧"
    assert clean("hello   world") == "hello world"
    assert clean("a\x00b\x7fc") == "a b c"
    assert clean("a\u2028b") == "a b"
    assert clean("  x  ") == "x"
    assert clean("1234567890", 10) == "1234567890"
    assert clean("12345678901", 10) == "123456789…"
    assert clean("a" * 30, 4) == "aaa…"
    assert clean("z", 0) == ""
    assert clean(None) == ""
    assert "[" not in clean("[ok]") and "]" not in clean("[ok]")

    assert est_tokens("") == 0
    assert est_tokens(None) == 0
    assert est_tokens("abcd") == 1
    assert est_tokens("abcde") == 2
    assert est_tokens("\uac00\ub098") == 2
    assert est_tokens("\uac00a") == 2
    assert est_tokens(" ") == 1

    assert element_line({"n": 1, "type": "B", "name": "Save", "value": ""}) == "[1]B Save"
    assert (
        element_line({"n": 2, "type": "E", "name": "Name", "value": "Alice"})
        == "[2]E Name =Alice"
    )
    masked = element_line(
        {"n": 7, "type": "E", "name": "Password", "value": "dummy-secret", "password": True}
    )
    assert masked == "[7]E Password =•••"
    assert "secret" not in masked
    assert element_line({"n": 3, "type": "T", "name": "a[b]", "value": "x\ny"}) == "[3]T a⟦b⟧ =x y"
    assert (
        element_line({"n": 4, "type": "E", "name": "", "value": "", "password": True})
        == "[4]E =•••"
    )
    assert element_line({"n": 5, "type": "Z", "name": "q"}) == "[5]? q"

    snap = {
        "hwnd": 100,
        "title": "Notepad\n",
        "truncated": True,
        "elements": [
            {"n": 1, "type": "B", "name": "OK", "value": ""},
            {"n": 2, "type": "E", "name": "pw", "value": "x", "password": True},
            "skip-me",
        ],
    }
    lines = snapshot_text(snap).splitlines()
    assert lines[0] == "OK Notepad #100 2/2 TRUNCATED"
    assert lines[1] == "[1]B OK"
    assert lines[2] == "[2]E pw =•••"
    cut = snapshot_text(snap, max_lines=1).splitlines()
    assert cut[0] == "OK Notepad #100 1/2 TRUNCATED"
    assert len(cut) == 2
    plain = dict(snap)
    plain["truncated"] = False
    assert not snapshot_text(plain, max_lines=1).splitlines()[0].endswith("TRUNCATED")
    assert snapshot_text({"hwnd": 1, "title": "", "elements": []}) == "OK  #1 0/0"

    blocked = result("BLOCKED", "stale", "detail")
    assert blocked == {
        "status": "BLOCKED",
        "reason": "stale",
        "text": "BLOCKED stale\ndetail",
    }
    assert result("OK")["text"] == "OK"
    nochange = result("NOCHANGE", "", "NOCHANGE(unclear if pressed)")
    assert nochange["text"].splitlines()[0] == "NOCHANGE"
    try:
        result("NOPE")
    except ValueError:
        pass
    else:
        raise AssertionError("bad status must raise")

    print("selftest OK")


if __name__ == "__main__":
    selftest()
