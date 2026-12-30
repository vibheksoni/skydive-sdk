#!/usr/bin/env python3
"""Fake Skydive realtime server (aiortc).

skydive_sdk/server/account.py forwards the Skydive POST /realtime/sd offer body here (/offer);
this process answers with an aiortc SDP answer, then terminates the WebRTC peer
(Skydive connects its libwebrtc straight to us) and logs every SkydiveEvents/1
data channel message to webrtc.jsonl.

Every HTTP request needs the header X-Skydive-Token (see config.py). Without it any web page open in a
browser on this PC could control the mouse, because pages may send requests to 127.0.0.1.

HTTP API (127.0.0.1:47814):
  POST /offer   body = the original {"session":..,"transport":{"sdp":..}} JSON -> 201 {"session":{"id":..},"transport":{"type":"webrtc","sdp":..}}
  POST /send    body = text to send on every open data channel
  POST /commands  run computer.* commands, see run_commands
  POST /skydive body = {"voice": true} (microphone on/off), {"open": true}: passed to Skydive's settings pipe
  POST /say     body = {"text": ..}: speak on this PC; the microphone is ignored meanwhile
  POST /close   end the session
  GET  /frame   newest screen picture, JPEG, with X-Capture-Ntp-Ms
  GET  /audio?seconds=S&since=NTP_MS&wait=S  recent microphone audio as 16 kHz mono WAV, stamped in NTP ms
  GET  /events?after=N&wait=S  tasks typed into Skydive and speech heard, newer than N
  GET  /status  peers / channels / audio stats
"""
import asyncio
import io
import json
import os
import secrets
import socket
import sys
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import av
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription

from .. import config
from . import snap, speech

LOGS = os.path.join(config.ROOT, "logs")
LOG = os.path.join(LOGS, "webrtc.jsonl")
CFG = config.load()
DEBUG = bool(CFG.get("debug"))  # also log message contents: everything typed, said and clicked
TOKEN = None
PIPE_KEYS = {"open"}  # an unknown or wrong message, such as "voice", makes Skydive quit

loop = asyncio.new_event_loop()
state = {"peers": [], "channels": [], "batch": {}, "task": None, "frame": None, "bias": 0, "waiting": {}, "results": {}, "nack_at": 0,
         "audio": {"frames": 0, "peak": 0, "buffered_s": 0}, "voice": {"chunks": []}, "mute_until": 0.0, "muted_by": 0}
VOICE_KEEP_MS = 30000  # rolling microphone recording kept for GET /audio
MAX_BODY = 2 << 20     # 2 MiB cap for local HTTP bodies
events, news = [], threading.Condition()
speaking = threading.Lock()
state_lock = threading.Lock()
log_lock = threading.Lock()
cmd_lock = None


def is_open():
    with state_lock:
        return any(c.readyState == "open" for c in state["channels"])


def publish(kind, text):
    with news:
        events.append({"n": (events[-1]["n"] if events else 0) + 1, "type": kind, "text": text, "at": time.time()})
        del events[:-200]
        news.notify_all()


def log(rec):
    if not DEBUG:
        rec = {k: v for k, v in rec.items() if k not in ("data", "head", "history", "dot_id", "input")}
        if rec["ev"] in ("dc_sent", "dc_msg", "sctp_rx"):
            return
    rec["ts"] = time.strftime("%H:%M:%S")
    line = json.dumps(rec, ensure_ascii=True)
    with log_lock:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    print("[fake] " + line[:300], flush=True)


def send_event(channel, event):
    text = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
    channel.send(text)
    log({"ev": "dc_sent", "data": text[:4000]})


