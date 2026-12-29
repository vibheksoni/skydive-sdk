"""Settings, the per-start API token and the account fixture table, shared by the launcher and the local servers.

Copy config.example.json to config.json to change a setting. config.json and .local/ are never committed.
"""
import json
import os
import secrets

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCAL = os.path.join(ROOT, ".local")          # per-PC token and optional template overrides: never committed
TOKEN_FILE = os.path.join(LOCAL, "token")
TEMPLATES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "server", "templates")  # shipped defaults
FIXTURES_DIR = os.path.join(LOCAL, "fixtures_tpl")   # optional overrides: a file here wins over the shipped one

# The account endpoints Skydive reads at startup and the JSON template each one is answered with.
FIXTURE_FILES = {
    "/backend-api/tbo/primary": "tbo_primary.json",
    "/backend-api/wham/accounts/check": "accounts_check.json",
    "/backend-api/wham/usage": "wham_usage.json",
    "/backend-api/wham/statsig/bootstrap": "statsig_bootstrap.json",
    "/backend-api/codex/models": "codex_models.json",
}

FAKE_PORT = 47814
BASE = "http://127.0.0.1:%d/" % FAKE_PORT


def template_path(name):
    """Shipped template, or this PC's override in .local/fixtures_tpl when present."""
    local = os.path.join(FIXTURES_DIR, name)
    return local if os.path.exists(local) else os.path.join(TEMPLATES_DIR, name)


def load():
    """config.example.json overlaid with config.json, if present."""
    out = {}
    for name in ("config.example.json", "config.json"):
        path = os.path.join(ROOT, name)
        if os.path.exists(path):
            with open(path, encoding="utf-8-sig") as f:
                out.update(json.load(f))
    return out


def new_token():
    """Make the random token every local HTTP call must carry for this run."""
    os.makedirs(LOCAL, exist_ok=True)
    with open(TOKEN_FILE, "w") as f:
        f.write(secrets.token_hex(32))


def token():
    with open(TOKEN_FILE) as f:
        return f.read().strip()
