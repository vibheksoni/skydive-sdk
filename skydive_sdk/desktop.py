"""Help from Windows itself, for what Skydive refuses or does slowly: keys, starting programs, switching windows.

Skydive sometimes answers "execution_failed" to keys, mostly the Windows key and while the Start menu has the focus.
"""
import ctypes, difflib, functools, json, os, subprocess, time
from ctypes import wintypes
import win32api, win32con, win32gui, win32process

ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # real pixels, whatever the display scaling

VK = {"backspace": 8, "tab": 9, "enter": 13, "return": 13, "shift": 16, "ctrl": 17, "control": 17, "alt": 18, "menu": 18,
      "capslock": 20, "escape": 27, "esc": 27, "space": 32, "pageup": 33, "pagedown": 34, "end": 35, "home": 36,
      "left": 37, "up": 38, "right": 39, "down": 40, "insert": 45, "delete": 46, "win": 91, "windows": 91,
      "right_win": 92, "right_shift": 161, "right_ctrl": 163, "right_control": 163, "right_alt": 165,
      "semicolon": 186, "equal": 187, "comma": 188, "minus": 189, "period": 190, "slash": 191, "grave": 192,
      "left_bracket": 219, "backslash": 220, "right_bracket": 221, "apostrophe": 222,
      **{"f%d" % i: 111 + i for i in range(1, 13)}}
EXTENDED = {33, 34, 35, 36, 37, 38, 39, 40, 45, 46, 91, 92, 163, 165}


class _Key(ctypes.Structure):
    _fields_ = [("vk", wintypes.WORD), ("scan", wintypes.WORD), ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("extra", ctypes.c_size_t)]


class _Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("key", _Key), ("pad", ctypes.c_byte * 8)]


def _send(events):
    """events: [(virtual key, scan code or character, flags)]"""
    a = (_Input * len(events))(*[_Input(1, _Key(vk, scan, flags, 0, 0)) for vk, scan, flags in events])
    if ctypes.windll.user32.SendInput(len(a), a, ctypes.sizeof(_Input)) != len(a):
        raise OSError("Windows did not accept the keys (locked screen or an administrator window?)")


def codes(names):
    """Virtual key codes for the names of a shortcut, such as ["ctrl", "shift", "s"]."""
    out = []
    for n in names:
        if n.lower() in VK:
            out.append(VK[n.lower()])
            continue
        code = win32api.VkKeyScan(n) if len(n) == 1 else -1
        if code == -1:
            raise ValueError("unknown key %r" % n)
        out += [k for bit, k in ((1, 16), (2, 17), (4, 18)) if code >> 8 & bit and k not in out] + [code & 255]
    return out


def press(names):
    keys = codes(names)
    ev = lambda k, up: (k, win32api.MapVirtualKey(k, 0), (1 if k in EXTENDED else 0) | (2 if up else 0))
    _send([ev(k, False) for k in keys] + [ev(k, True) for k in reversed(keys)])


def type_text(text):
    units = text.replace("\r\n", "\n").encode("utf-16-le")
    for i in range(0, len(units), 2):
        c = int.from_bytes(units[i:i + 2], "little")
        if c == 10:
            press(["enter"])
        else:
            _send([(0, c, 4), (0, c, 6)])


def in_start_menu():
    """Does the Start menu or Windows search have the focus?"""
    return exe(win32gui.GetForegroundWindow()) in ("searchhost.exe", "startmenuexperiencehost.exe", "searchapp.exe")


def skydive(hwnd):
    """Is this a window of Skydive? (the patched build runs as Skydive.local.exe)"""
    return exe(hwnd).startswith("skydive")


def exe(hwnd):
    try:
        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        h = win32api.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        try:
            return os.path.basename(win32process.GetModuleFileNameEx(h, 0)).lower()
        finally:
            win32api.CloseHandle(h)
    except Exception:
        return ""


# --- programs and windows
@functools.lru_cache(1)
def programs():
    """{name: id} of everything in the Start menu."""
    r = subprocess.run(["powershell", "-NoProfile", "-Command", "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
                        "Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress"],
                       capture_output=True, encoding="utf-8", timeout=30, creationflags=0x08000000)
    found = json.loads(r.stdout or "[]")
    return {p["Name"]: p["AppID"] for p in (found if isinstance(found, list) else [found])}


def best(name, names):
    """The entry meant by `name`, or None."""
    low, by = name.lower().strip(), {n.lower(): n for n in names}
    if low in by:
        return by[low]
    for part in ([n for n in by if n.startswith(low)], [n for n in by if low in n]):
        if part:
            return by[min(part, key=len)]
    near = difflib.get_close_matches(low, by, 1, 0.8)
    return by[near[0]] if near else None


def windows():
    """[(hwnd, title, program)] of the open windows, front first."""
    out = []

    def each(h, _):
        cloaked = ctypes.c_int()
        ctypes.windll.dwmapi.DwmGetWindowAttribute(h, 14, ctypes.byref(cloaked), 4)
        if (win32gui.IsWindowVisible(h) and win32gui.GetWindowText(h) and not cloaked.value
                and not win32gui.GetWindowLong(h, win32con.GWL_EXSTYLE) & win32con.WS_EX_TOOLWINDOW
                and exe(h) and not skydive(h)):
            out.append((h, win32gui.GetWindowText(h), exe(h).removesuffix(".exe")))
    win32gui.EnumWindows(each, None)
    return out


