"""Takeover-mode notice window. Always shown at top center of the screen without taking focus (clicks pass through).

Run: pythonw overlay.py <daemon pid> <on-marker file>
Closes itself when the daemon exits or the marker file disappears.
"""
import os
import sys
import threading
import time

import win32api
import win32con
import win32gui

TEXT = "hands takeover mode - Claude is using the mouse and keyboard\nPress Ctrl+Alt+Shift+F12 to stop immediately"
CLS = "HandsTakeover"
W, H = 520, 58


def _alive(pid):
    try:
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        return code.value == 259  # STILL_ACTIVE
    except Exception:
        return False


def main():
    pid, flag = int(sys.argv[1]), sys.argv[2]

    def proc(h, m, w, l):
        if m == win32con.WM_PAINT:
            hdc, ps = win32gui.BeginPaint(h)
            rc = win32gui.GetClientRect(h)
            win32gui.FillRect(hdc, rc, win32gui.CreateSolidBrush(win32api.RGB(150, 20, 20)))
            win32gui.SetTextColor(hdc, win32api.RGB(255, 255, 255))
            win32gui.SetBkMode(hdc, win32con.TRANSPARENT)
            win32gui.DrawText(hdc, TEXT, -1, rc, win32con.DT_CENTER | win32con.DT_VCENTER | win32con.DT_WORDBREAK)
            win32gui.EndPaint(h, ps)
            return 0
        if m == win32con.WM_MOUSEACTIVATE:
            return 3  # MA_NOACTIVATE
        if m == win32con.WM_DESTROY:
            win32gui.PostQuitMessage(0)
            return 0
        return win32gui.DefWindowProc(h, m, w, l)

    wc = win32gui.WNDCLASS()
    wc.lpfnWndProc, wc.lpszClassName = proc, CLS
    wc.hInstance = win32api.GetModuleHandle(None)
    win32gui.RegisterClass(wc)
    sw = win32api.GetSystemMetrics(0)
    ex = (win32con.WS_EX_NOACTIVATE | win32con.WS_EX_TOPMOST | win32con.WS_EX_TOOLWINDOW
          | win32con.WS_EX_LAYERED | win32con.WS_EX_TRANSPARENT)
    h = win32gui.CreateWindowEx(ex, CLS, "hands takeover mode", win32con.WS_POPUP, (sw - W) // 2, 0, W, H,
                                0, 0, wc.hInstance, None)
    win32gui.SetLayeredWindowAttributes(h, 0, 225, win32con.LWA_ALPHA)
    win32gui.ShowWindow(h, 4)  # SW_SHOWNOACTIVATE

    def watch():
        while _alive(pid) and os.path.exists(flag):
            try:  # Occasionally raise again so other topmost windows do not bury it (without activating)
                win32gui.SetWindowPos(h, win32con.HWND_TOPMOST, 0, 0, 0, 0,
                                      win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE)
            except Exception:
                pass
            time.sleep(1.0)
        win32gui.PostMessage(h, win32con.WM_CLOSE, 0, 0)

    threading.Thread(target=watch, daemon=True).start()
    win32gui.PumpMessages()


if __name__ == "__main__":
    main()
