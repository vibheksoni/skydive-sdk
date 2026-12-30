"""Python SDK for the standalone Skydive (start it first: python skydive.py).

    from skydive_sdk import Skydive
    sky = Skydive()
    sky.start()                       # opens a session if there is none
    sky.screenshot().save("a.jpg")
    sky.click(550, 300); sky.type("hello"); sky.press("ctrl+s")

Coordinates are pixels in the screenshot. Every action is judged against the last screenshot you took:
if the person used the mouse or keyboard after it, Skydive refuses and this raises UserInput.
"""
import io, json, os, time, urllib.error, urllib.request
from PIL import Image
from . import config, desktop

KEYS = set("""backspace tab enter return shift ctrl control alt escape esc space pageup pagedown end home left up right
down delete insert capslock menu win windows right_win right_shift right_ctrl right_control right_alt equal minus
left_bracket right_bracket apostrophe semicolon backslash comma slash period grave""".split()) | {"f%d" % i for i in range(1, 13)}
BUTTONS = ("left", "right", "middle")


class SkydiveError(RuntimeError):
    pass


class NotConnected(SkydiveError):
    pass


class Refused(SkydiveError):
    """Skydive could not carry out this action (execution_failed)."""


class UserInput(SkydiveError):
    """The person used the PC after the last screenshot. Take a new screenshot, then decide again."""


_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(path, body=None, timeout=15):
    """One request to the local server; body is sent as JSON."""
    try:
        head = {"X-Skydive-Token": config.token(), "Content-Type": "application/json"}
        return _LOCAL_OPENER.open(urllib.request.Request(
            config.BASE + path, None if body is None else json.dumps(body).encode(), head), timeout=timeout)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            msg = json.loads(raw).get("error", str(e))
        except ValueError:
            msg = raw.decode("utf-8", "replace")[:300] or str(e)
        raise (NotConnected if e.code == 409 else SkydiveError)(msg)
    except OSError as e:
        raise NotConnected("Skydive's local server does not answer, start skydive.py (%s)" % e)


def _submit_task(task, wait=12.0):
    """Put a task in Skydive's composer and press Enter. Returns None when sent, or why it was not. Skydive comes to
    the foreground for a moment, because Enter only reaches it then."""
    import comtypes
    from . import desktop, elements
    import win32gui, win32process
    from comtypes.gen import UIAutomationClient as U

    box, end = None, time.time() + wait
    while time.time() < end and not box:
        box = elements._skydive_window("TaskText")
        if not box:
            desktop.press(["ctrl", "shift", "space"])  # Skydive's shortcut to show the composer
            time.sleep(0.7)
    if not box:
        return "composer did not open"
    element, hwnd = box
    comtypes.CoInitialize()
    element.GetCurrentPattern(10002).QueryInterface(U.IUIAutomationValuePattern).SetValue(task)
    sky = win32process.GetWindowThreadProcessId(hwnd)[1]
    for _ in range(15):
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
        try:
            element.SetFocus()
        except Exception:
            pass
        time.sleep(0.15)
        if win32process.GetWindowThreadProcessId(win32gui.GetForegroundWindow())[1] == sky:
            break
        time.sleep(0.4)
    if win32process.GetWindowThreadProcessId(win32gui.GetForegroundWindow())[1] != sky:
        return "Skydive is not in the foreground, Enter not sent"
    desktop.press(["enter"])
    return None


