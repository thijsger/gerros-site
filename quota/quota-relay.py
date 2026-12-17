#!/usr/bin/env python3
"""Quota relay - sends your Claude and Codex usage limits to the Quota watch face.

Runs on your own computer every few minutes (installed by install.sh). It reads the limits the
same way Claude Code (/usage) and the Codex CLI do, and sends ONE line of numbers to the watch:

    1;time;claude5h;reset;claudeWeek;reset;fableWeek;reset;codex5h;reset;codexWeek;reset

That line goes to https://ntfy.sh/quota-<YOUR CODE>, where the watch picks it up. Nothing else
leaves your computer: no tokens, no prompts, no names, no e-mail address. Tokens are read from
your login keychain (macOS) or ~/.claude/.credentials.json and are never logged or sent.

Usage:  quota-relay.py            measure and send (what the scheduler runs)
        quota-relay.py --show     measure and send, and print what was sent
"""
import datetime, json, os, select, shutil, subprocess, sys, time

DIR = os.path.dirname(os.path.abspath(__file__))
CONF = os.path.join(DIR, "config.json")
STATE = os.path.join(DIR, "state.json")
LOG = os.path.join(DIR, "relay.log")
RESEND_S = 24 * 60      # send at least this often (the watch calls data older than 45 min stale)
KEEP_S = 60 * 60        # keep the last good values of a service this long when it fails
VERSION = "1.0"


def log(msg):
    try:
        with open(LOG, "a") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
        if os.path.getsize(LOG) > 200_000:
            lines = open(LOG).readlines()[-500:]
            open(LOG, "w").writelines(lines)
    except OSError:
        pass


def load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


CFG = load(CONF, {})
ENV = dict(os.environ)
if CFG.get("path"):
    ENV["PATH"] = CFG["path"]
ENV["PATH"] = ENV.get("PATH", "") + ":" + os.path.expanduser("~/.local/bin") + ":/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"


def tool(name):
    p = CFG.get(name)
    if p and os.path.exists(p):
        return p
    return shutil.which(name, path=ENV["PATH"])


def curl(url, headers=None, data=None):
    """curl with its config on stdin, so tokens never show up in the process list."""
    cfg = "".join('header = "%s: %s"\n' % (k, v) for k, v in (headers or {}).items())
    cfg += 'url = "%s"\nsilent\nwrite-out = "\\n%%{http_code}"\n' % url
    tmp = None
    if data is not None:
        tmp = os.path.join(DIR, ".body")
        with open(tmp, "w") as f:
            f.write(data)
        cfg += 'data-binary = "@%s"\n' % tmp
    try:
        out = subprocess.run(["curl", "-K", "-", "-m", "20"], input=cfg, capture_output=True, text=True).stdout
    finally:
        if tmp:
            os.remove(tmp)
    body, _, code = out.rpartition("\n")
    return code, body


