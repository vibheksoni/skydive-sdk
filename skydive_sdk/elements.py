"""The buttons, fields and links in the windows on the screen, with exact positions, read through Windows UI Automation.

Used for decision models, which choose well from a list but point badly. Apps that draw their own controls (games,
some editors) list nothing; decisions.py then falls back to a grid over the screenshot.
"""
import ctypes, time
import comtypes, comtypes.client
import win32api, win32gui
from PIL import Image, ImageChops, ImageGrab, ImageStat
from . import desktop

comtypes.client.GetModule("UIAutomationCore.dll")
from comtypes.gen import UIAutomationClient as U

TYPES = {50000: "button", 50002: "checkbox", 50003: "dropdown", 50004: "text field", 50005: "link", 50007: "list item",
         50011: "menu item", 50013: "radio button", 50015: "slider", 50016: "spinner", 50019: "tab", 50024: "tree item",
         50029: "table cell", 50030: "document", 50031: "split button"}
RECT, KIND, NAME, ENABLED, OFFSCREEN, FOCUS, VALUE = 30001, 30003, 30005, 30010, 30022, 30008, 30045
LIMIT = 200


def monitor_of(frame):
    """The monitor shown in Skydive's picture: the one that looks most like it."""
    ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))  # real pixels, on every monitor
    best = None
    small = frame.convert("RGB").resize((96, 54))
    for _, _, box in win32api.EnumDisplayMonitors():
        shot = ImageGrab.grab(box, all_screens=True).convert("RGB").resize((96, 54), Image.BILINEAR)
        diff = sum(ImageStat.Stat(ImageChops.difference(small, shot)).mean)
        if best is None or diff < best[0]:
            best = (diff, box)
    return best[1]


def controls(hwnd=None):
    """[{"kind", "name", "value", "focused", "box": (left, top, right, bottom)}] in desktop pixels, in reading order."""
    comtypes.CoInitialize()
    uia = comtypes.client.CreateObject(U.CUIAutomation, interface=U.IUIAutomation)
    cache = uia.CreateCacheRequest()
    for p in (RECT, KIND, NAME, ENABLED, OFFSCREEN, FOCUS, VALUE):
        cache.AddProperty(p)
    any_kind = None
    for k in TYPES:
        c = uia.CreatePropertyCondition(KIND, k)
        any_kind = c if any_kind is None else uia.CreateOrCondition(any_kind, c)
    found = uia.ElementFromHandle(hwnd or win32gui.GetForegroundWindow()).FindAllBuildCache(
        U.TreeScope_Descendants, any_kind, cache)
    out = []
    for i in range(found.Length):
        e = found.GetElement(i)
        r = e.CachedBoundingRectangle
        if e.CachedIsOffscreen or not e.CachedIsEnabled or r.right - r.left < 4 or r.bottom - r.top < 4:
            continue
        out.append({"kind": TYPES[e.CachedControlType], "name": (e.CachedName or "").strip()[:80],
                    "value": str(e.GetCachedPropertyValue(VALUE) or "").strip()[:80],
                    "focused": bool(e.CachedHasKeyboardFocus), "box": (r.left, r.top, r.right, r.bottom)})
        if len(out) == LIMIT:
            break
    return sorted(out, key=lambda c: (c["box"][1] // 12, c["box"][0]))


def on_top(hwnd, x, y):
    """Would a click at this desktop point reach the window? (Skydive's own overlay lets clicks through.)"""
    hit = win32gui.WindowFromPoint((x, y))
    top = win32gui.GetAncestor(hit, 2) if hit else 0  # GA_ROOT
    owner = win32gui.GetAncestor(hit, 3) if hit else 0  # GA_ROOTOWNER
    return hwnd in (top, owner) or desktop.skydive(top)


def visible(area):
    """controls() of every window that can be seen on the monitor `area`, plus "window", and "x", "y" from 0 to 1000."""
    ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    l, t, r, b = area
    out, front = [], win32gui.GetForegroundWindow()
    shown = []
    for w in desktop.windows():
        box = win32gui.GetWindowRect(w[0])
        if not win32gui.IsIconic(w[0]) and min(box[2], r) - max(box[0], l) > 40 and min(box[3], b) - max(box[1], t) > 40:
            shown.append(w)  # some programs need a second to answer, so do not ask those on other monitors
    for hwnd, title, program in sorted(shown, key=lambda w: w[0] != front)[:6]:
        try:
            found = controls(hwnd)
        except Exception:  # it closed meanwhile, or does not answer
            continue
        for c in found:
            x, y = (c["box"][0] + c["box"][2]) // 2, (c["box"][1] + c["box"][3]) // 2
            if l <= x < r and t <= y < b and on_top(hwnd, x, y):
                out.append({**c, "window": program + ": " + title, "front": hwnd == front,
                            "x": round((x - l) / (r - l) * 1000, 1), "y": round((y - t) / (b - t) * 1000, 1)})
    return out


def can_type():
    """(may text be typed now?, what has the cursor). Only False when Windows clearly says it is not a text field."""
    comtypes.CoInitialize()
    try:
        e = comtypes.client.CreateObject(U.CUIAutomation, interface=U.IUIAutomation).GetFocusedElement()
        kind, name = e.CurrentControlType, (e.CurrentName or "")[:60]
        read_only = e.GetCurrentPropertyValue(30043) and e.GetCurrentPropertyValue(30046)  # value pattern, read-only
    except Exception:
        return True, "unknown"
    what = '%s "%s"' % (TYPES.get(kind, "something"), name)
    if kind in (50000, 50002, 50005, 50013, 50015, 50019, 50031):  # button, checkbox, link, radio, slider, tab
        return False, what
    return not (kind == 50030 and read_only), what  # a web page itself: keys would trigger its shortcuts


# --- Skydive's own window
def _skydive_window(automation_id):
    """(element, window handle) for the part with this AutomationId in a visible Skydive window, or None."""
    comtypes.CoInitialize()
    uia = comtypes.client.CreateObject(U.CUIAutomation, interface=U.IUIAutomation)
    handles = []
    win32gui.EnumWindows(
        lambda h, _: handles.append(h) if win32gui.IsWindowVisible(h) and desktop.skydive(h) else None, None)
    same_id = uia.CreatePropertyCondition(30011, automation_id)  # AutomationId
    for h in handles:
        try:
            e = uia.ElementFromHandle(h).FindFirst(U.TreeScope_Descendants, same_id)
            if e:
                return e, h
        except Exception:
            continue
    return None


def _skydive_part(*ids):
    """The first of these parts of Skydive's window that is there: (id, name, element), or None."""
    for i in ids:
        found = _skydive_window(i)
        if found:
            return i, found[0].CurrentName or "", found[0]
    return None


def _invoke(element):
    element.GetCurrentPattern(10000).QueryInterface(U.IUIAutomationInvokePattern).Invoke()


def microphone():
    """Is Skydive listening? None if its microphone button is not there."""
    part = _skydive_part("Mic", "Expand")  # while it listens, the button is behind "Expand voice input"
    return None if part is None else part[0] == "Expand" or part[1].startswith("Mute")


def press_microphone(on, wait=12.0):
    end = time.time() + wait
    while time.time() < end:
        part = _skydive_part("Mic", "Expand")
        if part and (part[0] == "Expand" or part[1].startswith("Mute")) == on:
            return
        if part:
            _invoke(part[2])
        time.sleep(0.8)
    raise ValueError("Skydive's microphone did not turn %s" % ("on" if on else "off"))
