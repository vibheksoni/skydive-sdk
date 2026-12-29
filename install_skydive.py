"""Get Skydive from OpenAI's own server and patch it for the local server. No ChatGPT install needed.

    python install_skydive.py [--out DIR] [--force]

Reads only the Skydive folder out of the ChatGPT desktop package (about 70 MB of 855 MB), checks every file, and
writes the patched build to app/. Nothing is installed in Windows.
"""
import argparse
import hashlib
import io
import os
import shutil
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile

import patch_skydive as patch

URL = "https://persistent.oaistatic.com/codex-app-prod/releases/%s/ChatGPT-x64.msix" % patch.APP_VERSION
PREFIX = "app/resources/skydive/"
HEADERS = {"User-Agent": "skydive-sdk-installer/0.1"}
CHUNK = 4 << 20


class RemoteFile(io.RawIOBase):
    """A file on an HTTP server, read with range requests, so zipfile can open it without a full download."""

    def __init__(self, url):
        self.url, self.pos = url, 0
        with urllib.request.urlopen(urllib.request.Request(url, method="HEAD", headers=HEADERS), timeout=30) as r:
            self.size = int(r.headers["Content-Length"])

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, offset, whence=io.SEEK_SET):
        self.pos = offset + {io.SEEK_SET: 0, io.SEEK_CUR: self.pos, io.SEEK_END: self.size}[whence]
        return self.pos

    def readinto(self, buffer):
        if self.pos >= self.size:
            return 0
        last = min(self.pos + len(buffer), self.size) - 1
        headers = dict(HEADERS, Range="bytes=%d-%d" % (self.pos, last))
        for attempt in range(3):
            try:
                with urllib.request.urlopen(urllib.request.Request(self.url, headers=headers), timeout=60) as r:
                    if r.status != 206:
                        raise OSError("the server does not support partial downloads")
                    data = r.read(len(buffer))
                break
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                if attempt == 2:
                    raise
        buffer[:len(data)] = data
        self.pos += len(data)
        return len(data)


def target(root, name):
    """Where a package file goes. Refuses a name that would leave the folder."""
    path = os.path.abspath(os.path.join(root, *urllib.parse.unquote(name[len(PREFIX):]).split("/")))
    if os.path.commonpath([root, path]) != root:
        raise OSError("unexpected file name in the package: %s" % name)
    return path


def install(out):
    print("reading", URL)
    with zipfile.ZipFile(io.BufferedReader(RemoteFile(URL), CHUNK)) as package:
        files = [i for i in package.infolist() if i.filename.startswith(PREFIX) and not i.is_dir()]
        files.sort(key=lambda i: i.header_offset)
        total, done = sum(i.compress_size for i in files), 0
        found = False
        for item in files:
            path = target(out, item.filename)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            data = package.read(item)  # zipfile checks the CRC
            if item.filename == PREFIX + "Skydive.exe":
                if hashlib.sha256(data).hexdigest() != patch.ORIGINAL_SHA256:
                    raise OSError("Skydive.exe is not the build this repo was tested with")
                data, steps = patch.apply(data)
                if hashlib.sha256(data).hexdigest() != patch.PATCHED_SHA256:
                    raise OSError("the patched build came out different from the tested one")
                path, found = os.path.join(out, "Skydive.local.exe"), True
            with open(path, "wb") as f:
                f.write(data)
            done += item.compress_size
            print("\r%3d%%  %d of %d MB" % (done * 100 // total, done >> 20, total >> 20), end="", flush=True)
        print()
        if not found:
            raise OSError("no Skydive.exe in the package")
        print("%d files, Skydive.exe patched in %d places" % (len(files), len(steps)))


def main():
    root = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=os.path.join(root, "app"), help="where Skydive goes (default: app/)")
    ap.add_argument("--force", action="store_true", help="write over an existing Skydive.local.exe")
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    if os.path.exists(os.path.join(out, "Skydive.local.exe")) and not a.force:
        sys.exit("already installed in %s (--force does it again)" % out)
    part = out + ".part"  # moved into place only when everything is checked
    shutil.rmtree(part, ignore_errors=True)
    try:
        install(part)
        os.makedirs(out, exist_ok=True)
        shutil.copytree(part, out, dirs_exist_ok=True)
    except (OSError, zipfile.BadZipFile, patch.PatchError) as e:
        sys.exit("\ncould not install Skydive: %s" % e)
    finally:
        shutil.rmtree(part, ignore_errors=True)
    print("ready:", os.path.join(out, "Skydive.local.exe"))


if __name__ == "__main__":
    main()