def iso_epoch(s):
    if not s:
        return -1
    try:
        return int(datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return -1


def pct(v):
    return -1 if v is None else max(0, min(100, int(round(float(v)))))


# ---------- Claude ----------
def claude_creds():
    if sys.platform == "darwin":
        r = subprocess.run(["security", "find-generic-password", "-s", "Claude Code-credentials", "-w"],
                           capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            return json.loads(r.stdout)["claudeAiOauth"]
    path = os.path.expanduser("~/.claude/.credentials.json")
    if os.path.exists(path):
        return load(path, {})["claudeAiOauth"]
    raise LookupError("not logged in")


def claude_refresh(exe):
    # /usage is answered by Claude Code itself (no model call) and makes it renew its own token.
    subprocess.run([exe, "-p", "/usage", "--model", "haiku"], capture_output=True, text=True,
                   timeout=90, env=ENV, cwd=DIR)


def claude():
    exe = tool("claude")
    try:
        c = claude_creds()
    except LookupError:
        if not exe:
            return None  # no Claude Code on this computer
        raise
    if exe and c.get("expiresAt", 0) / 1000 - time.time() < 600:
        claude_refresh(exe)
        c = claude_creds()
    hdr = lambda c: {"Authorization": "Bearer " + c["accessToken"], "anthropic-beta": "oauth-2025-04-20"}
    code, body = curl("https://api.anthropic.com/api/oauth/usage", hdr(c))
    if code == "401" and exe:
        claude_refresh(exe)
        c = claude_creds()
        code, body = curl("https://api.anthropic.com/api/oauth/usage", hdr(c))
    if code != "200":
        raise RuntimeError("http " + code)
    d = json.loads(body)
    f5, s7 = d.get("five_hour") or {}, d.get("seven_day") or {}
    scoped = next((l for l in d.get("limits") or [] if l.get("kind") == "weekly_scoped"), None) or {}
    return [pct(f5.get("utilization")), iso_epoch(f5.get("resets_at")),
            pct(s7.get("utilization")), iso_epoch(s7.get("resets_at")),
            pct(scoped.get("percent_precise", scoped.get("percent"))), iso_epoch(scoped.get("resets_at"))]


# ---------- Codex ----------
def codex():
    exe = tool("codex")
    if not exe:
        return None  # no Codex CLI on this computer
    p = subprocess.Popen([exe, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True, env=ENV, cwd=DIR)
    try:
        def send(m):
            p.stdin.write(json.dumps(m) + "\n")
            p.stdin.flush()
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"clientInfo": {"name": "quota-relay", "version": VERSION}}})
        send({"jsonrpc": "2.0", "method": "initialized"})
        send({"jsonrpc": "2.0", "id": 2, "method": "account/rateLimits/read"})
        end = time.time() + 40
        while time.time() < end:
            r, _, _ = select.select([p.stdout], [], [], 1)
            if not r:
                continue
            line = p.stdout.readline()
            if not line:
                break
            try:
                m = json.loads(line)
            except ValueError:
                continue
            if m.get("id") == 2:
                if "error" in m:
                    raise RuntimeError(str(m["error"].get("message"))[:80])
                rl = m["result"]["rateLimits"]
                a, b = rl.get("primary") or {}, rl.get("secondary") or {}
                return [pct(a.get("usedPercent")), int(a.get("resetsAt") or -1),
                        pct(b.get("usedPercent")), int(b.get("resetsAt") or -1)]
        raise RuntimeError("no answer")
    finally:
        p.kill()


def measure(name, fn, n, st, now, errs):
    """Fresh values; on failure the last good ones for up to an hour; -1 when unused."""
    try:
        v = fn()
    except Exception as e:  # noqa: BLE001 - any failure: keep going with the other service
        errs.append("%s: %s" % (name, e))
        old = st.get(name)
        if old and now - old["t"] < KEEP_S:
            return old["v"]
        return [-1] * n
    if v is None:
        return [-1] * n
    st[name] = {"t": now, "v": v}
    return v


def main():
    code = str(CFG.get("code", "")).upper()
    if len(code) < 6:
        print("No pair code. Run the installer again with the code from your watch.")
        sys.exit(2)
    now = int(time.time())
    st = load(STATE, {})
    errs = []
    c = measure("claude", claude, 6, st, now, errs)
    x = measure("codex", codex, 4, st, now, errs)
    if all(v == -1 for v in c + x):
        log("NOTHING " + " | ".join(errs or ["no Claude Code or Codex found"]))
        json.dump(st, open(STATE, "w"))
        if "--show" in sys.argv:
            print("Could not read any limits: " + "; ".join(errs or ["Claude Code and Codex not found"]))
        sys.exit(1)
    vals = c + x
    body = ";".join(str(int(v)) for v in vals)
    line = "1;%d;%s" % (now, body)
    # what counts as "new": the percentages, and reset times to 10 minutes (an unused window's
    # reset time moves along with the clock)
    key = ";".join(str(int(v) if i % 2 == 0 else int(v) // 600) for i, v in enumerate(vals))
    if key == st.get("body") and now - st.get("sent", 0) < RESEND_S and "--show" not in sys.argv:
        json.dump(st, open(STATE, "w"))
        return  # nothing new; ntfy.sh allows 250 messages a day
    http, _ = curl("https://ntfy.sh/quota-" + code, {"X-Cache": "yes"}, line)
    if http == "200":
        st["body"], st["sent"] = key, now
        log(("OK " if not errs else "PART " + " | ".join(errs) + " ") + line)
    else:
        log("SEND FAILED http %s %s" % (http, line))
    json.dump(st, open(STATE, "w"))
    if "--show" in sys.argv:
        f = lambda v: "-" if v < 0 else "%d%%" % v
        cl = "Claude week %s, 5 h %s" % (f(c[2]), f(c[0])) if c[2] >= 0 or c[0] >= 0 else "Claude not found"
        cx = "Codex week %s, 5 h %s" % (f(x[2]), f(x[0])) if x[2] >= 0 or x[0] >= 0 else "Codex not found"
        print(("Sent: " if http == "200" else "Sending failed (http %s): " % http) + cl + " | " + cx)
        for e in errs:
            print("  note: " + e)
    if http != "200":
        sys.exit(1)


if __name__ == "__main__":
    main()
