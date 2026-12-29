# Building on it

This is a proof of concept. The client layer is the real Skydive program (screen, input, audio); the server side, the
auth stub and the protocol glue are small and separate on purpose so you can take what you need. Start
`python skydive.py` first, without `--agent`, if your own code should do the driving.

| You want to | Look at |
|---|---|
| script the screen yourself | `skydive_sdk/client.py` |
| let a model drive through tools | `mcp_server.py` |
| start your own agent from something small | `my_agent.py`, `agent.py` |
| give the model your own API or function | `skydive_sdk/providers.py`, `config.json` |
| change what the agent may do | `agent.py` (`SYSTEM`, `act_*`, guards) |
| read the microphone audio | `sky.audio()`, `sky.frame_and_voice()`, `skydive_sdk/server/fake.py` `/audio` |
| use another speech service | `stt_url` / `tts_url`, `skydive_sdk/server/speech.py` |
| try untried commands | `sky.send(...)`, `skydive_sdk/server/fake.py` |

## SDK in a script (no model, no agent loop)

```python
import math
from skydive_sdk import Skydive

sky = Skydive()
sky.start()
sky.open("Notepad")
sky.type("Written by a script.")
sky.screenshot()
sky.draw([(round(500 + 80 * math.cos(a / 10)), round(300 + 80 * math.sin(a / 10))) for a in range(64)], color="red")
```

`sky.do(...)` raises on a refused or failed command; `sky.send(...)` returns the result per command. Handle `UserInput`:
the person touched the mouse or keyboard after your last screenshot, so take a new one and decide again. The SDK is the
protocol, every action is one method or one raw `computer.*` command.

## Let the model drive over MCP

`mcp_server.py` exposes screenshot, click, move, drag, scroll, type, press, open, switch, close_window, controls, draw,
clear, microphone, listen and say as MCP tools. The MCP client's model then runs the loop itself: it calls `screenshot`,
picks a tool with coordinates from that picture, sees the next screenshot. Nothing else is needed on our side: Skydive is
the input layer, the local server is the transport.

```powershell
claude mcp add skydive -- python C:\path\to\skydive-sdk\mcp_server.py
```

Add a tool of your own with the `@tool` decorator in `mcp_server.py`. Raise `SkydiveError` or `ValueError` for a clear
message in the client.

## Screen plus voice in your own loop

The microphone arrives as a 16 kHz mono track and the server keeps a rolling 30 seconds. You can pull WAV next to a
frame and give both to any model that accepts audio, or keep using text STT:

```python
from skydive_sdk import Skydive

sky = Skydive()
sky.start()
sky.voice(True)
while True:
    image, wav = sky.frame_and_voice(3)   # newest screenshot + the voice just before it
    # send image and wav to your model, get an action, then:
    sky.click(500, 400)
    text = sky.listen(20)                 # or use text events when stt_url is set
```

`sky.audio(seconds=5, since=None, wait=0.0)` returns WAV bytes; `sky.events()` returns `speech` text events when
`stt_url` is configured, `sky.say(text)` speaks through `tts_url`. This repo does not implement a voice assistant;
`agent.py --voice` is the small demo loop on top of these pieces.

## Your own model

If your model has an OpenAI-like, Anthropic or Gemini HTTP API, only `config.json` changes. For anything else write one
function:

```python
# mymodel.py, next to agent.py
def ask(config, system, messages):
    """messages: [{"role": "user" or "assistant", "text": "...", "image": PNG bytes or missing}]. Return text."""
    return my_model(system, messages)
```

Set `"api": "python:mymodel:ask"`. The reply must be a JSON object with `note` and `actions`; `SYSTEM` in `agent.py`
describes the format. The same function is called for the close-up aiming passes with a short prompt that expects
`{"seen": true, "x": .., "y": ..}`.

## Changing the example agent

`Agent` in `agent.py`:

- `Agent(sky=..., voice=False, confirm=..., on_step=..., **settings)` - `confirm(note, actions) -> bool` is asked before
  each step, `on_step(note, actions, results)` after it.
- `run(task)` does one task and returns `{"ok", "text", "steps"}`.
- Each action kind has its own method (`act_click`, `act_press`, `act_type`, `act_open`, ...). Add a key to the handler
  table in `act()`, a method, and a line in `SYSTEM`; then `mcp_server.py`/SDK if you want the same outside the agent.
- `act_press` and `close_tab`/`close_window` show the safety guards: ask before things that cannot be undone, never let
  the model close windows/tabs blindly.

Strategy hints live in the prompts (`SYSTEM`, `FIRST`, `DUPLICATES`, `CHECK`, `AIM`). Keep them in sync with your
handler.

## Watching and debugging

- `logs/run.log` - launcher: pipe status, account requests, session events
- `logs/fake.log` - realtime server: offer, answer, data channel, video and audio events, session close
- `logs/webrtc.jsonl` - raw event log; with `"debug": true` in `config.json` it keeps the data-channel messages too
- `logs/stub.log` - JSON-RPC method names the auth stub answered (never tokens); `method_not_found` tells you a newer
  Skydive asked for something new
- `skydive.py --open` opens the composer; in `skydive_sdk`, `start()` opens it and submits a task for you

`config.json` keys worth knowing: `api`, `base_url`, `model`, `api_key_env`, `coordinates` (`auto`/`1000`/`pixels`),
`picture_width`, `controls`, `max_steps`, `instructions`, `stt_url`, `tts_url`, `debug`, `extra_body`, `headers`.

## Patching Skydive (all sites)

`patch_skydive.py` does all of this in one go for the known build (OpenAI.Codex **26.1218.14179.0**):

