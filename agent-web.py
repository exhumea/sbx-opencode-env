#!/usr/bin/env python3
"""Phone-friendly web page to start/stop agent sandboxes with the `agent` script.

Started by `agent web` (in a tmux session), bound to the Tailscale IP only.
Standard library only. Every action runs the `agent` script, so the rules
(names, fixed ports, RAM limit) stay in one place.
"""

import argparse
import base64
import html
import json
import os
import re
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

SCRIPT_DIR = Path(__file__).resolve().parent
AGENT = str(SCRIPT_DIR / "agent")
REPOS_DIR = Path(os.environ.get("AGENT_REPOS_DIR", Path.home() / "repos"))
MAX_RUNNING = int(os.environ.get("AGENT_MAX_RUNNING", "2"))
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "agent-web"
KINDS = ("opencode", "claude")
PREFIX = {"opencode": "oc", "claude": "cc"}
CLAUDE_APP_URL = "https://claude.ai/code"
URL_RE = re.compile(r"https?://[^\s'\"<>]+|opencode://[^\s'\"<>]+")
CLAUDE_SESSION_RE = re.compile(r"https://claude\.ai/code/session_[A-Za-z0-9_-]+")

jobs = {}  # sandbox name -> {"proc", "log", "what", "started"}
jobs_lock = threading.Lock()
pairings = {}  # repo slug -> (time, output)


# --- data ------------------------------------------------------------------

def slug(name):
    s = re.sub(r"[^a-z0-9-]+", "-", name.lower())
    return s.strip("-")


def run(cmd, timeout=30, **kw):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **kw)
    except (subprocess.TimeoutExpired, FileNotFoundError) as e:
        return subprocess.CompletedProcess(cmd, 1, "", str(e))


def sandboxes():
    out = run(["sbx", "ls", "--json"]).stdout
    try:
        return {s["name"]: s for s in json.loads(out or "[]")}
    except json.JSONDecodeError:
        return {}


def ts_host():
    out = run(["tailscale", "status", "--self", "--json"]).stdout
    try:
        return json.loads(out)["Self"]["DNSName"].rstrip(".")
    except (json.JSONDecodeError, KeyError):
        return ""


def ts_ip():
    out = run(["tailscale", "ip", "-4"]).stdout.split()
    return out[0] if out else ""


def repos():
    found = []
    if REPOS_DIR.is_dir():
        for d in sorted(REPOS_DIR.iterdir(), key=lambda p: p.name.lower()):
            if d.is_dir() and (d / ".git").exists():
                found.append(d.name)
    return found


def tmux_alive(name):
    return run(["tmux", "has-session", "-t", name]).returncode == 0


def tmux_screen(name, lines=200):
    out = run(["tmux", "capture-pane", "-p", "-J", "-t", name, "-S", f"-{lines}"]).stdout
    return out.rstrip()


def free_ram():
    out = run(["free", "-h"]).stdout
    for line in out.splitlines():
        if line.startswith("Mem:"):
            return line.split()[6]
    return "?"


def cpu_percent(interval=0.25):
    def sample():
        with open("/proc/stat") as f:
            vals = [int(v) for v in f.readline().split()[1:]]
        return vals[3] + vals[4], sum(vals)  # idle + iowait, total
    i1, t1 = sample()
    time.sleep(interval)
    i2, t2 = sample()
    return 100 * (1 - (i2 - i1) / max(t2 - t1, 1))


def system_stats():
    mem = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":", 1)
            mem[k] = int(v.split()[0]) * 1024
    disk = shutil.disk_usage("/")
    temp = None
    try:
        temp = int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) / 1000
    except (OSError, ValueError):
        pass
    freq = None
    try:
        cur = int(Path("/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq").read_text())
        top = int(Path("/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq").read_text())
        freq = (cur / 1e6, top / 1e6)
    except (OSError, ValueError):
        pass
    return {
        "cpu": cpu_percent(), "load": os.getloadavg(), "cores": os.cpu_count() or 1,
        "mem_used": mem["MemTotal"] - mem["MemAvailable"], "mem_total": mem["MemTotal"],
        "disk_used": disk.used, "disk_total": disk.total, "temp": temp, "freq": freq,
    }


