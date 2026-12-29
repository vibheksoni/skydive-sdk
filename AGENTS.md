# AGENTS.md

Notes for an AI agent (or a new maintainer) picking this repo up cold. Read this before changing anything.

## What this repo is

A proof of concept that runs **Skydive**, the computer-use overlay that ships inside OpenAI's Windows ChatGPT desktop
app, against a server on the same PC. Skydive is the client layer: screen capture, the overlay, mouse clicks, typing,
dragging, drawing, the microphone track and WebRTC. OpenAI's server side is closed; what is known is the message
format it speaks (auth JSON-RPC, account HTTP endpoints, `POST /realtime/sd` WebRTC session). `skydive_sdk/server/` and `stub/`
reimplement that format locally.

- No ChatGPT login, no `auth.json`, no OpenAI `codex.exe` are used.
- The model is yours: any provider configured in `config.json`, or your own Python callable.
- SDK first. `skydive_sdk/client.py` is the API; `mcp_server.py` gives the same actions to an MCP client where the model looks
  and acts through Skydive; `agent.py` is only one example loop (`my_agent.py` the minimal one).
- Audio arrives too: the mic track is decoded to 16 kHz mono PCM and the SDK can return WAV next to the current frame.
  It is a building block, not a finished voice assistant.
- It is slower than the official product, which runs a dedicated hosted model (`sd-fast` in the offer). Here each step
  is your model doing a chat completion on a screenshot.

Never claim this is official or endorsed. Say proof of concept when explaining it.

## Repo layout

| Path | Role |
|---|---|
| `skydive.py` | Launcher: starts `skydive_sdk/server/fake.py`, starts the account server on 127.0.0.1:80, spawns `app/Skydive.local.exe` with the pipe/CODEX_* env and sends the login. `--app FOLDER` or `SKYDIVE_APP_DIR` points at the app folder. |
| `skydive_sdk/client.py` | Python SDK over the local HTTP API (`127.0.0.1:47814`, token in `.local/token`). Also `_submit_task()` (UI Automation) used by `start()`. |
| `skydive_sdk/server/fake.py` | Local realtime server: aiortc WebRTC peer, data-channel JSON protocol, video/audio in, commands out, `/frame`, `/audio`, `/events`, `/commands`, `/send`, `/say`, `/close`, `/skydive`. |
| `skydive_sdk/server/account.py` | Plain HTTP server on port 80 answering Skydive's `chatgpt.com` account calls from `skydive_sdk/server/templates/` (overridable per file from `.local/fixtures_tpl/`); forwards `/realtime/sd` to fake.py. |
| `skydive_sdk/server/templates/` | Shipped synthetic account JSON (placeholders only, no captured data): tbo_primary, accounts_check, wham_usage, statsig_bootstrap, codex_models |
| `skydive_sdk/server/snap.py` | Puts the SCTP INIT inside the SDP to skip the SCTP handshake with the loopback peer. |
| `stub/` | `codex.exe` (launcher, built from `launcher.c`) + `codex_stub.py`: answers the codex app-server JSON-RPC (initialize, configRequirements/read, getAuthStatus, account/read) with a synthetic token. |
| `agent.py` / `my_agent.py` | Example vision agent loop(s). Not required by the SDK. |
| `skydive_sdk/providers.py` / `skydive_sdk/decisions.py` | Model backends: openai-compatible, openai-responses, anthropic, gemini, decisions, `python:module:function`. |
| `skydive_sdk/desktop.py` / `skydive_sdk/elements.py` | Windows helpers: SendInput keys, windows, UI Automation, Skydive's own buttons. |
| `install_skydive.py` | Main setup: fetches `app/resources/skydive/` from OpenAI's `ChatGPT-x64.msix` by HTTP range, checks and patches it into `app/` (staged in `app.part`). `--out`, `--force`. |
| `patch_skydive.py` | Fallback: patches a same-version original `Skydive.exe` from your installed app into `Skydive.local.exe` (backup kept, sha256 checked). |
| `app/` | Patched Skydive build written by `install_skydive.py` or `patch_skydive.py`. **Not in git, gitignored.** |
| `.local/` | Per-PC: `token`, optional `fixtures_tpl/` overrides of shipped templates. **Never commit.** |
| `config.json` | Local settings (model etc.). Ignored; `config.example.json` is the template. |

