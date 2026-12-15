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
```

- `<repo>` is a path, or a folder name under `~/repos` (change it with `AGENT_REPOS_DIR`).
- With `down` and `rm`, the agent kind can be left out when the repo has only one sandbox.
- Sandboxes are named `oc-<repo>` (OpenCode) and `cc-<repo>` (Claude Code), so a
  repo can have one of each.

### Using it remotely

From your phone or laptop, SSH to the machine over Tailscale and run one command
(`-t` so that `agent` can ask questions):

```bash
ssh -t <machine> agent up GareDeLyon opencode
```

#### OpenCode

- Each repo gets a **fixed port** (derived from its name; override with
  `AGENT_PORT`), so its URL never changes: save it once in the OpenCode app.
  `agent up` and `agent ls` print it, e.g. `http://<machine>.<tailnet>.ts.net:46200`.
- On the first start of a sandbox, `agent up` runs `opencode pair` to pair the
  app. A resumed sandbox is not paired again; to pair another client, run `agent pair <repo>`.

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