def can_power_off():
    out = run(["busctl", "call", "org.freedesktop.login1", "/org/freedesktop/login1",
               "org.freedesktop.login1.Manager", "CanPowerOff"]).stdout
    return out.split('"')[1] if '"' in out else "unknown"


def gib(n):
    return f"{n / 2**30:.1f}"


def job_state(name):
    with jobs_lock:
        job = jobs.get(name)
    if not job:
        return None
    rc = job["proc"].poll()
    log = Path(job["log"]).read_text(errors="replace") if Path(job["log"]).exists() else ""
    return {"running": rc is None, "rc": rc, "log": log, "what": job["what"], "started": job["started"]}


def start_job(name, what, cmd, cwd=None):
    # logs hold one-time pairing links: keep them private
    STATE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    STATE_DIR.chmod(0o700)
    log = STATE_DIR / f"{name}.log"
    with jobs_lock:
        job = jobs.get(name)
        if job and job["proc"].poll() is None:
            return  # already busy
        fh = open(log, "w")
        proc = subprocess.Popen(cmd, cwd=cwd, stdout=fh, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, start_new_session=True)
        fh.close()
        jobs[name] = {"proc": proc, "log": str(log), "what": what, "started": time.time()}


# --- page ------------------------------------------------------------------

CSS = """
:root { color-scheme: light dark; --bg:#f6f6f4; --card:#fff; --fg:#1d1d1b; --mute:#6b6b66;
  --line:#e3e2dd; --accent:#2f6f4f; --warn:#a15c00; --danger:#a33; }
@media (prefers-color-scheme: dark) { :root { --bg:#141413; --card:#1e1e1c; --fg:#ecebe6;
  --mute:#9a998f; --line:#33332f; --accent:#6fbf8f; --warn:#e0a040; --danger:#e57373; } }
* { box-sizing:border-box; }
body { margin:0; font:16px/1.4 system-ui,-apple-system,sans-serif; background:var(--bg); color:var(--fg); }
main { max-width:640px; margin:0 auto; padding:16px 12px 48px; }
h1 { font-size:1.25rem; margin:4px 0 2px; }
.sub { color:var(--mute); font-size:.9rem; margin-bottom:14px; }
.card { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:12px; margin-bottom:10px; }
.repo { font-weight:600; font-size:1.05rem; }
.row { display:flex; flex-wrap:wrap; gap:8px; align-items:center; margin-top:8px; }
.kind { font-size:.85rem; color:var(--mute); min-width:72px; }
.dot { font-size:.85rem; }
.on { color:var(--accent); } .busy { color:var(--warn); } .err { color:var(--danger); }
form { display:inline; margin:0; }
button, a.btn { font:inherit; font-size:.95rem; padding:9px 14px; border-radius:9px; border:1px solid var(--line);
  background:transparent; color:var(--fg); text-decoration:none; display:inline-block; cursor:pointer; }
button.primary, a.primary { background:var(--accent); border-color:var(--accent); color:#fff; }
button.danger { color:var(--danger); }
pre { white-space:pre-wrap; word-break:break-word; font-size:.75rem; background:var(--bg); border-radius:8px;
  padding:8px; max-height:220px; overflow:auto; margin:8px 0 0; }
details summary { color:var(--mute); font-size:.85rem; margin-top:8px; cursor:pointer; }
.note { color:var(--mute); font-size:.85rem; margin-top:6px; }
.stats { display:grid; grid-template-columns:repeat(2,1fr); gap:10px; }
.stat .label { color:var(--mute); font-size:.8rem; }
.stat .value { font-size:1.05rem; font-weight:600; }
.bar { height:6px; border-radius:3px; background:var(--line); margin-top:4px; overflow:hidden; }
.bar > div { height:100%; background:var(--accent); }
.bar.warn > div { background:var(--warn); } .bar.danger > div { background:var(--danger); }
"""


def esc(s):
    return html.escape(str(s), quote=True)


def button(action, label, cls="", **fields):
    inputs = "".join(f'<input type="hidden" name="{esc(k)}" value="{esc(v)}">' for k, v in fields.items())
    return f'<form method="post" action="{action}">{inputs}<button class="{cls}">{esc(label)}</button></form>'


