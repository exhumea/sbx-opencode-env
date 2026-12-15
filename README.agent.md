## `agent`: run agent sandboxes on demand

`agent` starts, stops and lists one sandbox per repo, either **OpenCode** or
**Claude Code**, and keeps the number running at once under a limit, since each
sandbox uses about 1.7 GB of RAM.

> [!IMPORTANT]
> Like the rest of this setup, `agent` is **for humans only**: an agent must not run it.

### Prerequisites

- The [first-time setup](./README.md#first-time-setup) is done, and both kits
  are built (`BUILD_ONLY=1 ./sbx-opencode-new` and `BUILD_ONLY=1 ./sbx-claude-new`).
- [Tailscale](https://tailscale.com/) is up on this machine and on the devices you
  connect from. OpenCode ports are bound to the machine's Tailscale IP only.
- `tmux` and `jq` are installed.
- This folder is in your `PATH`, so that `agent` works from anywhere.

### Commands

```bash
agent up <repo> opencode|claude [-y]   # start, or resume a stopped sandbox
agent down <repo> [opencode|claude]    # stop: frees RAM, keeps the sandbox state
agent rm <repo> [opencode|claude]      # delete the sandbox
agent attach <repo>                    # open the Claude tmux session (Ctrl-b d to leave it)
agent pair <repo>                      # pair another OpenCode client
agent ls                               # list sandboxes, how to reach them, RAM left
agent web [stop|fg]                    # phone web page (see below)
```

- `<repo>` is a path, or a folder name under `~/repos` (change it with `AGENT_REPOS_DIR`).
- With `down` and `rm`, the agent kind can be left out when the repo has only one sandbox.
- Sandboxes are named `oc-<repo>` (OpenCode) and `cc-<repo>` (Claude Code), so a
  repo can have one of each.

### Using it remotely

#### From the web page (easiest on a phone)

Run `agent web` once on the machine: it starts a small web server
(`agent-web.py`, Python standard library only) in the tmux session `agent-web`,
bound to the machine's **Tailscale IP only**, and prints its URL, e.g.
`http://<machine>.<tailnet>.ts.net:8484` (change the port with `AGENT_WEB_PORT`).
Open it on your phone and add it to your home screen.

The page lists the git repos under `~/repos`, with for each one:

- **Start** / **Resume** for OpenCode or Claude: runs `agent up`. When 2 sandboxes
  already run, the page asks to stop the least recently used one first.
- **Open** (OpenCode): the repo's fixed URL. **Pair app** gives a one-time
  pairing link (works once, for 5 minutes): tap **Open in OpenCode app** to pair
  the official OpenCode app on iPhone (an `https://opencode.ai/pair#…` link, an
  experimental OpenCode feature that Android does not handle yet), **Pair this
  browser** to use OpenCode's web UI on the phone, or copy the link.
- **Open in Claude**: the Remote Control session link when found in the terminal,
  otherwise the Claude app's session list (look for `<repo> (sbx)`).
  **Reconnect** types `/remote-control` in the session if Remote Control dropped;
  **Press Enter** answers a prompt; the terminal screen is under **Terminal**.
- **Stop**: runs `agent down`.

The page refreshes itself while something starts. It does not survive a reboot:
run `agent web` again (`agent web stop` stops it, `agent web fg` runs it in the
foreground). Anyone on your tailnet can use it, so keep the tailnet to your own devices.

At the top, the page shows CPU (and its clock: below max means throttling),
RAM, disk and temperature. At the bottom, **Shut down…** stops the running
sandboxes, then powers the machine off (after a confirmation).

##### Shutdown button

By default, a user needs a password to power off: the page says so instead of
shutting down. To allow your user only, install this polkit rule once
(replace `<user>` with your login name):

```bash
sudo tee /etc/polkit-1/rules.d/50-agent-web-poweroff.rules <<'RULE'
polkit.addRule(function (action, subject) {
  if ((action.id == "org.freedesktop.login1.power-off" ||
       action.id == "org.freedesktop.login1.power-off-multiple-sessions") &&
      subject.user == "<user>") {
    return polkit.Result.YES;
  }
});
RULE
```

Check with `busctl call org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager CanPowerOff`:
it should answer `"yes"`. Remove the file to take the permission back.

#### Over SSH

From your phone or laptop, SSH to the machine over Tailscale and run one command
(`-t` so that `agent` can ask questions):

```bash
ssh -t <machine> agent up GareDeLyon opencode
```

#### OpenCode

- Each repo gets a **fixed port** (derived from its name; override with
  `AGENT_PORT`), so its URL never changes: save it once in the OpenCode app.
  `agent up` and `agent ls` print it, e.g. `http://<machine>.<tailnet>.ts.net:46200`.
- Every `agent up` (new or resumed sandbox) starts the OpenCode server and prints
  a one-time pairing link (works once, for 5 minutes); `agent pair <repo>` prints
  a new one, for another client. If pairing fails, the OpenCode server is
  restarted and pairing retried once (clients connected at that moment reconnect).

#### Claude Code

- Claude runs inside a `tmux` session named after the sandbox, with
  [Remote Control](https://code.claude.com/docs/en/remote-control) on: open the
  session called `<repo> (sbx)` in the Claude app or on claude.ai/code.
- The first time, attach once (`agent attach <repo>`) to answer the login and
  trust prompts, then leave with `Ctrl-b d`: the session keeps running.

### RAM limit

At most **2** sandboxes run at once (change it with `AGENT_MAX_RUNNING`).
When you start one more, `agent up` warns you and offers to stop the least
recently used one (answer `Y` or just press Enter). Without a terminal, it
refuses unless you pass `-y`.

Nothing stops idle sandboxes for you: check with `agent ls` and use `agent down`.

### Examples

```bash
agent up GareDeLyon claude          # Claude Code in tmux, in the Claude app
agent up ~/repos/other opencode     # OpenCode; the URL is printed at the end
agent ls
agent down GareDeLyon               # only one sandbox for this repo: no kind needed
```