async def exact_time(channel, spread=6, tries=5):
    """Exact capture time of the newest frame, as Skydive knows it.

    A command is only accepted if input_video_capture_ntp_ms equals, to the millisecond, that of a picture
    Skydive sent (else "stale_context"). What we get from RTP is off by a few ms, differently for every
    frame. So offer the neighbouring values with empty sleeps; frames are ~33 ms apart, so only one matches.
    """
    for _ in range(tries):
        fr = state["frame"]
        if fr and fr["captured"]:
            done = asyncio.get_running_loop().create_future()
            for d in sorted(range(-spread, spread + 1), key=lambda d: abs(d - state["bias"])):
                cid = send_commands(channel, [{"type": "computer.sleep", "ms": 0}], fr["captured"] + d)[0]
                state["waiting"][cid] = (done, d)
            try:
                d = await asyncio.wait_for(done, 0.6)
                state["bias"] = d
                return fr["captured"] + d
            except asyncio.TimeoutError:
                pass
            finally:
                state["waiting"].clear()
        await asyncio.sleep(0.1)
    raise RuntimeError("Skydive accepts no commands right now (is someone using the PC?)")


def hear(samples):
    """One utterance to text (runs in a worker thread)."""
    t = time.time()
    try:
        text = speech.transcribe(CFG, speech.to_wav(samples))
    except Exception as e:
        log({"ev": "stt_err", "err": repr(e)[:300]})
        publish("speech_error", str(e)[:300])
        return
    log({"ev": "speech", "audio_s": round(len(samples) / speech.RATE, 2), "stt_s": round(time.time() - t, 2)})
    if text:
        publish("speech", text)