class Skydive:
    def __init__(self):
        self.seen = None   # capture time of the last screenshot
        self.size = None   # its size
        self.area = None   # the monitor in the picture
        self.heard = None  # number of the last event returned by listen()

    # --- session
    def connected(self):
        try:
            with call("status", timeout=5) as r:
                return any(c["state"] == "open" for c in json.load(r)["channels"])
        except SkydiveError:
            return False

    def start(self, task="Remote control", tries=3):
        """Open a session by submitting a task in Skydive's composer. Skydive comes to the foreground for a moment."""
        problem = "Skydive did not open a session"
        for _ in range(tries):
            if self.connected():
                return
            call("skydive", {"open": True}).close()  # the composer may still be hidden
            time.sleep(1)
            failed = _submit_task(task)
            if failed:
                problem = failed[:300]
            end = time.time() + 5  # if focus was lost before Enter, the text is only kept as a draft
            while time.time() < end:
                if self.connected():
                    time.sleep(1)
                    return
                time.sleep(0.2)
        raise NotConnected(problem)

    # --- speech (needs stt_url / tts_url in config.json)
    def voice(self, on=True):
        """Turn Skydive's microphone on or off, by pressing its own button. Turning it on opens a session if needed."""
        from . import elements
        if elements.microphone() is None:
            if not on:
                return
            call("skydive", {"open": True}).close()
        try:
            elements.press_microphone(bool(on))
        except ValueError as e:
            raise SkydiveError(str(e))

    def microphone_level(self):
        """The loudest sound heard lately, 0 to 1. If it stays at 0, Windows' default microphone is not the right one."""
        with call("status", timeout=5) as r:
            return json.load(r)["audio"]["peak"] / 32768

    def audio(self, seconds=3.0, since=None, wait=0.0):
        """What the microphone heard, as 16 kHz mono WAV bytes: the last `seconds` (at most 30), or the part after
        `since` (a capture time in NTP ms, such as self.seen). With wait > 0 it first waits up to that long for sound.
        The server keeps the last 30 seconds. Needs an open session and the microphone on (voice(True))."""
        q = "audio?seconds=%s&wait=%s" % (seconds, wait)
        if since is not None:
            q += "&since=%d" % int(since)
        with call(q, timeout=wait + 15) as r:
            return r.read()

    def events(self, wait=0.0):
        """New events since the last call: {"type": "speech" | "task" | "speech_error", "text": ...}.
        The first call starts at now, so older ones are not returned."""
        if self.heard is None:
            with call("events") as r:
                self.heard = json.load(r)["last"]
        with call("events?after=%d&wait=%s" % (self.heard, wait), timeout=wait + 15) as r:
            got = json.load(r)
        self.heard = got["last"]
        return got["events"]

    def listen(self, timeout=30.0):
        """Wait for the next thing the person says or types into Skydive. None if nothing came."""
        end = time.time() + timeout
        while (left := end - time.time()) > 0:
            got = self.events(min(left, 30))
            for e in got:
                if e["type"] == "speech_error":
                    raise SkydiveError("speech to text failed: " + e["text"])
            if got:
                return " ".join(e["text"] for e in got)

    def say(self, text):
        """Speak on this PC's speakers; returns when finished."""
        call("say", {"text": text}, 60 + len(text) / 5).close()

    # --- looking
    def screenshot(self):
        """The newest frame as a PIL image. Thumbnails of other screens may appear at the right edge."""
        with call("frame", timeout=30) as r:
            seen, image = int(r.headers["X-Capture-Ntp-Ms"]), Image.open(io.BytesIO(r.read()))
            image.load()
        self.seen, self.size = seen or None, image.size
        return image

    def frame_and_voice(self, seconds=3.0, wait=0.0):
        """The newest screenshot with the voice heard just before it: (PIL image, WAV bytes).
        The audio covers the `seconds` up to the moment of the screenshot; with wait > 0 it waits for sound first."""
        image = self.screenshot()
        since = None if self.seen is None else self.seen - int(seconds * 1000)
        return image, self.audio(seconds=seconds, since=since, wait=wait)

    def sharp(self, width=1920):
        """The same monitor, captured directly and up to `width` wide. Skydive's own picture of a 4K screen is only
        about 1100 wide, too small to read. For coordinates use screenshot(), which has another size."""
        from PIL import ImageGrab
        im = ImageGrab.grab(self.monitor(), all_screens=True).convert("RGB")
        return im if im.width <= width else im.resize((width, round(im.height * width / im.width)), Image.LANCZOS)

    # --- raw commands
    def send(self, *commands, timeout=8.0, seen_ms=None):
        """Run commands in order and return Skydive's result for each."""
        if seen_ms is None:
            if self.seen is None:
                self.screenshot()
            seen_ms = self.seen
        body = {"commands": commands, "seen_ms": seen_ms, "timeout": timeout}
        with call("commands", body, timeout + 15) as r:
            return json.load(r)["results"]

    def do(self, *commands, timeout=8.0):
        """send(), raising if any command did not succeed."""
        results = self.send(*commands, timeout=timeout)
        for c, r in zip(commands, results):
            if r["status"] != "succeeded":
                text = "%s: %s (%s)" % (c["type"], r["status"], r.get("code") or r.get("message"))
                if r.get("code") in ("stale_context", "user_input"):
                    raise UserInput(text)
                if r.get("code") == "execution_failed":
                    raise Refused(text)
                raise SkydiveError(text)
        return results

    # --- mouse
    def _at(self, x, y):
        if self.size is None:
            self.screenshot()
        if not (0 <= x < self.size[0] and 0 <= y < self.size[1]):
            raise ValueError("(%s, %s) is outside the %dx%d screenshot" % (x, y, *self.size))
        return {"type": "computer.move", "x": {"absolute": int(x)}, "y": {"absolute": int(y)}}

    @staticmethod
    def _button(b):
        if b not in BUTTONS:
            raise ValueError("button must be one of %s" % (BUTTONS,))
        return b

    def move(self, x, y):
        self.do(self._at(x, y))

    def move_by(self, dx, dy):
        """Relative move in physical desktop pixels."""
        self.do({"type": "computer.move", "x": {"relative": int(dx)}, "y": {"relative": int(dy)}})

    def click(self, x=None, y=None, button="left", count=1):
        """Click at x, y, or where the pointer is. Skydive's click itself has no position."""
        moves = [] if x is None else [self._at(x, y)]
        self.do(*moves, *[{"type": "computer.click", "button": self._button(button)}] * int(count))

    def drag(self, x1, y1, x2, y2, button="left"):
        err = None
        try:
            self.do(self._at(x1, y1), {"type": "computer.drag", "button": self._button(button)}, self._at(x2, y2))
        except Exception as e:
            err = e
            raise
        finally:
            try:
                self.release()
            except Exception:
                if err is None:
                    raise

    def scroll(self, notches, x=None, y=None, horizontal=0):
        """Positive notches scroll up, negative down; positive horizontal scrolls right."""
        moves = [] if x is None else [self._at(x, y)]
        self.do(*moves, {"type": "computer.scroll", "dy": int(notches * 120), "dx": int(horizontal * 120)})

    # --- keyboard
    @staticmethod
    def _key(k):
        name = k.lower() if len(k) > 1 else k
        if name in KEYS:
            return {"key": name}
        if len(k) == 1:
            return {"character": k}
        raise ValueError("unknown key %r; use one character or one of: %s" % (k, " ".join(sorted(KEYS))))

    def press(self, combo):
        """One key or a shortcut: "enter", "a", "ctrl+c", "ctrl+shift+escape"."""
        *mods, last = [p.strip() for p in combo.split("+")] if len(combo) > 1 else [combo]
        keys = [self._key(k) for k in (*mods, last)]
        try:
            self._press(mods, keys)
        except Refused:  # it does not take the Windows key while the Start menu is open, for example
            self._windows(lambda: desktop.press([*mods, last]))

    def _windows(self, act):
        """Do something through Windows instead of Skydive, which then counts as input made by the person."""
        act()
        time.sleep(0.2)
        self.screenshot()  # so that the actions after this one are not refused

    def _press(self, mods, keys):
        if not mods:
            self.do(dict(type="computer.press", **keys[0]))
            return
        err = None
        try:
            self.do(*[dict(type="computer.hold", **k) for k in keys[:-1]], dict(type="computer.press", **keys[-1]))
        except Exception as e:
            err = e
            raise
        finally:
            try:
                self.release()
            except Exception:
                if err is None:
                    raise

    def type(self, text):
        try:
            self.do({"type": "computer.text", "text": text}, timeout=8 + len(text) / 20)
        except Refused:
            if not desktop.in_start_menu():
                raise
            self._windows(lambda: desktop.type_text(text))

    # --- programs and windows (through Windows, not Skydive)
    def monitor(self):
        """The monitor in Skydive's picture: (left, top, right, bottom) in desktop pixels."""
        from . import elements
        if self.area is None:
            im = self.screenshot()
            self.area = elements.monitor_of(im.crop((0, 0, min(im.width, round(im.height * 16 / 9)), im.height)))
        return self.area

    def open(self, name):
        """Start a program by its Start menu name, or open a web address. Returns the full name."""
        out = []
        self._windows(lambda: out.append(desktop.launch(name, self.monitor())))
        return out[0]

    def switch(self, name):
        """Bring an open window to the front, by program name or title."""
        out = []
        self._windows(lambda: out.append(desktop.switch(name, self.monitor())))
        return out[0]

    def window_id(self, name):
        """Windows' own number for the one window that matches."""
        return desktop.find(name)[0]

    def window_ids(self):
        return {w[0] for w in desktop.windows()}

    def window(self, name):
        """(title, program, number of tabs) of the one window that matches; tabs is None if it can't be told."""
        from . import elements
        hwnd, title, program = desktop.find(name)
        try:
            tabs = sum(c["kind"] == "tab" for c in elements.controls(hwnd))
        except Exception:
            tabs = None
        return title, program, tabs

    def close_window(self, name):
        """Close one window, named by words from its title. Raises ValueError if several match or it stays open."""
        out = []
        self._windows(lambda: out.append(desktop.close_window(name)))
        return out[0]

    def _desktop(self, x, y):
        """A point of the screenshot in desktop pixels."""
        l, t, r, b = self.monitor()
        w = min(self.size[0], round(self.size[1] * 16 / 9))
        return int(l + (x + 0.5) * (r - l) / w), int(t + (y + 0.5) * (b - t) / self.size[1])

    def on_close_button(self, x, y):
        """The title of the window whose X is at this point of the screenshot, or None."""
        return desktop.on_close_button(*self._desktop(x, y))

    def is_window_at(self, name, x, y):
        """Does this point of the screenshot belong to the one window meant by `name`?"""
        return desktop.find(name)[0] == desktop.window_at(*self._desktop(x, y))

    def windows(self):
        """["program: title"] of the open windows, front first."""
        return ["%s: %s" % (w[2], w[1]) for w in desktop.windows()]

    def can_type(self):
        """(may text be typed now?, what has the cursor)"""
        from . import elements
        return elements.can_type()

    def controls(self):
        """The buttons, fields, links and tabs of the visible windows, each with "x" and "y" for click()."""
        from . import elements
        area = self.monitor()
        w, h = min(self.size[0], round(self.size[1] * 16 / 9)), self.size[1]
        return [{**c, "x": min(int(c["x"] * w / 1000), w - 1), "y": min(int(c["y"] * h / 1000), h - 1)}
                for c in elements.visible(area)]

    def release(self):
        """Let go of every held key and button."""
        r = self.send({"type": "computer.release"}, seen_ms=0)[0]
        if r["status"] != "succeeded":
            raise SkydiveError("release not confirmed, a key or button may still be held: %s" % r)

    def sleep(self, ms):
        self.do({"type": "computer.sleep", "ms": ms}, timeout=8 + ms / 1000)

    # --- drawing on top of the screen (does not touch the apps below)
    def ink(self, tool, points, **options):
        """Raw ink. tool: pen, pen2..pen7, text1, eraser...; options: color, size, speed, text, gesture."""
        self.do(dict(type="computer.ink", tool=tool, points=["%d,%d" % p for p in points], **options), timeout=15)

    def write(self, x, y, text, color=None, size=None):
        """Write a text label on the screen."""
        self._at(x, y)
        self.ink("text1", [(x, y)], text=text, **{k: v for k, v in (("color", color), ("size", size)) if v})

    def draw(self, points, color=None, size=None, tool="pen"):
        """Draw a line through the points [(x, y), ...]."""
        for p in points:
            self._at(*p)
        self.ink(tool, points, **{k: v for k, v in (("color", color), ("size", size)) if v})

    def clear_ink(self):
        self.do({"type": "computer.annotations.clear"})