def page(body, refresh=False):
    meta = '<meta http-equiv="refresh" content="4">' if refresh else ""
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">{meta}
<meta name="apple-mobile-web-app-capable" content="yes"><title>Agents</title>
<style>{CSS}</style></head><body><main>{body}</main><script>for (const p of document.querySelectorAll("pre")) p.scrollTop = p.scrollHeight;for (const d of document.querySelectorAll("details")) d.addEventListener("toggle", () => {{ for (const p of d.querySelectorAll("pre")) p.scrollTop = p.scrollHeight; }});</script></body></html>"""


def render_kind(repo, kind, sbx, host, open_term=False):
    name = f"{PREFIX[kind]}-{slug(repo)}"
    box = sbx.get(name)
    status = box["status"] if box else "none"
    job = job_state(name)
    parts = [f'<div class="row"><span class="kind">{"OpenCode" if kind == "opencode" else "Claude"}</span>']
    busy = job and job["running"]
    extra = ""

    if busy:
        parts.append(f'<span class="dot busy">● {esc(job["what"])}… {int(time.time() - job["started"])}s</span>')
        extra = f"<pre>{esc(job['log'][-1500:])}</pre>"
    elif status == "running":
        parts.append('<span class="dot on">● running</span>')
        if kind == "opencode":
            port = (box.get("ports") or [{}])[0].get("host_port")
            if port:
                parts.append(f'<a class="btn primary" href="http://{esc(host)}:{port}">Open</a>')
            parts.append(button("/pair", "Pair app", repo=repo))
        else:
            screen = tmux_screen(name) if tmux_alive(name) else ""
            links = CLAUDE_SESSION_RE.findall(screen)
            link = links[-1] if links else CLAUDE_APP_URL
            parts.append(f'<a class="btn primary" href="{esc(link)}">Open in Claude</a>')
            if screen:
                parts.append(button("/keys", "Reconnect", repo=repo, keys="rc"))
                parts.append(button("/keys", "Press Enter", repo=repo, keys="enter"))
                extra = (f'<details{" open" if open_term else ""}><summary>Terminal (session “{esc(slug(repo))} (sbx)”)</summary>'
                         f"<pre>{esc(screen[-2500:])}</pre></details>")
            else:
                extra = '<div class="note">No tmux session: Claude is not attached, restart it.</div>'
                parts.append(button("/up", "Restart", repo=repo, kind=kind))
        parts.append(button("/down", "Stop", "danger", repo=repo, kind=kind))
    else:
        label = "Resume" if status != "none" else "Start"
        parts.append(f'<span class="dot">○ {esc(status if status != "none" else "no sandbox")}</span>')
        parts.append(button("/up", label, "primary", repo=repo, kind=kind))
        if job and job["rc"]:
            extra = (f'<details open><summary class="err">Last {esc(job["what"])} failed</summary>'
                     f"<pre>{esc(job['log'][-1500:])}</pre></details>")
    parts.append("</div>")
    return "".join(parts) + extra, busy


def stat(label, value, pct=None, warn=70, danger=90, sub=""):
    bar = ""
    if pct is not None:
        level = "danger" if pct >= danger else "warn" if pct >= warn else ""
        bar = f'<div class="bar {level}"><div style="width:{min(max(pct, 0), 100):.0f}%"></div></div>'
    sub = f'<div class="label">{esc(sub)}</div>' if sub else ""
    return f'<div class="stat"><div class="label">{esc(label)}</div><div class="value">{esc(value)}</div>{bar}{sub}</div>'


def render_system():
    st = system_stats()
    cells = [
        stat("CPU", f"{st['cpu']:.0f} %", st["cpu"],
             sub=f"load {st['load'][0]:.1f} / {st['cores']} cores"
                 + (f" · {st['freq'][0]:.1f}/{st['freq'][1]:.1f} GHz" if st["freq"] else "")),
        stat("RAM", f"{gib(st['mem_used'])} / {gib(st['mem_total'])} GiB",
             100 * st["mem_used"] / st["mem_total"], warn=75, danger=90),
        stat("Disk /", f"{gib(st['disk_used'])} / {gib(st['disk_total'])} GiB",
             100 * st["disk_used"] / st["disk_total"], warn=80, danger=92),
        stat("Temperature", f"{st['temp']:.0f} °C" if st["temp"] is not None else "?",
             st["temp"], warn=70, danger=80, sub="throttles from ~80-85 °C") if st["temp"] is not None
        else stat("Temperature", "?"),
    ]
    return f'<div class="card"><div class="stats">{"".join(cells)}</div></div>'


def render_home(message="", open_term=""):
    sbx = sandboxes()
    host = ts_host()
    running = sum(1 for s in sbx.values() if s["status"] == "running")
    cards, any_busy = [], False
    names = repos()
    # repos with a sandbox first
    has = {r for r in names for k in KINDS if f"{PREFIX[k]}-{slug(r)}" in sbx}
    for repo in sorted(names, key=lambda r: (r not in has, r.lower())):
        rows = []
        for kind in KINDS:
            row, busy = render_kind(repo, kind, sbx, host, open_term == repo)
            rows.append(row)
            any_busy |= bool(busy)
        cards.append(f'<div class="card" id="{esc(slug(repo))}"><div class="repo">{esc(repo)}</div>{"".join(rows)}</div>')
    msg = f'<div class="card">{message}</div>' if message else ""
    power = (f"<div class='card'><div class='repo'>Machine</div><div class='row'>"
             f"{button('/shutdown', 'Shut down…', 'danger')}</div></div>")
    body = (f"<h1>Agents</h1><div class='sub'>running {running}/{MAX_RUNNING} sandboxes · "
            f"<a href='/'>refresh</a></div>{render_system()}{msg}{''.join(cards)}{power}")
    return page(body, refresh=any_busy)


def render_confirm(repo, kind, oldest, running):
    lst = "".join(f"<li>{esc(n)}</li>" for n in running)
    body = (f"<h1>RAM limit reached</h1><div class='card'>{len(running)} sandboxes already running "
            f"(limit {MAX_RUNNING}, RAM available {esc(free_ram())}):<ul>{lst}</ul>"
            f"Stop the least recently used one, <b>{esc(oldest)}</b>, to start "
            f"{esc(kind)} for {esc(repo)}?<div class='row'>"
            f"{button('/up', f'Stop {oldest} and start', 'primary', repo=repo, kind=kind, confirm='1')}"
            f"<a class='btn' href='/'>Cancel</a></div></div>")
    return page(body)


def app_pair_link(link):
    """Turn http://host:port/auth/connect/<code> into the link the official
    OpenCode iOS app opens: https://opencode.ai/pair#<base64url {"code","urls"}>
    (experimental in OpenCode, iOS only for now)."""
    m = re.match(r"(https?://[^/]+)/auth/connect/([^/?#]+)$", link)
    if not m:
        return None
    payload = json.dumps({"code": m.group(2), "urls": [m.group(1)]}, separators=(",", ":"))
    return "https://opencode.ai/pair#" + base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")


def render_pair(repo):
    t, out = pairings.get(slug(repo), (0, ""))
    links = [u for u in dict.fromkeys(URL_RE.findall(out)) if "/" in u.split("://", 1)[1]]
    if links:
        link = links[0]
        app = app_pair_link(link)
        app_btn = f"<a class='btn primary' href='{esc(app)}'>Open in OpenCode app</a>" if app else ""
        content = (f"<div class='row'>{app_btn}<a class='btn' href='{esc(link)}'>Pair this browser</a></div>"
                   f"<div class='note'>The app button works with the official OpenCode app on iPhone. "
                   f"If it opens a web page instead, use the copy option below.</div>"
                   f"<div class='note'>Or copy the link (tap, select all, copy) "
                   f"and paste it in the app:</div>"
                   f"<input readonly value='{esc(link)}' onclick='this.select()' "
                   f"style='width:100%;font-size:.85rem;padding:8px;margin-top:6px'>"
                   f"<div class='note'>Works once, expires in 5 minutes. Need another device? "
                   f"Tap Pair app again.</div>")
    else:
        content = f"<div class='err'>No pairing link: see the output below.</div>"
    body = (f"<h1>Pair OpenCode · {esc(repo)}</h1><div class='card'>{content}"
            f"<details><summary>Output</summary><pre>{esc(out)}</pre></details>"
            f"<div class='row'><a class='btn' href='/'>Back</a></div></div>")
    return page(body)


# --- actions ---------------------------------------------------------------

def action_up(repo, kind, confirm):
    name = f"{PREFIX[kind]}-{slug(repo)}"
    sbx = sandboxes()
    others = sorted((s for s in sbx.values() if s["status"] == "running" and s["name"] != name),
                    key=lambda s: s.get("last_used_at", ""))
    if len(others) >= MAX_RUNNING and not confirm:
        return render_confirm(repo, kind, others[0]["name"], [s["name"] for s in others])
    what = "resuming" if name in sbx else "starting (first build can take minutes)"
    start_job(name, what, [AGENT, "up", repo, kind, "-y"])
    return None


def action_pair(repo):
    res = run([AGENT, "pair", repo], timeout=150)
    pairings[slug(repo)] = (time.time(), (res.stdout or "") + (res.stderr or ""))
    return render_pair(repo)


def action_keys(repo, keys):
    name = f"cc-{slug(repo)}"
    if not tmux_alive(name):
        return
    if keys == "rc":
        run(["tmux", "send-keys", "-t", name, "-l", "/remote-control"])
        time.sleep(0.3)
        run(["tmux", "send-keys", "-t", name, "Enter"])
    elif keys == "enter":
        run(["tmux", "send-keys", "-t", name, "Enter"])


class Handler(BaseHTTPRequestHandler):
    server_version = "agent-web"

    def log_message(self, fmt, *args):
        print(f"{self.address_string()} {fmt % args}", flush=True)

    def send_html(self, body, code=200):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def redirect(self, location="/"):
        self.send_response(303)
        self.send_header("Location", location)
        self.end_headers()

    def do_GET(self):
        if urlparse(self.path).path != "/":
            return self.send_html(page("<h1>Not found</h1><a href='/'>Home</a>"), 404)
        term = parse_qs(urlparse(self.path).query).get("term", [""])[0]
        self.send_html(render_home(open_term=term if term in repos() else ""))

    def do_POST(self):
        # Refuse cross-site form posts (another page making the phone browser post here)
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).netloc != self.headers.get("Host"):
            return self.send_html(page("<h1>Forbidden</h1>"), 403)
        length = int(self.headers.get("Content-Length") or 0)
        form = {k: v[0] for k, v in parse_qs(self.rfile.read(length).decode()).items()}
        path = urlparse(self.path).path
        if path == "/shutdown":
            if form.get("confirm") != "1" or can_power_off() != "yes":
                return self.send_html(render_shutdown_confirm())
            threading.Thread(target=shutdown, daemon=False).start()
            return self.send_html(page("<h1>Shutting down…</h1><div class='card'>Stopping sandboxes, "
                                       "then powering off. This page will stop answering.</div>"))

        repo, kind = form.get("repo", ""), form.get("kind", "")
        if repo not in repos() or (kind and kind not in KINDS):
            return self.send_html(page("<h1>Unknown repo or agent</h1><a href='/'>Home</a>"), 400)

        result = None
        if path == "/up" and kind:
            result = action_up(repo, kind, form.get("confirm") == "1")
        elif path == "/down" and kind:
            name = f"{PREFIX[kind]}-{slug(repo)}"
            start_job(name, "stopping", [AGENT, "down", repo, kind])
        elif path == "/pair":
            result = action_pair(repo)
        elif path == "/keys":
            action_keys(repo, form.get("keys", ""))
            time.sleep(1)
            # back with this repo's terminal still open
            return self.redirect(f"/?term={quote(repo)}#{slug(repo)}")
        else:
            return self.send_html(page("<h1>Unknown action</h1><a href='/'>Home</a>"), 400)
        if result:
            return self.send_html(result)
        self.redirect()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--host", default="", help="IP to bind (default: Tailscale IPv4)")
    ap.add_argument("--port", type=int, default=int(os.environ.get("AGENT_WEB_PORT", "8484")))
    args = ap.parse_args()
    for tool in ("sbx", "tmux", "jq", "tailscale"):
        if not shutil.which(tool):
            raise SystemExit(f"agent-web: '{tool}' not found")
    host = args.host or ts_ip()
    if not host:
        raise SystemExit("agent-web: Tailscale is not up (no IPv4 address), or pass --host")
    srv = ThreadingHTTPServer((host, args.port), Handler)
    print(f"agent-web: http://{ts_host() or host}:{args.port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
