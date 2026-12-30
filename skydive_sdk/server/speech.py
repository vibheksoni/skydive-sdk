"""Speech for the local server: find utterances in microphone audio, speech to text, text to speech.

Both services are plain HTTP and speak the OpenAI audio format (POST .../audio/transcriptions with a WAV file,
POST .../audio/speech returning WAV). Set their addresses in config.json; anything local or remote works.
"""
import io, json, re, secrets, urllib.parse, urllib.request, wave
import numpy as np

RATE = 16000
FRAME = RATE // 50  # 20 ms


class Utterances:
    """Cuts a stream of 16 kHz mono int16 samples into spoken utterances, by loudness against the room's noise."""

    def __init__(self, silence=0.7, shortest=0.25, longest=30.0, preroll=0.3, floor=120.0):
        self.end, self.min, self.max, self.pre = (int(s * 50) for s in (silence, shortest, longest, preroll))
        self.floor, self.noise = floor, floor
        self.reset()

    def reset(self):
        self.rest, self.frames, self.loud, self.quiet, self.active = np.zeros(0, np.int16), [], 0, 0, False

    def feed(self, samples):
        """Returns the utterances that ended in these samples."""
        out, data = [], np.concatenate([self.rest, samples])
        n = len(data) // FRAME
        self.rest = data[n * FRAME:]
        for f in data[:n * FRAME].reshape(n, FRAME):
            level = float(np.sqrt(np.mean(f.astype(np.float32) ** 2)))
            loud = level > max(self.floor, self.noise * 3)
            if not self.active:
                self.noise = min(max(self.noise * 0.98 + level * 0.02, 20.0), 2000.0) if not loud else self.noise * 1.005
            self.frames.append(f)
            self.quiet = 0 if loud else self.quiet + 1
            self.loud += loud
            if not self.active:
                self.frames = self.frames[-self.pre:]
                self.loud = self.loud if self.quiet < 5 else 0
                self.active = self.loud >= 3
            elif self.quiet >= self.end or len(self.frames) >= self.max:
                if self.loud >= self.min:
                    out.append(np.concatenate(self.frames))
                self.frames, self.loud, self.quiet, self.active = [], 0, 0, False
        return out


def to_wav(samples, rate=RATE):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes(samples.astype("<i2").tobytes())
    return buf.getvalue()


def _post(cfg, url, body, kind):
    if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
        raise ValueError("unsupported URL scheme for speech API: %r" % (url.split(":", 1)[0],))
    head = {"Content-Type": kind}
    if cfg.get("speech_api_key"):
        head["Authorization"] = "Bearer " + cfg["speech_api_key"]
    with urllib.request.urlopen(urllib.request.Request(url, body, head), timeout=120) as r:
        return r.read()


def transcribe(cfg, wav):
    if not cfg.get("stt_url"):
        raise RuntimeError("set stt_url in config.json to use speech input")
    mark = secrets.token_hex(16)
    part = lambda head, data: b"--%s\r\nContent-Disposition: form-data; %s\r\n\r\n%s\r\n" % (mark.encode(), head, data)
    body = (part(b'name="model"', cfg["stt_model"].encode()) + part(b'name="response_format"', b"json")
            + part(b'name="file"; filename="speech.wav"\r\nContent-Type: audio/wav', wav) + b"--%s--\r\n" % mark.encode())
    return json.loads(_post(cfg, cfg["stt_url"], body, "multipart/form-data; boundary=" + mark))["text"].strip()


def synthesize(cfg, text):
    if not cfg.get("tts_url"):
        raise RuntimeError("set tts_url in config.json to use spoken replies")
    body = {"model": cfg["tts_model"], "voice": cfg["tts_voice"], "input": text, "response_format": "wav"}
    return _post(cfg, cfg["tts_url"], json.dumps(body).encode(), "application/json")


def sentences(text):
    """Pieces to speak one by one, so that the first is heard early. Short ones are joined."""
    out = []
    for s in re.split(r"(?<=[.!?])\s+", text.strip()):
        if out and len(out[-1]) < 40:
            out[-1] += " " + s
        elif s:
            out.append(s)
    return out
