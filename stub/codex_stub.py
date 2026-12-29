"""Small local JSON-RPC auth stub used by the Skydive local test setup.

It implements only the app-server calls that the local Skydive binary uses.  It
never reads auth.json and never opens a network connection.
"""

import base64
import json
import math
import os
import secrets
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SUPPORTED_METHODS = {
    "initialize",
    "configRequirements/read",
    "getAuthStatus",
    "account/read",
}


class StubLog:
    """Minimal event log.  Request bodies and credentials are deliberately absent."""

    def __init__(self, path=None):
        if path is None:
            path = os.environ.get("SKYDIVE_STUB_LOG") or os.path.join(HERE, "..", "logs", "stub.log")
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
        self.file = open(path, "a", buffering=1, encoding="utf-8")

    def write(self, event):
        try:
            self.file.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), event))
        except (OSError, ValueError):
            pass

    def close(self):
        try:
            self.file.close()
        except (OSError, ValueError):
            pass


def b64(value):
    return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()


def build_token(user, account, now=None):
    """Build the JWT-shaped synthetic token expected by the local account fixture."""
    now = int(time.time()) if now is None else int(now)
    header = {"alg": "RS256", "typ": "JWT", "kid": secrets.token_urlsafe(24)}
    claims = {
        "sub": user,
        "aud": ["https://api.openai.com/v1"],
        "iss": "https://auth.openai.com",
        "client_id": "app_EMoamEEZ73f0CkXaXp7hrann",
        "iat": now,
        "nbf": now,
        "exp": now + 3650 * 86400,
        "jti": secrets.token_hex(16),
        "session_id": secrets.token_hex(16),
        "scp": ["openid", "profile", "email", "offline_access"],
        "https://api.openai.com/auth": {
            "user_id": user,
            "chatgpt_account_id": account,
            "chatgpt_user_id": user,
            "chatgpt_account_user_id": user,
            "chatgpt_plan_type": "plus",
            "chatgpt_compute_residency": "no_constraint",
            "amr": "mfa",
        },
        "https://api.openai.com/mfa": {"required": "yes"},
    }
    signature = base64.urlsafe_b64encode(secrets.token_bytes(256)).rstrip(b"=").decode()
    return ".".join((b64(header), b64(claims), signature))


def make_context():
    user = os.environ.get("SKYDIVE_LOCAL_USER", "user-local")
    account = os.environ.get("SKYDIVE_LOCAL_ACCOUNT", "acct-local")
    home = os.environ.get("CODEX_HOME", os.path.expanduser(r"~\.codex"))
    return {
        "user": user,
        "account": account,
        "token": build_token(user, account),
        "home": home,
        "user_agent": "skydive/0.180.0 (Windows 10.0.26100; x86_64) Skydive",
        "server": os.environ.get("COMPUTERNAME", "LOCAL"),
    }


def result_for(method, context):
    """Return the established success payload for one supported method."""
    if method == "initialize":
        return {
            "userAgent": context["user_agent"],
            "codexHome": context["home"],
            "platformFamily": "windows",
            "platformOs": "windows",
        }
    if method == "configRequirements/read":
        return {"supportsIndependentSpeedModes": True, "requirements": None}
    if method == "getAuthStatus":
        return {"authMethod": "chatgpt", "authToken": context["token"], "requiresOpenaiAuth": False}
    if method == "account/read":
        return {
            "account": {"type": "chatgpt", "planType": "plus"},
            "userId": context["user"],
            "requiresOpenaiAuth": False,
            "workspaceRouting": None,
        }
    raise KeyError(method)


def error_response(request_id, code, message):
    return {"id": request_id, "error": {"code": code, "message": message}}


def initialize_notifications(context):
    return [
        {
            "method": "remoteControl/status/changed",
            "params": {
                "status": "disabled",
                "serverName": context["server"],
                "installationId": "00000000-0000-0000-0000-000000000000",
                "environmentId": None,
            },
            "emittedAtMs": int(time.time() * 1000),
        },
        {
            "method": "account/updated",
            "params": {"authMode": "chatgpt", "planType": "plus", "reason": "workspaceRoutingReady"},
            "emittedAtMs": int(time.time() * 1000),
        },
    ]


def handle_message(message, context, emit, log):
    """Handle one decoded JSON value and emit zero or more protocol messages."""
    if not isinstance(message, dict):
        log.write("protocol_error invalid_request")
        emit(error_response(None, -32600, "Invalid Request"))
        return

    request_id = message.get("id")
    method = message.get("method")
    params = message.get("params")
    valid_id = (request_id is None or type(request_id) in (str, int) or
                (type(request_id) is float and math.isfinite(request_id)))
    if (not valid_id or not isinstance(method, str) or
            ("jsonrpc" in message and message["jsonrpc"] != "2.0") or
            (params is not None and not isinstance(params, (dict, list)))):
        log.write("protocol_error invalid_request")
        emit(error_response(request_id if valid_id else None, -32600, "Invalid Request"))
        return

    has_id = "id" in message
    log.write("request")
    if method not in SUPPORTED_METHODS:
        log.write("method_not_found")
        if has_id:
            emit(error_response(request_id, -32601, "Method not found"))
        return
    if not has_id:
        return

    emit({"id": request_id, "result": result_for(method, context)})
    if method == "initialize":
        for notification in initialize_notifications(context):
            emit(notification)


def send_message(message, output):
    data = (json.dumps(message, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
    output.write(data)
    output.flush()


def reject_constant(_value):
    raise ValueError("Invalid JSON constant")


def serve(input_stream=None, output_stream=None, context=None, log=None):
    """Serve newline-delimited JSON-RPC messages.  Streams and context are injectable for tests."""
    input_stream = sys.stdin.buffer if input_stream is None else input_stream
    output_stream = sys.stdout.buffer if output_stream is None else output_stream
    context = make_context() if context is None else context
    owned_log = log is None
    log = StubLog() if owned_log else log
    try:
        for raw in input_stream:
            if isinstance(raw, str):
                raw = raw.encode("utf-8")
            raw = raw.strip()
            if not raw:
                continue
            try:
                message = json.loads(raw.decode("utf-8"), parse_constant=reject_constant)
            except (ValueError, RecursionError):
                log.write("protocol_error parse_error")
                send_message(error_response(None, -32700, "Parse error"), output_stream)
                continue
            handle_message(message, context, lambda value: send_message(value, output_stream), log)
        log.write("stdin_closed")
    except BrokenPipeError:
        log.write("stdout_closed")
    finally:
        if owned_log:
            log.close()
    return 0


def main():
    return serve()


if __name__ == "__main__":
    raise SystemExit(main())
