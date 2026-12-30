"""Run the patched Skydive on its own, without the ChatGPT app.

    python skydive.py            start everything; Ctrl+C stops everything
    python skydive.py --open     also open the composer
    python skydive.py --agent    also run agent.py: type a task into Skydive and your model does it
    python skydive.py --agent --voice    the same, and you can speak

Takes the ChatGPT app's place: owns Skydive's settings pipe (Skydive requires the pipe to belong to
its parent process), starts app/Skydive.local.exe, and tells it which account is signed in. The login
comes from stub/codex.exe (stub/codex_stub.py); no ChatGPT login or auth.json is needed and no tokens
are stored here.
"""
import argparse, json, os, queue, secrets, subprocess, sys, threading, time
import pywintypes, win32api, win32file, win32job, win32pipe
from skydive_sdk import config

HERE = os.path.dirname(os.path.abspath(__file__))
LOGS = os.path.join(HERE, "logs")
DEFAULT_APP = os.environ.get("SKYDIVE_APP_DIR") or os.path.join(HERE, "app")


def app_exe(folder=None):
    """Skydive.local.exe inside the patched app folder (default: app/ next to this file, or SKYDIVE_APP_DIR)."""
    return os.path.join(os.path.abspath(folder or DEFAULT_APP), "Skydive.local.exe")
STUB = os.path.join(HERE, "stub", "codex.exe")         # our tiny auth layer in place of real codex
STUB_SCRIPT = os.path.join(HERE, "stub", "codex_stub.py")
SDK_KEY = "client-2YS4VM2IdtjR2ryhC1yTotNzJqoYSn8OBOINHuBmjEm"  # the ChatGPT app's public client key


def start_account_server():
    """Start the plain-HTTP server the patched exe sends every chatgpt.com call to."""
    from skydive_sdk.server import account
    account.serve(80)


def local_login():
    """A throwaway account; must match the id the stub's token and the account fixtures use."""
    return {"userID": os.environ.get("SKYDIVE_LOCAL_USER", "user-local"),
            "accountID": os.environ.get("SKYDIVE_LOCAL_ACCOUNT", "acct-local"), "sdkKey": SDK_KEY}


class Pipe:
    def __init__(self):
        self.name = r"\\.\pipe\codex-skydive-" + secrets.token_hex(16)
        self.h = win32pipe.CreateNamedPipe(
            self.name, win32pipe.PIPE_ACCESS_DUPLEX | 0x00080000,
            win32pipe.PIPE_TYPE_BYTE | win32pipe.PIPE_NOWAIT | win32pipe.PIPE_REJECT_REMOTE_CLIENTS,
            1, 65536, 65536, 0, None)
        self.buf = b""

    def lines(self):
        """Complete lines received so far; raises pywintypes.error when Skydive has gone."""
        n = win32pipe.PeekNamedPipe(self.h, 0)[1]
        if n:
            self.buf += win32file.ReadFile(self.h, n)[1]
        *done, self.buf = self.buf.split(b"\n")
        return [x.decode("utf-8", "replace") for x in done]

    def send(self, msg):
        win32file.WriteFile(self.h, (json.dumps(msg) + "\n").encode())

    def close(self):
        if self.h:
            win32file.CloseHandle(self.h)
            self.h = None


def die_together():
    """Put this process and all its children in a job that ends them all when the wrapper ends, even if killed."""
    job = win32job.CreateJobObject(None, "")
    info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
    info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
    win32job.AssignProcessToJobObject(job, win32api.GetCurrentProcess())
    return job


def follow(proc, log, requests):
    """Copy the server's output to its log and pick out what it wants to tell Skydive."""
    for line in proc.stdout:
        if line.startswith("@skydive "):
            requests.put(json.loads(line[9:]))
        else:
            log.write(line)
            log.flush()


def check(exe):
    needed = [(exe, "the patched build is missing: run python install_skydive.py, or pass --app FOLDER"),
              (STUB, "stub/codex.exe is missing"), (STUB_SCRIPT, "the auth stub is incomplete")]
    for name in config.FIXTURE_FILES.values():
        needed.append((config.template_path(name), "the repo's account templates are missing: re-clone the repo"))
    for path, fix in needed:
        if not os.path.exists(path):
            sys.exit("missing %s\n%s" % (path, fix))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--open", action="store_true")
    ap.add_argument("--agent", action="store_true")
    ap.add_argument("--voice", action="store_true")
    ap.add_argument("--app", help="folder holding Skydive.local.exe (default: app/, or SKYDIVE_APP_DIR)")
    a = ap.parse_args()
    exe = app_exe(a.app)
    check(exe)
    job = die_together()  # keep the handle alive until exit
    home = os.path.abspath(os.environ.get("CODEX_HOME") or os.path.expanduser(r"~\.codex"))
    os.makedirs(LOGS, exist_ok=True)
    log_files = []
    def out(n):
        f = open(os.path.join(LOGS, n + ".log"), "a", encoding="utf-8")
        log_files.append(f)
        return f
    procs, requests, pipe = [], queue.Queue(), None
    config.new_token()
    try:
        procs.append(subprocess.Popen([sys.executable, "-m", "skydive_sdk.server.fake"], cwd=HERE, stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace"))
        threading.Thread(target=follow, args=(procs[0], out("fake"), requests), daemon=True).start()
        start_account_server()  # the patched exe sends every chatgpt.com call (account + realtime) here
        time.sleep(3)
        for p in procs:
            if p.poll() is not None:
                sys.exit("a helper did not start, see logs: %s" % p.args[0])
        pipe, token = Pipe(), secrets.token_hex(32)
        env = dict(os.environ, CODEX_HOME=home, CODEX_CLI_PATH=STUB, SKYDIVE_SETTINGS_SOCKET=pipe.name,
                   SKYDIVE_SETTINGS_TOKEN=token, SKYDIVE_PYTHON=os.path.abspath(sys.executable))
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            env.pop(k, None)  # a proxy in the shell would send the loopback calls elsewhere
        sky = subprocess.Popen([exe], cwd=os.path.dirname(exe), env=env, stdout=out("skydive"),
                               stderr=subprocess.STDOUT)
        procs.insert(0, sky)
        print("Skydive pid", sky.pid, flush=True)
        ready, last, deadline = False, None, time.time() + 15
        while sky.poll() is None:
            try:
                got = pipe.lines()
            except pywintypes.error as e:
                if ready:
                    break
                if time.time() > deadline:
                    sys.exit("Skydive did not connect to the pipe (%s)" % e.strerror)
                got = []
            try:
                for line in got:
                    if not ready:
                        if not secrets.compare_digest(line, token):
                            sys.exit("wrong token on the pipe")
                        ready = True
                        pipe.send({"sequence": 0, "login": local_login()})
                        print("connected, login sent", flush=True)
                        if a.open or a.agent:
                            pipe.send({"sequence": 0, "open": True, "sidebar": False})
                        if a.agent:
                            procs.append(subprocess.Popen([sys.executable, "-u", os.path.join(HERE, "agent.py")]
                                                          + ["--voice"] * a.voice))
                    elif line != last:
                        last = line
                        print("Skydive:", line[:400], flush=True)
                while ready and not requests.empty():
                    pipe.send(dict(requests.get(), sequence=0))
            except pywintypes.error:
                break
            time.sleep(0.05)
        print("Skydive ended, exit code", sky.poll(), flush=True)
    except KeyboardInterrupt:
        print("stopping", flush=True)
    finally:
        for p in procs:
            if p.poll() is None:
                p.terminate()
        if pipe:
            pipe.close()
        for f in log_files:
            f.close()


if __name__ == "__main__":
    main()
