"""The smallest useful agent, to copy and change. agent.py is the full one, with exact aiming and safety checks.

    python skydive.py              in one terminal (local mode by default: no ChatGPT login needed)
    python my_agent.py             in another; then type a task into Skydive
    python my_agent.py --voice     or say it (needs stt_url and tts_url in config.json)

It asks in this terminal before every step.
"""
import io, json, sys
from skydive_sdk import Skydive, SkydiveError, UserInput, config, providers

SYSTEM = """You control a Windows PC. You see the screen and reply with one JSON object and nothing else, one of:
{"do": "click", "x": 0-1000, "y": 0-1000}   position across the picture, 0,0 is the top left
{"do": "type", "text": "..."}
{"do": "press", "keys": "ctrl+s"}
{"do": "open", "name": "Notepad"}            a program or a web address
{"do": "done", "text": "the answer or result"}"""


def step(sky, a):
    """Carry out one action. Add your own here, and a line about it in SYSTEM."""
    if a["do"] == "click":
        w, h = sky.size
        w = min(w, round(h * 16 / 9))  # the rest of the picture shows other screens
        sky.click(min(int(a["x"] * w / 1000), w - 1), min(int(a["y"] * h / 1000), h - 1))
    elif a["do"] == "type":
        sky.type(a["text"])
    elif a["do"] == "press":
        sky.press(a["keys"])
    elif a["do"] == "open":
        sky.open(a["name"])
    else:
        raise ValueError("unknown action")


def run(sky, task, cfg, allow, max_steps=20):
    result = "nothing done yet"
    for _ in range(max_steps):
        picture, png = sky.screenshot(), io.BytesIO()
        w, h = picture.size
        picture.crop((0, 0, min(w, round(h * 16 / 9)), h)).save(png, "PNG")
        text = "Task: %s\nLast step: %s" % (task, result)
        reply = providers.ask(cfg, SYSTEM, [{"role": "user", "text": text, "image": png.getvalue()}])
        try:
            a = json.JSONDecoder().raw_decode(reply[reply.index("{"):])[0]
            if a["do"] == "done":
                return a["text"]
            if not allow(a):
                return "Stopped."
            sky.screenshot()  # you may have used the keyboard to allow it
            step(sky, a)
            result = "done: %s" % json.dumps(a)
        except UserInput:
            result = "not done, the user used the PC"
        except (SkydiveError, ValueError, KeyError, TypeError) as e:
            result = "failed: %s" % e
    return "Not finished after %d steps." % max_steps


if __name__ == "__main__":
    sky, voice = Skydive(), "--voice" in sys.argv
    if voice:
        sky.voice(True)
    print("Type%s a task in Skydive." % (" or say" if voice else ""))
    while True:
        task = sky.listen()
        if task:
            print("Task:", task)
            answer = run(sky, task, config.load(), lambda a: input("%s  do it? [y/N] " % json.dumps(a)).lower() == "y")
            print(answer)
            if voice:
                sky.say(answer)