def bring(hwnd, area):
    """Put a window in front, on the monitor `area`, which is the one the model sees."""
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    l, t, r, b = win32gui.GetWindowRect(hwnd)
    if area and not (area[0] <= (l + r) // 2 < area[2] and area[1] <= (t + b) // 2 < area[3]):
        full = win32gui.GetWindowPlacement(hwnd)[1] == win32con.SW_SHOWMAXIMIZED
        if full:
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        w, h = min(r - l, area[2] - area[0] - 80), min(b - t, area[3] - area[1] - 120)
        win32gui.SetWindowPos(hwnd, 0, area[0] + 40, area[1] + 40, w, h, win32con.SWP_NOZORDER)
        if full:
            win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
    for _ in range(3):
        try:
            win32gui.SetForegroundWindow(hwnd)
        except win32gui.error:
            _send([(0xE8, 0, 0), (0xE8, 0, 2)])  # an unassigned key: Windows only lets the last input's program do this
        time.sleep(0.1)
        if win32gui.GetForegroundWindow() == hwnd:
            return True
    return False


def find(name):
    """The one open window meant by `name`: words from its title and program. Never guesses between several."""
    found = windows()
    words = name.lower().split()
    hits = [w for w in found if name.lower().strip() == w[1].lower()] or [
        w for w in found if words and all(p in (w[2] + " " + w[1]).lower() for p in words)]
    if not hits:
        near = best(name, [w[2] for w in found])
        hits = [w for w in found if w[2] == near]
    if not hits:
        raise ValueError("no open window matches %r; open windows: %s" % (
            name, "; ".join("%s: %s" % (w[2], w[1][:50]) for w in found[:15])))
    if len(hits) > 1:
        raise ValueError("%d windows match %r, name one by words from its title: %s" % (
            len(hits), name, "; ".join('"%s"' % w[1][:70] for w in hits[:10])))
    return hits[0]


def switch(name, area=None):
    """Bring an open window to the front by program name or title."""
    w = find(name)
    if not bring(w[0], area):
        raise ValueError("Windows did not let %s come to the front" % w[2])
    return "%s: %s" % (w[2], w[1][:60])


def close_window(name, wait=3.0):
    """Ask one window to close, as its X does, and check that it is gone. It may still ask to save."""
    hwnd, title, _ = find(name)
    win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
    end = time.time() + wait
    while time.time() < end:
        time.sleep(0.1)
        if not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd):
            return title
    raise ValueError('"%s" is still open, it may be asking something: look at it' % title[:60])


def closes_window(names):
    """Is this shortcut one that closes a whole window or program?"""
    codes_ = {VK.get(n.lower().strip(), n.lower().strip()) for n in names}
    codes_ = {{163: 17, 161: 16, 165: 18}.get(c, c) for c in codes_}
    return codes_ in ({18, 115}, {17, 16, "w"}, {17, "q"}, {17, 16, "q"})


def window_at(x, y):
    """The window a click at this desktop point would reach, or 0."""
    hwnd = win32gui.GetAncestor(win32gui.WindowFromPoint((x, y)), 2)
    if not hwnd or skydive(hwnd):  # Skydive's overlay lets clicks through to what is below
        hwnd = next((w[0] for w in windows() if not win32gui.IsIconic(w[0]) and win32gui.PtInRect(
            win32gui.GetWindowRect(w[0]), (x, y))), 0)
    return hwnd


def on_close_button(x, y):
    """Is this desktop point on the X of a window? Then the title of that window, else None."""
    hwnd = window_at(x, y)
    if not hwnd:
        return None
    at = win32api.MAKELONG(x & 0xFFFF, y & 0xFFFF)
    try:
        hit = win32gui.SendMessageTimeout(hwnd, win32con.WM_NCHITTEST, 0, at, win32con.SMTO_ABORTIFHUNG, 500)[1]
    except win32gui.error:
        return None
    return (win32gui.GetWindowText(hwnd) or "a window") if hit == win32con.HTCLOSE else None


def launch(name, area=None, wait=6.0):
    """Start a program by its Start menu name, or open a web address. Waits until its window is there."""
    before = {w[0] for w in windows()}
    if name.lower().startswith(("https://", "http://")):
        os.startfile(name)
        target = name
    else:
        target = best(name, programs())
        if not target:
            raise ValueError("no program called %r in the Start menu" % name)
        subprocess.Popen(["explorer.exe", "shell:AppsFolder\\" + programs()[target]])
    front, end = win32gui.GetForegroundWindow(), time.time() + wait
    while time.time() < end:
        time.sleep(0.1)
        new = [w for w in windows() if w[0] not in before]
        if new:
            time.sleep(0.4)
            bring(new[0][0], area)
            return target
        now = win32gui.GetForegroundWindow()
        if now != front and now in before and time.time() > end - wait + 1.5:  # it was open already and came forward
            bring(now, area)
            return target
    return target + " (started, but no new window appeared yet)"
