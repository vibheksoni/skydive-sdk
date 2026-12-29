"""Patch a Skydive.exe from the ChatGPT desktop app into the local-loopback build (Skydive.local.exe).

    python patch_skydive.py [APP_DIR] [--out DIR] [--force]

APP_DIR is the folder holding the original Skydive.exe from the installed ChatGPT app (for example
%LOCALAPPDATA%\...\OpenAI.Codex_...\app\resources\skydive or the InstallLocation from
Get-AppxPackage OpenAI.*). Without APP_DIR the installed app is looked up for you.

The original Skydive.exe is never changed: it is copied to Skydive.exe.backup and the patched build is written as
Skydive.local.exe in --out (default: APP_DIR).

Known build: OpenAI.Codex 26.1218.14179.0
  original Skydive.exe sha256  ece36075547048ea3069fbbafd1dde77dcd93ccc784b2a82a493faef009f60ee
  patched  Skydive.local.exe sha256 acf0e1970001853887bd29209ddd119e6cca6f58b6ba896ea4d638b5f86f5a7a

On a different Skydive version each site must still match exactly once; --force tries the patterns even when the
sha256 does not match. EXTENDING.md lists every site with its offset, bytes and how to find it in another version.
"""
import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys

APP_VERSION = "26.1218.14179.0"  # OpenAI.Codex package version the known build comes from
ORIGINAL_SHA256 = "ece36075547048ea3069fbbafd1dde77dcd93ccc784b2a82a493faef009f60ee"
PATCHED_SHA256 = "acf0e1970001853887bd29209ddd119e6cca6f58b6ba896ea4d638b5f86f5a7a"

# 1. The conditional jump that keeps the realtime request off the proxy path: 0F 84 17 01 00 00 -> six nops.
#    (It follows the comparison of the request scheme with "https+skydive-v1".)
SITE = re.compile(rb"\x49\x89\xd7\xff\x15....\x89\xc5\x4c\x89\xf9\xff\x15....\x40\xf6\xc5\x01"
                  rb"(\x0f\x84..\x00\x00|\x90{6})\x48\x89\xf9\xff\x15", re.S)

# 2. The manifest asks for the UIAccess right; the patched, unsigned copy must not. Kept the same length.
UIACCESS = b'uiAccess="true"></requestedExecutionLevel>'
NO_UIACCESS = b'uiAccess="false"/>'.ljust(len(UIACCESS))

# 3. The eight account endpoint URLs become the local HTTP server.
ACCOUNT_URL, LOCAL_URL = b"https://chatgpt.com", b"http://127.0.0.1:80"

# 4. Local-mode instruction swaps (same length as the bytes they replace):
#    - URL builder for /realtime/sd: scheme "https" -> "http", host "chatgpt.com" -> "127.0.0.1"
#    - the signaling-URL check: expected scheme "https" -> "http"
#    - the host check of the route classifier: jz is nop'ed so 127.0.0.1 is accepted
LOCAL_SWAPS = (
    ("48b9687474707300000048ba00000000000000e5", "48b9687474700000000048ba00000000000000e4"),
    ("48b9636861746770742e48ba636f6d00000000eb", "48b93132372e302e302e48ba31000000000000e9"),
    ("49b800000000000000e548b96874747073000000", "49b800000000000000e448b96874747000000000"),
    ("40f6c7010f8419010000", "40f6c701909090909090"),
)


class PatchError(Exception):
    pass


def apply(data):
    """Apply every patch to the original bytes. Returns (patched bytes, list of step descriptions)."""
    steps = []
    sites = list(SITE.finditer(data))
    if len(sites) != 1:
        raise PatchError("scheme-check jump: found %d matches, expected 1" % len(sites))
    a, b = sites[0].span(1)
    steps.append("0x%x scheme-check jump -> 6 NOPs" % a)
    data = data[:a] + b"\x90" * 6 + data[b:]

    if data.count(UIACCESS) != 1:
        raise PatchError("manifest uiAccess: found %d matches, expected 1" % data.count(UIACCESS))
    steps.append("0x%x manifest uiAccess -> false" % data.find(UIACCESS))
    data = data.replace(UIACCESS, NO_UIACCESS)

    if len(ACCOUNT_URL) != len(LOCAL_URL):
        raise PatchError("internal: account URL lengths differ")
    n = data.count(ACCOUNT_URL)
    if n != 8:
        raise PatchError("account URLs: found %d matches, expected 8" % n)
    steps.append("%d account URL literals -> http://127.0.0.1:80" % n)
    data = data.replace(ACCOUNT_URL, LOCAL_URL)

    for old_hex, new_hex in LOCAL_SWAPS:
        old, new = bytes.fromhex(old_hex), bytes.fromhex(new_hex)
        if len(old) != len(new):
            raise PatchError("internal: swap lengths differ")
        n = data.count(old)
        if n != 1:
            raise PatchError("local swap %s...: found %d matches, expected 1" % (old_hex[:16], n))
        steps.append("0x%x local swap %s -> %s" % (data.find(old), old_hex[:16], new_hex[:16]))
        data = data.replace(old, new)
    return data, steps


def find_installed():
    """app/resources/skydive of the installed ChatGPT desktop app, or None."""
    r = subprocess.run(["powershell", "-NoProfile", "-Command", "(Get-AppxPackage OpenAI.*).InstallLocation"],
                       capture_output=True, text=True)
    for root in filter(None, map(str.strip, r.stdout.splitlines())):
        folder = os.path.join(root, "app", "resources", "skydive")
        if os.path.exists(os.path.join(folder, "Skydive.exe")):
            return folder
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("app_dir", nargs="?", help="folder holding the original Skydive.exe")
    ap.add_argument("--out", help="where Skydive.local.exe and the backup go (default: APP_DIR)")
    ap.add_argument("--force", action="store_true", help="try the byte patterns on an unknown Skydive version")
    a = ap.parse_args()

    folder = a.app_dir or find_installed()
    if not folder:
        sys.exit("No Skydive.exe found. Pass the ChatGPT app's resources/skydive folder as APP_DIR.")
    src = os.path.join(folder, "Skydive.exe")
    if not os.path.exists(src):
        sys.exit("missing %s" % src)
    with open(src, "rb") as f:
        original = f.read()
    digest = hashlib.sha256(original).hexdigest()
    print("Skydive.exe  %s  sha256 %s" % (folder, digest))
    if digest != ORIGINAL_SHA256:
        print("note: this is not the build this repo was tested with (OpenAI.Codex %s)." % APP_VERSION)
        if not a.force:
            sys.exit("stopped: patterns may differ. See EXTENDING.md, or pass --force to try them anyway.")
    try:
        patched, steps = apply(original)
    except PatchError as e:
        sys.exit("could not patch: %s\nEXTENDING.md lists every patch site and how to find it in another version." % e)

    out = os.path.abspath(a.out or folder)
    os.makedirs(out, exist_ok=True)
    backup = os.path.join(out, "Skydive.exe.backup")
    if not os.path.exists(backup):
        shutil.copyfile(src, backup)
        print("backup", backup)
    dest = os.path.join(out, "Skydive.local.exe")
    with open(dest, "wb") as f:
        f.write(patched)
    for step in steps:
        print(" ", step)
    out_sha = hashlib.sha256(patched).hexdigest()
    print("wrote", dest, "sha256", out_sha)
    if out_sha == PATCHED_SHA256:
        print("same bytes as the released build for OpenAI.Codex", APP_VERSION)
    else:
        print("built, but different from the released build (expected sha256 %s)" % PATCHED_SHA256)


if __name__ == "__main__":
    main()