## How it runs (acceptance picture)

1. `python skydive.py` starts `skydive_sdk/server/fake.py` (47814) and `skydive_sdk/server/account.py` (80), then `app/Skydive.local.exe` with
   `CODEX_HOME`, `CODEX_CLI_PATH=stub/codex.exe`, `SKYDIVE_SETTINGS_SOCKET`, `SKYDIVE_SETTINGS_TOKEN`,
   `SKYDIVE_PYTHON=<python>`, and proxy env vars stripped.
2. A named pipe `\\.\pipe\codex-skydive-<hex>`: Skydive sends its token; the launcher replies
   `{"sequence":0,"login":{"userID","accountID","sdkKey"}}`, later `{"sequence":0,"open":true,"sidebar":false}`.
3. Skydive speaks JSON-RPC to the stub, then calls the patched URLs on `127.0.0.1:80`: tbo/primary, wham/usage,
   wham/accounts/check, statsig bootstrap, codex/models. Templates fill `{{USER}}` / `{{ACCOUNT}}`; defaults
   `user-local` / `acct-local` (`SKYDIVE_LOCAL_USER`, `SKYDIVE_LOCAL_ACCOUNT`).
4. A task is submitted in the composer. Skydive POSTs its WebRTC offer to `/realtime/sd`; fake.py answers with an aiortc
   SDP answer. Data channel id 0 is negotiated; first message from fake.py is `session.created` repeating the offer's
   `history` and `state_snapshot.revision` (without it Skydive closes the session).
5. Screen video and Opus mic audio flow to fake.py. Commands go out as `computer.commands`; each carries
   `input_video_capture_ntp_ms`, which must equal a real frame's capture time to the millisecond (`exact_time()` in
   fake.py probes with empty sleep commands). Results come back as `computer.command.results`.
6. All local HTTP needs header `X-Skydive-Token` with the per-run token in `.local/token`.

Good run = `logs/run.log` shows `connected, login sent` and `[account] 200 ...`; `logs/fake.log` shows offer, answer,
`dc_ready`, `video`; SDK `sky.connected()` is True; `sky.send({"type":"computer.move", ...})` returns succeeded.

## Gotchas learned the hard way

- The process is **`Skydive.local.exe`**, not `skydive.exe`. Code that matches windows by exe must use
  `desktop.skydive(hwnd)` (name starts with `skydive`), never an exact `"skydive.exe"` compare.