```
original Skydive.exe    ece36075547048ea3069fbbafd1dde77dcd93ccc784b2a82a493faef009f60ee
patched Skydive.local   acf0e1970001853887bd29209ddd119e6cca6f58b6ba896ea4d638b5f86f5a7a
```

```
python patch_skydive.py [APP_DIR] [--out DIR] [--force]
```

It reads the original `Skydive.exe` from the installed ChatGPT app (`Get-AppxPackage OpenAI.*` -> InstallLocation ->
`app\resources\skydive`) or from `APP_DIR`, keeps a copy as `Skydive.exe.backup` in the output folder, and writes
`Skydive.local.exe`. Nothing in the original file is changed. On another version it stops unless `--force` is given;
then it reports which pattern was not found exactly once.

### Every patch site (this build)

Code addresses are VAs (image base `0x140000000`); for .text, file offset = VA - `0x140000800`.

| # | Where | Original bytes | Patched bytes | What it does / how to find it |
|---|---|---|---|---|
| 1 | `.text` 0x85350a (VA 0x140853d0a) | `0F 84 17 01 00 00` | `90 90 90 90 90 90` | `jz` after the scheme compare in the function that decides if the `/realtime/sd` request may use the proxy. Context: `40 F6 C5 01` then the jump, then `48 89 F9 FF 15`. Pattern `SITE` in `patch_skydive.py`. |
| 2 | `.rdata` 0xd28eed | ASCII `uiAccess="true"></requestedExecutionLevel>` (42 bytes) | `uiAccess="false"/>` padded with spaces to 42 | The manifest request for UIAccess, which an unsigned copy may not ask for. Search the ASCII `uiAccess="`. Keep the length. |
| 3 | `.rdata` 0xa7f5d0, 0xa81f90, 0xa82170, 0xa82450, 0xa82480, 0xa824c0, 0xa83b40, 0xab4110 | ASCII `https://chatgpt.com` (19 bytes, 8 places) | `http://127.0.0.1:80` | Account endpoint URLs. Search the ASCII string; the patched string must be 19 bytes. Do not touch the `https+skydive-v1://chatgpt.com/realtime/sd` route literals. |
| 4 | `.text` 0x8aa46e (VA 0x1408aac6e) | `48 B9 68 74 74 70 73 00 00 00` `48 BA 00 00 00 00 00 00 00 E5` | same with `http\0\0\0\0` and flags `E4` | URL builder for the `/realtime/sd` route (sets URLComponents scheme, port, host, path, `dcid=0`): scheme `https` -> `http`. Small Swift strings: first 8 bytes as imm64, length+`0xE0` in the top byte of the second imm64. |
| 5 | `.text` 0x8aa49a (VA 0x1408aac9a) | `48 B9 63 68 61 74 67 70 74 2E` `48 BA 63 6F 6D 00 00 00 00 EB` | `48 B9 31 32 37 2E 30 2E 30 2E` `48 BA 31 00 00 00 00 00 00 E9` | Same builder, host `chatgpt.com` -> `127.0.0.1`. Right after the scheme and port setters. |
| 6 | `.text` 0x8aa8c5 (VA 0x1408ab0c5) | `49 B8 00 00 00 00 00 00 00 E5` `48 B9 68 74 74 70 73 00 00 00` | same with flags `E4` and `http\0\0\0\0` | The check that accepts a signaling URL: expects the input URL scheme to be `https` before round-tripping through `https+skydive-v1`. It must accept `http` now. |
| 7 | `.text` 0x8aa29d (VA 0x1408aaa9d) | `40 F6 C7 01` `0F 84 19 01 00 00` | `40 F6 C7 01` `90 90 90 90 90 90` | In the route classifier, right after the host compare with `chatgpt.com` (`0x2E74706774616863` / `0xEB000000006D6F63`) the `jz` rejects unknown hosts. Nop'ed, the loopback host passes; scheme, port and path checks stay. |

All swaps keep the byte length. `patch_skydive.py --force` applies them in this order and checks each pattern occurs
exactly once.

### Finding the sites on a newer or older version

1. Pull the original exe out of the installed app: `Get-AppxPackage OpenAI.*` -> InstallLocation ->
   `app\resources\skydive\Skydive.exe`. Record its sha256; different from the one above means a different build.
2. Open it in IDA, Ghidra, Rizin or x64dbg (image base `0x140000000`). The binary is Swift; the strings and small-string
   immediates are visible in the code.
3. Start from the strings: `https+skydive-v1://chatgpt.com/realtime/sd`, `https://chatgpt.com`, `/realtime/sd`, and
   `uiAccess="` for the manifest. The URL builder that sets scheme `https`, host `chatgpt.com` and path `/realtime/sd`
   is the one holding the `48 B9 68 74 74 70 73` / `48 B9 63 68 61 74 67 70 74 2E` immediates (sites 4, 5).
4. Its callers give the rest: the function that compares the URL scheme against `https` before a
   `https+skydive-v1` round trip holds site 6; the classifier that lowercases host and path and compares `chatgpt.com`
   holds site 7; the proxy-eligibility check with the `test bpl,1; jz` right after the scheme check holds site 1.
5. Update `SITE` / `LOCAL_SWAPS` in `patch_skydive.py` (same-length replacements only), run with `--force`, and check
   the new sha256 after testing a real session.

If `logs/stub.log` shows `method_not_found`, a newer Skydive asked the auth stub for a method it does not know yet: add it
to `stub/codex_stub.py`.


## Ideas

- a tutor that draws on top of any program and explains it by voice
- a tester that clicks through your own app after every build
- form filling from a file, with a question before anything is sent
- a benchmark run with your own model in the loop
- record what you do once and replay it with vision, so it survives moved windows
