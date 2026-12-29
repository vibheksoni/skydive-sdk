"""Screen control with a decision model (OpenRouter's /decisions endpoint).

Such a model writes no text: it picks one of the given options. So each step is a few multiple-choice questions:
which action, which key, and for a click which of the controls Windows lists for the window in front (elements.py).
If the app lists none, it picks a cell of a numbered grid over the screenshot, then again zoomed in; that is much less
exact. Text to type is copied from the task, because the model cannot make up its own: good for clicking and filling
in, not for writing.
"""
import base64, io, json
from concurrent.futures import ThreadPoolExecutor
from . import providers

ACTIONS = {
    "click": "Click a button, link, field, tab or icon that is visible now.",
    "double_click": "Double-click, for example to open a file or folder on the desktop.",
    "right_click": "Right-click to open a context menu.",
    "type": "Type text from the task. Only when the right text field already has the cursor.",
    "press": "Press a key or shortcut, such as Enter, Tab, Escape or the Windows key.",
    "scroll_down": "What is needed is further down, outside the visible part.",
    "scroll_up": "What is needed is further up.",
    "wait": "Something is still loading.",
    "done": "The screen shows that the whole task is complete.",
}
KEYS = {"enter": "confirm, submit, open", "tab": "next field", "escape": "close a popup or menu",
        "win": "open the Start menu, to find a program", "backspace": "delete one character", "ctrl+a": "select all",
        "ctrl+c": "copy", "ctrl+v": "paste", "ctrl+s": "save", "alt+tab": "switch window", "alt+f4": "close the window",
        "down": "next item", "up": "previous item", "left": "left", "right": "right", "space": "toggle, press a button"}
GRID, ZOOM_GRID = (8, 6), (5, 5)


def decide(cfg, state, questions):
    head = {"Content-Type": "application/json", "User-Agent": "skydive-sdk", **(cfg.get("headers") or {})}
    if providers.key(cfg):
        head["Authorization"] = "Bearer " + providers.key(cfg)
    url = (cfg.get("base_url") or providers.DEFAULT_URL["decisions"]).rstrip("/") + "/decisions"
    reply = providers.post(cfg, url, head, {"model": cfg["model"], "state": state, "questions": questions,
                                            **(cfg.get("extra_body") or {})})
    try:
        answers = {q: reply["answers"][q] for q in questions}
        return {q: a["choice"] if "choice" in a else a["value"] for q, a in answers.items()}
    except (KeyError, TypeError):
        raise providers.ModelError("unexpected answer from the decision model: " + json.dumps(reply)[:300])


def picture(im):
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()}}


def with_grid(im, cols, rows):
    """A copy with numbered cells drawn on it, and the cells' boxes."""
    from PIL import ImageDraw, ImageFont
    im = im.convert("RGB")
    d, font, cells = ImageDraw.Draw(im, "RGBA"), ImageFont.load_default(15), {}
    for i in range(cols * rows):
        c, r = i % cols, i // cols
        box = (c * im.width / cols, r * im.height / rows, (c + 1) * im.width / cols, (r + 1) * im.height / rows)
        cells[str(i + 1)] = box
        d.rectangle(box, outline=(255, 0, 0, 170))
        d.rectangle((box[0], box[1], box[0] + 9 * len(str(i + 1)) + 4, box[1] + 17), fill=(255, 0, 0, 190))
        d.text((box[0] + 2, box[1]), str(i + 1), "white", font)
    return im, cells


