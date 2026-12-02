# hands

A Windows CLI that lets AI coding agents (Claude Code and friends) **read windows as structure instead of screenshots**, plus a small set of **guarded input actions**.

hands reads the UI Automation (UIA) tree, terminal/editor text and, when needed, OCR, and gives the agent a compact numbered list of elements. A resident daemon remembers the previous view, so after an action the agent only sees what changed.

## Why

Screenshots are a poor interface for agents:

- **Tokens.** A numbered element list plus a diff is a fraction of an image, and it can be filtered (`--tail`, `--grep`, `--skeleton`).
- **Hidden windows work.** UIA and window text can be read from minimized windows and from other virtual desktops. No need to bring anything to the front.
- **No focus stealing.** Read commands never activate a window, move the mouse or press a key. Your own work is not interrupted.
- **Exact targets.** `click 12` presses element 12, not "the blue button near x=412,y=233".

Requires Windows 10/11 and Python 3.9+.

## Install

```powershell
git clone https://github.com/orionch/hands
cd hands
python -m pip install -r requirements.txt
python hands.py ls
```

Dependencies: `uiautomation`, `pywin32`, `psutil`, `mss`, `Pillow`, `comtypes`. OCR uses the Windows built-in OCR engine through a PowerShell worker (`ocr_worker.ps1`), so no extra Python package is needed. The OCR language follows your Windows profile languages; set `HANDS_OCR_LANG` (e.g. `en-US`) to force one.

The daemon starts automatically on first use and exits after 30 minutes of inactivity. After editing the code, end the `pythonw.exe` process that runs `daemon.py` (or wait for the idle exit) so the new code is loaded. Note that `hands.py stop` is the emergency stop, not a daemon shutdown.

Optional: `config.example.json` -> `config.json` to customise the safety word lists; `profiles/example.json` -> `profiles/<hostname>.json` for stable monitor numbers.

## Commands

Window arguments are a title fragment, an exe name, or `#hwnd`. Element targets are an element number from the last `see`, a quoted name, or `@x,y` (pixel in the last `look` image).

Read (never activate a window):

| Command | What it does |
|---|---|
| `ls` | List top-level windows. |
| `see <win> [--max N] [--skeleton] [--ocr] [--region l,t,w,h] [--root n]` | Numbered UIA elements. `--skeleton` = top two levels only (`+k` = hidden children). `--root n` = only below element n. `--ocr` adds OCR text elements. `--region` limits to a rectangle. |
| `read <win> [--tail N] [--grep REGEX] [--max-chars N]` | Text of a terminal or editor body. `--tail` last N lines, `--grep` case-insensitive filter. |
| `look <win\|n> [--width N]` | Saves a window or element image (webp) and prints its path and `WxH`. Does not bring the window forward. |
| `monitors` | Monitor geometry and DPI. |
| `wait <win> --until TEXT \| --gone TEXT [--timeout S]` | Block until text appears or disappears. |
| `status`, `stats [--days N]` | Daemon state (`hotkey=0` means the emergency-stop key is not registered), decision statistics. |

Input (guarded by the policy):

| Command | What it does |
|---|---|
| `click <target> [--win W] [--right] [--count 1-3 \| --double] [--mod ctrl,shift,alt] [--real] [--confirm]` | Press / click. |
| `hover <target>`, `scroll <target> <lines>`, `drag <from> <to>` | Pointer actions. |
| `type <n> <text> [--secret-stdin]` | Fill a field. `--secret-stdin` reads the text from stdin so it never appears in a command line or log. |
| `key <spec> --win <win>` | Send keys, e.g. `ctrl+s`. |
| `takeover on\|off` | Enable real mouse/keyboard input (see Safety). |
| `stop` | Emergency stop. Only a human can release it. |

Batches and recipes:

| Command | What it does |
|---|---|
| `do "click 3; type 4 hello"` | Run several actions in one call. |
| `rec start <app> <name>` / `rec stop` | Record a recipe. |
| `run <app> <name> --win <win>` | Replay a recipe (`recipes/<app>/<name>.json`). |
| `recipes` | List recipes. |
| `ask <win> <text>` | Pick the element matching a description. Rules first; an optional Haiku helper only when the `claude` CLI exists. Works fine without any AI (returns `AMBIGUOUS`). |