- The UI is a click-through WinUI overlay on monitors with negative coordinates. Do not rely on mouse clicks to focus
  the composer: `_submit_task()` sends Ctrl+Shift+Space (Skydive's own shortcut), waits for the `TaskText` UI Automation
  element, sets it via ValuePattern, brings the window to the foreground and presses Enter with `desktop.press`.
  Opening via the pipe (`{"open": true}`) alone does not reliably expose `TaskText` to UI Automation.
- Interactive `sky.start()` needs Skydive in the foreground for a moment (Enter goes to the focused window).
- Kill stale `Skydive.local.exe` before replacing `app/Skydive.local.exe`, and make sure nothing else is listening on
  127.0.0.1:80 or 47814, or the account server silently fails.
- `stub/codex.exe` needs `SKYDIVE_PYTHON` set (an absolute path); `skydive.py` sets it. The launcher starts
  `stub/codex_stub.py` from its own folder.
- The account templates ship in `skydive_sdk/server/templates/` (five synthetic JSON files with `{{USER}}`/`{{ACCOUNT}}`
  placeholders). A file of the same name in `.local/fixtures_tpl/` overrides the shipped one. Never commit anything
  from `.local/`, and keep templates synthetic: no real ids, emails, names, tokens or captured text.
- Windows only so far. macOS is not implemented; say so and welcome pull requests for it.
- The repo has no test suite on purpose (removed). Verify by compiling, launching `skydive.py`, and running a real
  session; do not leave test scripts behind.
- Voice: `sky.voice(True)`, `sky.audio(seconds=...)`, `sky.frame_and_voice()`; `stt_url`/`tts_url` in config enable text
  events and `sky.say()`. There is no complete voice assistant here.

## Patched build (version, release, patching)

- Main setup is `python install_skydive.py`: it reads only `app/resources/skydive/` (~70 MB of 855 MB) from
  `https://persistent.oaistatic.com/codex-app-prod/releases/<version>/ChatGPT-x64.msix` over HTTP range requests with
  its own User-Agent (the plain Python one gets 403), verifies the original hash, patches, verifies the patched hash,
  and copies `app.part/` to `app/` only after everything passed. No OpenAI binaries are hosted in the repo.
- Release `v0.1.0` hosts no binaries: its notes point at `python install_skydive.py`. Do not upload OpenAI's files
  to the repo or a release.
- Built from **OpenAI.Codex 26.1218.14179.0** (ChatGPT desktop app package; Skydive.exe has no file version resource).
  - original `Skydive.exe` sha256 `ece36075547048ea3069fbbafd1dde77dcd93ccc784b2a82a493faef009f60ee`
  - patched `Skydive.local.exe` sha256 `acf0e1970001853887bd29209ddd119e6cca6f58b6ba896ea4d638b5f86f5a7a`
- Every patch is a **same-length** byte swap (strings and Swift literals are length-counted):
  1. `uiAccess="true">...</requestedExecutionLevel>` -> `uiAccess="false"/>` padded with spaces (manifest).
  2. Eight `https://chatgpt.com` literals -> `http://127.0.0.1:80`.
  3. URL builder for `/realtime/sd`: `https` -> `http`, `chatgpt.com` -> `127.0.0.1` (Swift small-string immediates).
  4. Signalling URL validator: expected scheme `https` -> `http`.
  5. Route classifier host check: `jz` after the `chatgpt.com` compare nop'ed so loopback passes.
  6. Scheme-check `jz` after comparing with `https+skydive-v1` -> six NOPs.
- `patch_skydive.py [APP_DIR] [--out DIR] [--force]` is the fallback (OpenAI removes the package, or you already have
  it installed): reproduces the same exe from the installed version, keeps `Skydive.exe.backup`, checks sha256. On
  another version it stops unless `--force`, naming the failing pattern. Verified byte-identical to the installer output.
- All sites (offsets, VA, bytes, how to find each in IDA/Ghidra/Rizin/x64dbg, how to update `SITE`/`LOCAL_SWAPS`) are in
  `EXTENDING.md` section "Patching Skydive (all sites)". Keep that section and `patch_skydive.py` in sync.

### Patching a newer version, in short

1. Get the original `Skydive.exe`: `Get-AppxPackage OpenAI.*` -> InstallLocation -> `app\resources\skydive\Skydive.exe`.
   Record its sha256 and the package version.
2. Open in a disassembler (image base `0x140000000`; in this build .text file offset = VA - `0x140000800`).
3. Find the URL builder through the `/realtime/sd` and `chatgpt.com` string immediates (`48 B9 68 74 74 70 73`,
   `48 B9 63 68 61 74 67 70 74 2E`), its callers for the validator, classifier and proxy-scheme jump; find `uiAccess="`
   and `https://chatgpt.com` as ASCII. Swift small strings: first 8 bytes in one imm64, length+0xE0 in the top byte of
   the next.
4. Update the patterns in `patch_skydive.py`, run with `--force`, verify the new hash by running a real session, update
   the hashes/version and `EXTENDING.md`.
5. If a newer Skydive calls a method the auth stub does not answer, `logs/stub.log` shows `method_not_found`; add the
   method (and its schema) to `stub/codex_stub.py`.

## What to tell a user

- Setup: `pip install -r requirements.txt`; `python install_skydive.py` (fetches and patches Skydive into `app/`);
  `copy config.example.json config.json` and set the model; `python skydive.py --open`. Nothing else: the account
  templates ship in the repo. Fallback if OpenAI removes that version: `python patch_skydive.py`.
- Windows 11 only for now; mention that macOS is not done yet and pull requests are welcome.
- Then: `python agent.py` (or `python agent.py --ask`), or MCP (`claude mcp add skydive -- python .../mcp_server.py`),
  or use `skydive_sdk.Skydive` directly.
- Point at `README.md` for the full picture and `EXTENDING.md` for building on it (providers, actions, audio loops,
  debugging, patching).
- Be straight about limits: proof of concept, not official, slower than `sd-fast`, one monitor, vision models can be
  fooled by windows covering each other, audio is frames/WAV plus optional STT/TTS, not a finished voice assistant.
- Safety: a model drives the real mouse/keyboard with no server-side safety check; `agent.py` guards are best effort.
