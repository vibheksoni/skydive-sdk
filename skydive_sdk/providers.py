"""One function for every kind of model API: ask(cfg, system, messages) -> text.

api in config.json          talks to
  "openai"                  /chat/completions: OpenAI, OpenRouter, Groq, Together, Ollama, LM Studio, vLLM, llama.cpp ...
  "openai-responses"        /responses: OpenAI's newer API
  "anthropic"               /messages: Claude
  "gemini"                  :generateContent: Google Gemini
  "decisions"               /decisions: models that pick from options instead of writing text, see decisions.py
  "python:module:function"  your own code: function(cfg, system, messages) -> text

messages: [{"role": "user" | "assistant", "text": str, "image": PNG bytes (optional)}]
Models answer in plain text, so no API needs tool-calling support.
"""
import base64, importlib, json, os, time, urllib.error, urllib.parse, urllib.request

DEFAULT_URL = {"openai": "https://api.openai.com/v1", "openai-responses": "https://api.openai.com/v1",
               "anthropic": "https://api.anthropic.com/v1", "gemini": "https://generativelanguage.googleapis.com/v1beta",
               "decisions": "https://openrouter.ai/api/v1"}
KEY_ENV = {"openai": "OPENAI_API_KEY", "openai-responses": "OPENAI_API_KEY",
           "anthropic": "ANTHROPIC_API_KEY", "gemini": "GEMINI_API_KEY", "decisions": "OPENROUTER_API_KEY"}


class ModelError(RuntimeError):
    pass


def key(cfg):
    """The API key: api_key in config.json, else the environment variable named by api_key_env.
    The usual variable is only used with the provider's own address, so a key never goes to another server."""
    if cfg.get("api_key"):
        return cfg["api_key"]
    if cfg.get("api_key_env"):
        return os.environ.get(cfg["api_key_env"], "")
    return "" if cfg.get("base_url") else os.environ.get(KEY_ENV[cfg["api"]], "")


def build(cfg, system, messages):
    """(url, headers, body) for one request."""
    api = cfg["api"]
    if api not in DEFAULT_URL:
        raise ModelError('unknown api %r in config.json; use one of: %s, or "python:module:function"' % (
            api, ", ".join(DEFAULT_URL)))
    k = key(cfg)
    base = (cfg.get("base_url") or DEFAULT_URL[api]).rstrip("/")
    limit = cfg.get("max_tokens") or 8000
    b64 = lambda m: base64.b64encode(m["image"]).decode()
    if api == "openai":
        rows = [{"role": "system", "content": system}]
        for m in messages:
            rows.append({"role": m["role"], "content": m["text"] if not m.get("image") else [
                {"type": "text", "text": m["text"]},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + b64(m)}}]})
        url, body = base + "/chat/completions", {"model": cfg["model"], "messages": rows}
        body["max_completion_tokens" if "api.openai.com" in base else "max_tokens"] = limit
        head = {"Authorization": "Bearer " + k} if k else {}
    elif api == "openai-responses":
        rows = []
        for m in messages:
            kind = "output_text" if m["role"] == "assistant" else "input_text"
            part = [{"type": kind, "text": m["text"]}]
            if m.get("image"):
                part.append({"type": "input_image", "image_url": "data:image/png;base64," + b64(m)})
            rows.append({"role": m["role"], "content": part})
        url = base + "/responses"
        body = {"model": cfg["model"], "instructions": system, "input": rows, "max_output_tokens": limit, "store": False}
        head = {"Authorization": "Bearer " + k} if k else {}
    elif api == "anthropic":
        rows = [{"role": m["role"], "content": ([{"type": "image", "source": {
            "type": "base64", "media_type": "image/png", "data": b64(m)}}] if m.get("image") else [])
            + [{"type": "text", "text": m["text"]}]} for m in messages]
        url = base + "/messages"
        body = {"model": cfg["model"], "system": system, "messages": rows, "max_tokens": limit}
        head = {"x-api-key": k, "anthropic-version": "2023-06-01"}
    elif api == "gemini":
        rows = [{"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["text"]}] + (
            [{"inline_data": {"mime_type": "image/png", "data": b64(m)}}] if m.get("image") else [])} for m in messages]
        url = "%s/models/%s:generateContent" % (base, cfg["model"])
        body = {"systemInstruction": {"parts": [{"text": system}]}, "contents": rows,
                "generationConfig": {"maxOutputTokens": limit}}
        head = {"x-goog-api-key": k}
    else:
        raise ModelError('unknown api %r in config.json; use one of: %s, or "python:module:function"' % (
            api, ", ".join(DEFAULT_URL)))
    return url, {"Content-Type": "application/json", "User-Agent": "skydive-sdk", **head,
                 **(cfg.get("headers") or {})}, {**body, **(cfg.get("extra_body") or {})}


def parse(api, r):
    """The model's text. Reasoning parts are left out."""
    if api == "openai":
        text = r["choices"][0]["message"].get("content") or ""
        return text if isinstance(text, str) else "".join(p.get("text", "") for p in text)
    if api == "openai-responses":
        return "".join(p.get("text", "") for o in r["output"] if o.get("type") == "message" for p in o["content"])
    if api == "anthropic":
        return "".join(p["text"] for p in r["content"] if p.get("type") == "text")
    return "".join(p.get("text", "") for p in r["candidates"][0].get("content", {}).get("parts", []) if not p.get("thought"))


def post(cfg, url, head, body, tries=3):
    """Send JSON, get JSON. Tries again when the service is busy or unreachable."""
    if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
        raise ModelError("unsupported URL scheme for model API: %r" % (url.split(":", 1)[0],))
    data = json.dumps(body).encode()
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data, head), timeout=cfg.get("timeout") or 180) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            text = e.read().decode("utf-8", "replace")[:500]
            if e.code not in (408, 429, 500, 502, 503, 504, 529) or i == tries - 1:
                raise ModelError("the model API answered %d: %s" % (e.code, text))
            wait = e.headers.get("Retry-After", "")
            time.sleep(min(float(wait), 30) if wait.isdigit() else 2 ** i)
        except (OSError, ValueError) as e:
            if i == tries - 1:
                raise ModelError("no usable answer from %s: %s" % (url.split("?")[0], e))
            time.sleep(2 ** i)


def ask(cfg, system, messages):
    if cfg["api"].startswith("python:"):
        _, module, name = cfg["api"].split(":", 2)
        return getattr(importlib.import_module(module), name)(cfg, system, messages)
    if cfg["api"] == "decisions":
        from . import decisions
        return decisions.ask(cfg, system, messages)
    reply = post(cfg, *build(cfg, system, messages))
    try:
        return parse(cfg["api"], reply)
    except (KeyError, IndexError, TypeError):
        raise ModelError("unexpected answer from the model API: " + json.dumps(reply)[:300])