The first output line is the status: `OK`, `CHANGED`, `NOCHANGE(unclear if pressed)`, `BLOCKED <reason>`, `NEED_CONFIRM`, `AMBIGUOUS`, `BUSY`, `STOPPED`, `ERROR`. `NOCHANGE` does not mean "not pressed": look at the screen before pressing the same button again.

The core read commands (`ls`, `see`, `read`, `look`, `monitors`, `status`, `stats`, `wait`) use no AI at all.

## Safety model

- **Read commands never activate windows.** Minimized windows are read without taking focus.
- **Basic mode (default)** only does things that touch neither focus nor the cursor: all reads, invoking/filling/toggling UIA elements that support the pattern. Everything else (coordinates, right click, multi-click, modifiers, hover, scroll, drag, key, keyboard typing, elements without a pattern) returns `BLOCKED needs_takeover`.
- **Takeover mode** (`takeover on` ... `takeover off`) allows real mouse/keyboard input and takes focus. While it is on, a red always-on-top notice (`overlay.py`, never takes focus) is shown. `Ctrl+Alt+Shift+F12` ends takeover and stops everything; if the human moves the mouse or presses keys within 2 seconds, the action pauses with `BLOCKED user_active`. The cursor is restored afterwards. Real input only goes to windows on the visible desktop.
- **Dangerous labels** (delete, send, pay, format, overwrite, ...) are not pressed without `--confirm`. A dangerous element chosen by a model never accepts `--confirm`. Clicks on OCR-found elements always need confirmation.
- **Terminals are never typed into** (`BLOCKED terminal`), including the window running your agent.
- **Stop.** `stop`, or the hotkey, creates a STOP marker (`%TEMP%\hands\STOP`). Only a human releases it (hotkey again, or delete the file).
- **AI helper privacy.** Sensitive apps and windows (password managers, mail/chat clients, banking/login/sudo titles by default) are never sent to the optional helper; only element names (40 chars, long digit runs masked, password values never) are sent. Edit the lists in `config.json` (`external_deny_exe`, `external_deny_title`, `danger_words`, `generic_confirm`). See `policy.py` and `config.example.json`.

## Using it from Claude Code

Add to your `CLAUDE.md`:

```markdown
## Reading windows (hands)
To look at a window, do NOT take screenshots. Use the hands CLI:
`python <your-clone-folder>\hands.py <command>` (use the folder you cloned into)
- `ls` lists windows; `see "<title fragment>" --max 60` lists numbered UI elements;
  `read "<terminal title>" --tail 40` reads terminal text; `look` only if you truly need pixels.
- After an action, hands prints only what changed. Check the first line (OK/CHANGED/NOCHANGE/BLOCKED).
- Never use `takeover on` unless I ask. If a command returns BLOCKED needs_takeover, tell me.
- Never press anything dangerous without asking me first; do not pass --confirm on your own.
```

## State and environment

- State and logs: `%LOCALAPPDATA%\hands\` (`daemon.json`, `actions.jsonl`, `decisions.jsonl`, `tokens.jsonl`, `daemon.log`). Set `HANDS_BASE` to use another folder; the daemon's pipe and mutex names then include a hash of that folder, so several instances can coexist.
- `HANDS_CONFIG` (path to a config file), `HANDS_RECIPES` (recipes folder).
- `python hands.py --selftest` and `python <module>.py` run built-in self-tests for modules that have them (`policy.py`, `judge.py`, `haiku_client.py`, `logs.py`, ...). They do not touch the screen.
- Window capture helper for scripts: `shot.py` (`shot(hwnd, dest)`).

## License

MIT, see `LICENSE`.

---

## 한국어 요약

hands는 AI 코딩 에이전트(Claude Code 등)가 스크린샷 대신 UI Automation 트리, 터미널 텍스트, OCR로 창을 "구조"로 읽게 해 주는 Windows CLI입니다. 토큰이 적게 들고, 숨겨진 창도 읽을 수 있고, 포커스를 뺏지 않습니다. 읽기 명령(`ls`, `see`, `read`, `look`, `monitors`, `wait`)은 창을 활성화하지 않으며, 입력 명령은 정책으로 보호되고 `takeover on`일 때만 진짜 마우스/키보드를 씁니다. 설치: `pip install -r requirements.txt` 후 `python hands.py ls`. Windows 10/11, Python 3.9+.