async def consume_audio(track):
    """Skydive's microphone track (Opus) -> 16 kHz mono -> utterances -> text, and a rolling recording for the SDK."""
    resampler = av.AudioResampler(format="s16", layout="mono", rate=speech.RATE)
    cut, a = speech.Utterances(), state["audio"]
    pool = asyncio.get_running_loop()
    while True:
        try:
            frame = await track.recv()
        except Exception as e:  # MediaStreamError: the track ended
            log({"ev": "track_end", "kind": "audio", "frames": a["frames"], "err": type(e).__name__})
            return
        a["frames"] += 1
        if a["frames"] == 1:
            log({"ev": "audio", "rate": frame.sample_rate, "layout": frame.layout.name})
        for f in resampler.resample(frame):
            samples = f.to_ndarray().reshape(-1)
            a["peak"] = max(int(a["peak"] * 0.95), int(abs(samples.astype("int32")).max(initial=0)))
            now = ntp_ms()
            pcm = samples.astype("<i2").tobytes()
            with state_lock:
                chunks = state["voice"]["chunks"]
                chunks.append({"t0": now - len(samples) * 1000 // speech.RATE, "t1": now, "pcm": pcm})
                while chunks and chunks[0]["t1"] < now - VOICE_KEEP_MS:
                    del chunks[0]
                a["buffered_s"] = round(sum(len(c["pcm"]) for c in chunks) / (2 * speech.RATE), 2)
            if state["muted_by"] or time.time() < state["mute_until"]:
                cut.reset()  # do not transcribe our own voice
                continue
            for u in cut.feed(samples):
                pool.run_in_executor(None, hear, u)


def voice_wav(since=None, seconds=3.0):
    """16 kHz mono WAV of the microphone chunks newer than `since` (NTP ms), or the last `seconds`; plus their times."""
    with state_lock:
        chunks = list(state["voice"]["chunks"])
    if not chunks:
        return wav_bytes(b""), 0, 0
    cut = since if since is not None else chunks[-1]["t1"] - int(seconds * 1000)
    sel = [c for c in chunks if c["t1"] > cut]
    if not sel:
        return wav_bytes(b""), 0, 0
    return wav_bytes(b"".join(c["pcm"] for c in sel)), sel[0]["t0"], sel[-1]["t1"]


def wav_bytes(pcm):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(speech.RATE)
        w.writeframes(pcm)
    return buf.getvalue()


def say(text):
    """Speak sentence by sentence; returns when finished. Raises if the speech service fails."""
    import queue
    import winsound
    ready, stop = queue.Queue(2), threading.Event()

    def _put(item):
        while not stop.is_set():
            try:
                ready.put(item, timeout=0.1)
                return
            except queue.Full:
                pass

    def make():
        try:
            for s in speech.sentences(text):
                if stop.is_set():
                    return
                _put(speech.synthesize(CFG, s))
            _put(None)
        except Exception as e:
            _put(e)
    with speaking:
        state["muted_by"] += 1
        threading.Thread(target=make, daemon=True).start()
        try:
            while (wav := ready.get()) is not None:
                if isinstance(wav, Exception):
                    raise wav
                winsound.PlaySound(wav, winsound.SND_MEMORY)
        finally:
            stop.set()
            state["muted_by"] -= 1
            state["mute_until"] = time.time() + 0.4  # echo and network delay


async def consume(track, receiver):
    """Keep only the newest screen frame, with its capture time in Skydive's NTP clock."""
    if track.kind == "audio":
        return await consume_audio(track)
    sr = {}
    if track.kind == "video":
        handle_rtcp = receiver._handle_rtcp_packet

        async def on_rtcp(packet):
            info = getattr(packet, "sender_info", None)
            if info is not None:
                sr["ntp_ms"], sr["rtp"] = info.ntp_timestamp * 1000 / (1 << 32), info.rtp_timestamp
            await handle_rtcp(packet)
        receiver._handle_rtcp_packet = on_rtcp

        async def ask_keyframe():
            """Decoding can only start at a full picture; if the first one was lost, ask for another."""
            while n == 0 and track.readyState == "live":
                await asyncio.sleep(1)
                for ssrc in list(receiver._RTCRtpReceiver__active_ssrc) if n == 0 else ():
                    log({"ev": "keyframe_request", "ssrc": ssrc})
                    await receiver._send_rtcp_pli(ssrc)
    n = 0
    asking = asyncio.ensure_future(ask_keyframe()) if track.kind == "video" else None
    while True:
        try:
            frame = await track.recv()
        except Exception as e:  # MediaStreamError: the track ended
            log({"ev": "track_end", "kind": track.kind, "frames": n, "err": type(e).__name__})
            return
        n += 1
        if track.kind != "video":
            continue
        captured = None
        # frame.pts counts from the first RTP timestamp of the track
        rtp = frame.pts + receiver._RTCRtpReceiver__timestamp_mapper._origin
        if sr:
            delta = (rtp - sr["rtp"] + (1 << 31)) % (1 << 32) - (1 << 31)
            captured = int(sr["ntp_ms"] + delta / 90)
        state["frame"] = {"frame": frame, "captured": captured, "at": ntp_ms(), "n": n}
        if n == 1 or (captured and not sr.get("logged")):
            sr["logged"] = bool(captured)
            log({"ev": "video", "n": n, "size": [frame.width, frame.height], "captured": captured,
                 "age_ms": captured and ntp_ms() - captured})


async def run_commands(channel, commands, since, timeout=8):
    """Run commands in order and return a result for each, unless the person used the PC after `since`."""
    global cmd_lock
    if cmd_lock is None:
        cmd_lock = asyncio.Lock()
    async with cmd_lock:
        refused = {"status": "skipped", "code": "user_input"}
        seen = await exact_time(channel)
        if since and state["nack_at"] > since:
            return {"results": [refused] * len(commands)}
        ids = send_commands(channel, commands, seen)
        end = time.time() + timeout
        while time.time() < end and any(c not in state["results"] for c in ids):
            await asyncio.sleep(0.01)
            if since and state["nack_at"] > since and time.time() > end - timeout + 1:
                break  # skips are only reported with the next success; the person is busy, so do not wait
        missing = refused if since and state["nack_at"] > since else {"status": "unknown", "code": "no_answer"}
        return {"results": [state["results"].pop(c, missing) for c in ids]}


def on_results(ev):
    for x in ev.get("results", []):
        cid = x.get("command_id")
        if cid in state["waiting"]:
            done, d = state["waiting"][cid]
            if done and x.get("status") == "succeeded" and not done.done():
                done.set_result(d)
        else:
            state["results"][cid] = x
    if len(state["results"]) > 1000:
        for k in list(state["results"])[:-500]:
            state["results"].pop(k, None)


def handle_event(channel, ev):
    if ev.get("type") == "computer.command.results":
        on_results(ev)
    if ev.get("type") == "computer.input.nack":
        state["nack_at"] = ntp_ms()
    if ev.get("type") == "input.text.append":
        state["task"] = ev.get("text")
        publish("task", ev.get("text") or "")
        send_event(channel, {"type": "input.accepted", "delivery": "inference_transport",
                             "client_event_id": ev.get("event_id"), "submission_id": ev.get("submission_id")})


def ntp_ms():
    return int((time.time() + 2208988800) * 1000)


def send_commands(channel, commands, seen_ms=None):
    """One computer.commands batch. batch_seq counts up by one per session, from 1.

    seen_ms is the NTP capture time of the screen frame the model looked at; Skydive skips
    commands whose frame is older than the user's last input ("stale_context").
    """
    if seen_ms is None:
        seen_ms = (state["frame"] or {}).get("captured") or 0
    seq = state["batch"].get(channel, 0) + 1
    state["batch"][channel] = seq
    ids = ["cmd_%d_%d" % (seq, i) for i in range(len(commands))]
    send_event(channel, {"type": "computer.commands", "batch_seq": seq, "updates": [
        {"op": "ready", "command_id": i, "input_video_capture_ntp_ms": seen_ms, "command": c}
        for i, c in zip(ids, commands)]})
    return ids


async def handle_offer(body):
    req = json.loads(body)
    offer_sdp = req["transport"]["sdp"]
    sess = req.get("session") or {}
    pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))  # loopback peer: no STUN, it costs 5 s
    sid = "rtc_local_%d" % int(time.time() * 1000)
    state["peers"].append(pc)
    log({"ev": "offer", "sdp_len": len(offer_sdp), "model": sess.get("model"), "type": sess.get("type"),
         "dot_id": sess.get("dot_id"), "input": sess.get("input")})

    # Skydive drops the session unless its history session and task state revision are confirmed
    created = {"id": sid}
    if isinstance(sess.get("state_snapshot"), dict):
        created["state_revision"] = sess["state_snapshot"].get("revision")
    if sess.get("history"):
        created["history"] = sess["history"]
        created["window_index"] = 0
    log({"ev": "session_offer", "keys": sorted(sess), "history": sess.get("history"),
         "state_revision": created.get("state_revision")})

    def on_dc(channel):
        with state_lock:
            state["channels"].append(channel)
        log({"ev": "dc_open", "label": getattr(channel, "label", None), "protocol": getattr(channel, "protocol", None)})

        @channel.on("message")
        def on_message(message):
            log({"ev": "dc_msg", "label": getattr(channel, "label", None),
                 "data": message if isinstance(message, str) else message.hex()})
            if isinstance(message, str):
                try:
                    handle_event(channel, json.loads(message))
                except ValueError as e:
                    log({"ev": "dc_bad_json", "err": repr(e)})

        @channel.on("open")
        def on_open():
            state["results"].clear()
            log({"ev": "dc_ready", "id": channel.id})
            send_event(channel, {"type": "session.created", "session": created})

        @channel.on("close")
        def on_close():
            log({"ev": "dc_close", "id": channel.id})
            with state_lock:
                if channel in state["channels"]:
                    state["channels"].remove(channel)
            state["batch"].pop(channel, None)
            if not is_open():
                state["frame"] = None  # never show a later session an old picture

    pc.on("datachannel", on_dc)

    @pc.on("track")
    def on_track(track):
        log({"ev": "track", "kind": track.kind})
        rx = next(t.receiver for t in pc.getTransceivers() if t.receiver.track is track)
        asyncio.ensure_future(consume(track, rx))

    async def on_state():
        sc = getattr(pc, "sctp", None)
        log({"ev": "pc_state", "state": pc.connectionState, "sctp": str(getattr(sc, "state", None)) if sc is not None else None})
        if pc.connectionState in ("closed", "failed"):
            with state_lock:
                if pc in state["peers"]:
                    state["peers"].remove(pc)

    pc.on("connectionstatechange", on_state)

    await pc.setRemoteDescription(RTCSessionDescription(sdp=offer_sdp, type="offer"))
    # SNAP: the offer carries the peer's SCTP INIT; the answer must carry ours and no INIT goes on the wire
    remote_init = snap.parse_init(offer_sdp) if pc.sctp is not None else None
    if remote_init is not None:
        snap.enable(pc.sctp, lambda: remote_init, lambda: log({"ev": "sctp_established", "via": "snap"}))
        receive = pc.sctp._receive

        async def traced(stream_id, pp_id, data):
            log({"ev": "sctp_rx", "stream": stream_id, "ppid": pp_id, "len": len(data), "head": data[:80].hex()})
            await receive(stream_id, pp_id, data)
        pc.sctp._receive = traced
    # Skydive opens its channel with negotiated=true, id=0, so no DCEP OPEN is ever sent
    on_dc(pc.createDataChannel("", negotiated=True, id=0))
    answer = await pc.createAnswer()
    await pc.setLocalDescription(answer)
    for _ in range(200):
        if pc.iceGatheringState == "complete":
            break
        await asyncio.sleep(0.05)
    sdp = pc.localDescription.sdp
    if remote_init is not None:
        sdp = snap.inject(sdp, pc.sctp)
        log({"ev": "sctp_init_injected"})
    sctp = getattr(pc, "sctp", None)
    log({"ev": "answer", "gathering": pc.iceGatheringState, "sdp_len": len(sdp), "sctp": str(getattr(sctp, "state", None)) if sctp is not None else None})
    return {"session": {"id": sid}, "transport": {"type": "webrtc", "sdp": sdp}}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def allowed(self):
        """Only programs that can read the token file; never a web page (Origin) or a rebound host name."""
        ok = (self.headers.get("Host", "") == "127.0.0.1:%d" % config.FAKE_PORT and not self.headers.get("Origin")
              and secrets.compare_digest(self.headers.get("X-Skydive-Token", "").encode(), TOKEN.encode()))
        if not ok:
            self.close_connection = True
            try:  # take a small body first: closing with unread data can reset the connection before the 403 arrives
                self.rfile.read(max(0, min(int(self.headers.get("Content-Length") or 0), 65536)))
            except (ValueError, OSError):
                pass
            self.close_connection = True
            self._json(403, {"error": "missing or wrong X-Skydive-Token"})
        return ok

    def _json(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _audio(self, url):
        """GET /audio: the recent microphone recording as WAV, stamped in NTP ms like /frame."""
        q = parse_qs(url.query)
        since = int(q["since"][0]) if "since" in q else None
        seconds = max(0.05, min(float(q.get("seconds", ["3"])[0]), VOICE_KEEP_MS / 1000))
        wait = max(0.0, min(float(q.get("wait", ["0"])[0]), 30.0))
        deadline = time.time() + wait
        while True:
            with state_lock:
                chunks = state["voice"]["chunks"]
                have_audio = bool(chunks) and (since is None or chunks[-1]["t1"] > since)
            if have_audio or time.time() >= deadline or not is_open():
                break
            time.sleep(0.02)
        if not is_open():
            return self._json(409, {"error": "no open session"})
        wav, start, end = voice_wav(since, seconds)
        self.send_response(200)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("X-Audio-Start-Ntp-Ms", str(start))
        self.send_header("X-Audio-End-Ntp-Ms", str(end))
        self.send_header("X-Frame-Ntp-Ms", str((state["frame"] or {}).get("captured") or 0))
        self.send_header("Content-Length", str(len(wav)))
        self.end_headers()
        self.wfile.write(wav)

    def do_POST(self):
        if not self.allowed():
            return
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self._json(400, {"error": "invalid Content-Length"})
        if n < 0 or n > MAX_BODY:
            return self._json(413, {"error": "request body too large"})
        body = self.rfile.read(n) if n else b""
        if self.path == "/offer":
            try:
                fut = asyncio.run_coroutine_threadsafe(handle_offer(body), loop)
                self._json(201, fut.result(timeout=30))
            except Exception as e:
                log({"ev": "offer_err", "err": repr(e)})
                self._json(500, {"error": str(e)})
        elif self.path == "/commands":  # body = [command, ...] or {"commands": [...], "seen_ms": n}
            async def run():
                with state_lock:
                    open_ch = [c for c in state["channels"] if c.readyState == "open"]
                if not open_ch:
                    return None
                b = json.loads(body)
                b = {"commands": b} if isinstance(b, list) else b
                return await run_commands(open_ch[-1], b["commands"], b.get("seen_ms"), b.get("timeout", 8))
            try:
                res = asyncio.run_coroutine_threadsafe(run(), loop).result(timeout=90)
                if res is None:
                    self._json(409, {"error": "no open session"})
                else:
                    self._json(200, res)
            except Exception as e:
                self._json(500, {"error": repr(e)})
        elif self.path == "/close":  # end every session, so Skydive notices at once
            async def close():
                with state_lock:
                    peers = list(state["peers"])
                    state["peers"].clear()
                for pc in peers:
                    await pc.close()
                return len(peers)
            closed = asyncio.run_coroutine_threadsafe(close(), loop).result(timeout=10)
            self._json(200, {"closed": closed})
        elif self.path == "/skydive":
            try:
                req = json.loads(body)
            except ValueError:
                return self._json(400, {"error": "invalid JSON"})
            if not isinstance(req, dict) or not req or not set(req) <= PIPE_KEYS or not all(isinstance(v, bool) for v in req.values()):
                return self._json(400, {"error": "allowed: %s, true or false" % sorted(PIPE_KEYS)})
            print("@skydive " + json.dumps(req), flush=True)  # skydive.py owns the pipe and reads this line
            self._json(200, {"ok": True})
        elif self.path == "/say":
            try:
                say(json.loads(body)["text"])
                self._json(200, {"ok": True})
            except Exception as e:
                self._json(500, {"error": str(e)[:300]})
        elif self.path == "/send":
            data = body.decode("utf-8")
            async def send():
                sent = 0
                for ch in state["channels"]:
                    if ch.readyState == "open":
                        ch.send(data)
                        sent += 1
                return sent
            try:
                sent = asyncio.run_coroutine_threadsafe(send(), loop).result(timeout=10)
                log({"ev": "sent", "bytes": len(data), "channels": sent})
                self._json(200, {"sent": sent})
            except Exception as e:
                self._json(500, {"error": str(e)})
        else:
            self._json(404, {})

    def do_GET(self):
        if not self.allowed():
            return
        url = urlsplit(self.path)
        if url.path == "/events":
            q = parse_qs(url.query)
            after, wait = int(q.get("after", ["0"])[0]), min(float(q.get("wait", ["0"])[0]), 60)
            with news:
                news.wait_for(lambda: events and events[-1]["n"] > after, wait)
                return self._json(200, {"last": events[-1]["n"] if events else 0,
                                        "events": [e for e in events if e["n"] > after]})
        if url.path == "/frame":  # newest screen frame as JPEG
            end = time.time() + 25  # the first picture comes a second or so after the session opens
            while not ((fr := state["frame"]) and fr["captured"]) and is_open() and time.time() < end:
                time.sleep(0.05)
            if not is_open():
                return self._json(409, {"error": "no open session"})
            if not fr:
                return self._json(504, {"error": "Skydive sends no picture of the screen"})
            buf = io.BytesIO()
            fr["frame"].to_image().save(buf, "JPEG", quality=85)
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("X-Capture-Ntp-Ms", str(fr["captured"] or 0))
            self.send_header("Content-Length", str(buf.tell()))
            self.end_headers()
            self.wfile.write(buf.getvalue())
        elif url.path == "/audio":
            self._audio(url)
        elif url.path == "/status":
            with state_lock:
                peers = len(state["peers"])
                channels = [{"label": getattr(c, "label", None), "state": c.readyState} for c in state["channels"]]
            self._json(200, {"peers": peers, "audio": state["audio"], "channels": channels})
        else:
            self._json(404, {})


class _ExclusiveHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def run_loop():
    asyncio.set_event_loop(loop)
    loop.run_forever()


if __name__ == "__main__":
    TOKEN = config.token()
    os.makedirs(LOGS, exist_ok=True)
    threading.Thread(target=run_loop, daemon=True).start()
    srv = _ExclusiveHTTPServer(("127.0.0.1", config.FAKE_PORT), H)
    print("[fake] listening on 127.0.0.1:47814", flush=True)
    srv.serve_forever()