def find(cfg, im, context, what):
    """The point to click, 0-1000: coarse grid, then a zoomed crop with a fine one."""
    left, top, right, bottom = 0, 0, im.width, im.height
    for stage, (cols, rows) in enumerate((GRID, ZOOM_GRID)):
        view = im.crop((left, top, right, bottom))
        scale = 1 if stage == 0 else 900 / view.width
        view = view.resize((round(view.width * scale), round(view.height * scale)))
        marked, cells = with_grid(view, cols, rows)
        text = context + "\n\nThe image shows %s with a numbered red grid drawn over it." % (
            "the screen" if stage == 0 else "a zoomed part of the screen")
        n = decide(cfg, [text, picture(marked)], {"cell": {
            "type": "choice", "instructions": "In which numbered cell is the center of this target: " + what,
            "criteria": dict.fromkeys(cells)}})["cell"]
        x0, y0, x1, y1 = (v / scale for v in cells[str(n)])
        x0, y0, x1, y1 = x0 + left, y0 + top, x1 + left, y1 + top
        if stage == 0:  # zoom in with a margin, targets often lie on a grid line
            mx, my = (x1 - x0) * 0.35, (y1 - y0) * 0.35
            left, top = int(max(0, x0 - mx)), int(max(0, y0 - my))
            right, bottom = int(min(im.width, x1 + mx)), int(min(im.height, y1 + my))
    return round((x0 + x1) / 2 / im.width * 1000), round((y0 + y1) / 2 / im.height * 1000)


def controls(im):
    """The clickable things in the window in front, or [] if Windows lists none."""
    try:
        from . import elements
        return elements.visible(elements.monitor_of(im))
    except Exception as e:  # the window closed meanwhile, or it does not answer
        print("no control list:", e, flush=True)
        return []


def label(c):
    return "%s %s%s%s" % (c["kind"], '"%s"' % c["name"] if c["name"] else "without a name",
                          ', contains "%s"' % c["value"] if c["value"] else ", empty" if c["kind"] == "text field" else "",
                          ", has the cursor" if c["focused"] else "")


def ask(cfg, system, messages):
    from PIL import Image
    im = Image.open(io.BytesIO(messages[-1]["image"]))
    task = messages[0]["text"].split("Task from the user: ", 1)[-1]
    done = []
    for m in messages:
        if m["role"] == "assistant":
            try:
                done += [{k: v for k, v in a.items() if k not in "xy"} for a in json.loads(m["text"])["actions"]]
            except ValueError:
                pass
    listed = controls(im)
    options = {str(i + 1): label(c) for i, c in enumerate(listed)}
    focus = next((label(c) for c in listed if c["focused"]), "unknown")
    context = "Task: %s\nActions already done, oldest first: %s\nResult of the last one: %s" % (
        task, "; ".join(json.dumps(a) for a in done[-15:]) or "none",
        messages[-1]["text"].split(". Task, as a reminder")[0] if done else "none")
    context += "\nThe cursor is in: " + focus
    fields = {"type": "extract_text", "instructions": "The exact value from the task that belongs in the field that has the cursor: " + focus}
    with ThreadPoolExecutor(2) as pool:
        text = pool.submit(lambda: decide(cfg, context, {"text": fields})["text"])  # reads text only, so asked apart
        a = decide(cfg, [context, "The image shows the screen now.", picture(im)], {
            "action": {"type": "choice", "instructions": "What is the single next action to complete the task?",
                       "criteria": ACTIONS},
            **({"target": {"type": "choice", "instructions": "If the next action is a click, which control should be clicked?",
                           "criteria": options}} if len(options) > 1 else {}),
            "key": {"type": "choice", "instructions": "If the next action is pressing a key, which one?", "criteria": KEYS}})
        kind = a["action"]
        if kind == "type":
            act = {"do": "type", "text": text.result()}
            if not act["text"]:
                act = {"do": "done", "text": "I stopped: this model can only type text that is written in the task."}
        elif kind == "press":
            act = {"do": "press", "keys": a["key"]}
        elif kind in ("scroll_down", "scroll_up"):
            act = {"do": "scroll", "x": 500, "y": 500, "notches": -5 if kind == "scroll_down" else 5}
        elif kind in ("wait", "done"):
            act = {"do": kind}
        else:
            if "target" in a:
                c = listed[int(a["target"]) - 1]
                x, y, note = c["x"], c["y"], kind + " " + label(c)
            else:
                (x, y), note = find(cfg, im, context, "the thing to click next to complete the task"), kind
            act = {"do": "click", "x": x, "y": y, "button": "right" if kind == "right_click" else "left",
                   "count": 2 if kind == "double_click" else 1}
            act["on"] = note
    return json.dumps({"note": act.get("on", kind), "actions": [act]})
