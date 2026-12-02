# shot.py - one-line window capture helper for scripts.
# Calls `hands look` at original size (up to 4096 wide) and moves the saved webp to dest.
#   import sys; sys.path.insert(0, "/path/to/hands"); from shot import shot
#   shot(hwnd, "out/a.webp")   -> destination path, or None on failure
# CLI: python shot.py <hwnd> [dest]
import os
import shutil
import subprocess
import sys

PY = sys.executable
HANDS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hands.py")


def shot(hwnd, dest=None, width=4096, timeout=60):
    try:
        r = subprocess.run([PY, "-X", "utf8", HANDS, "look", "#%d" % int(hwnd), "--width", str(int(width))],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    lines = (r.stdout or "").splitlines()
    if not lines or lines[0].strip() != "OK":
        return None
    path = None
    for ln in lines[1:]:
        cand = ln.strip().rsplit(" ", 1)[0] if " " in ln.strip() else ln.strip()
        if cand.lower().endswith(".webp") and os.path.isfile(cand):
            path = cand
            break
    if not path:
        return None
    if not dest:
        return path
    os.makedirs(os.path.dirname(os.path.abspath(dest)) or ".", exist_ok=True)
    shutil.move(path, dest)
    return dest


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("usage: shot.py <hwnd> [dest]")
        sys.exit(2)
    out = shot(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
    print(out or "ERROR")
    sys.exit(0 if out else 1)
