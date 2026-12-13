<p align="center">
  <img src="https://raw.githubusercontent.com/ainayves/docker-tui/master/docs/logo.png" alt="dsup logo: a list of three containers, two running and one failed, above the word dsup" width="240">
</p>

<h1 align="center">dsup</h1>

<p align="center">
  <strong>A quick look at the containers on your VPS, with nothing to install on it.</strong>
</p>

<p align="center">
  One command on your machine, over SSH, and that's it: <code>dsup admin@my-vps</code><br>
  State, CPU, memory, ports, live logs and actions, in your terminal or in a Chrome tab.
</p>

<p align="center">
  <a href="https://github.com/ainayves/docker-tui/actions/workflows/ci.yml"><img src="https://github.com/ainayves/docker-tui/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://pypi.org/project/dsup/"><img src="https://img.shields.io/pypi/v/dsup" alt="PyPI version"></a>
  <a href="https://pypi.org/project/dsup/"><img src="https://img.shields.io/pypi/dm/dsup" alt="PyPI downloads"></a>
  <a href="https://pypi.org/project/dsup/"><img src="https://img.shields.io/pypi/pyversions/dsup" alt="Python versions"></a>
  <a href="https://github.com/ainayves/docker-tui/blob/master/LICENSE"><img src="https://img.shields.io/pypi/l/dsup" alt="License"></a>
</p>

<p align="center">
  <a href="#try-it">Try it</a> ·
  <a href="#why-dsup">Why dsup</a> ·
  <a href="#use-cases">Use cases</a> ·
  <a href="#in-the-browser">In the browser</a> ·
  <a href="#keyboard-shortcuts">Keyboard shortcuts</a> ·
  <a href="#development">Development</a>
</p>

<br>

![dsup in a Chrome tab, following the live logs of a container on a remote server](https://raw.githubusercontent.com/ainayves/docker-tui/master/docs/browser.png)

<p align="center">
  <em><code>dsup</code> in a Chrome tab, following a container's logs on a remote server
  (host address masked). The same screen runs in any terminal.</em>
</p>

## Try it

```sh
pipx install dsup
dsup                     # Docker on this machine
dsup admin@my-server     # Docker on any host you can SSH into
```

That is the whole setup: no server, no agent, no account, no config file.
Arrows to move, `↵` to open a container, `Esc` to quit.

No `pipx` yet? `brew install pipx` on macOS or `sudo apt install pipx` on
Debian and Ubuntu, then `pipx ensurepath`. `uv tool install dsup` works too.
Python 3.10+, Linux or macOS. To run it in Chrome instead, see
[In the browser](#in-the-browser).

> The interface is in French, as the screenshot shows; only this documentation
> is in English. Everything is keyboard-driven, so the labels rarely get in the
> way, but you should know before installing.

## Why dsup

Watching a Docker host usually takes three commands: `docker ps` in a loop,
`docker stats` holding one terminal, `docker logs -f` in another. `dsup` puts
all of it on one screen, with the actions (start, restart, stop, kill, remove)
a keystroke away.

On a remote host, compare what each approach needs on the server:

| | Needs on the server |
|---|---|
| **dsup** | an SSH account |
| `DOCKER_HOST=ssh://…` | an SSH account and the `docker` CLI |
| a web dashboard | its own container, and a port to reach it |

What you get:

- **Nothing installed on the server.** Not an agent, not a daemon, not even the
  `docker` CLI.
- **One password, then silence.** The tunnel opens before the interface takes
  over the terminal, so SSH can ask for a password, and it survives `dsup`, so
  the next launches start instantly.
- **Everything on one screen**: state, CPU, memory, ports, uptime, health,
  restart policy.
- **Live logs** with follow mode, in-buffer search, wrapping or sideways
  scrolling, and copy by keyboard or mouse.
- **Actions where you already are.** The destructive ones ask for
  confirmation, and they all live on `ctrl`, so typing a filter can never
  restart or remove a container.
- **Details on demand.** `↵` opens the selected container: id, creation,
  restart policy, health, ports, CPU and memory above its live logs. The list
  itself streams nothing, so moving through it stays instant, even in the
  browser.
- **Survives a broken link.** An unreachable daemon degrades the screen and
  retries on its own instead of crashing.
- **Also in a Chrome tab**, running in real Linux compiled to WebAssembly,
  inside the page.
- **Fits your terminal.** Colors are mid ANSI tones and no background is
  painted, so `dsup` inherits your theme, light or dark.

## In the terminal

```
dsup · local                                            maj. 2 s · 7 conteneurs
  ÉTAT        NOM            IMAGE                      CPU   RAM PORTS      UP
▸ ● up        api            ghcr.io/acme/api:1.4      2.1%  184M 8080     3d2h
  ● up        worker         ghcr.io/acme/worker:1.4  11.4%  312M —        3d2h
  ● up        postgres       postgres:16.3             0.8%   96M 5432      12d
  ● up        redis          redis:7.2-alpine          0.3%   18M 6379      12d
  ● up        caddy          caddy:2.8                 0.1%   24M 80,443    12d
  ◌ exited    cron           acme/cron:1.2                —     — —           —
  ✖ err 137   batch          acme/batch:0.9               —     — —           —
~
~
↑↓ nav  ↵ détail  a-z filtre  ^S stop  ^R rest.  ^K kill  ^D rm  ? aide  ● 5 ◌ 1 ✖ 1
```

## Use cases

### Supervise a VPS without installing anything on it

You have SSH access to a server running Docker, and you would rather not
install an agent, expose port 2375, or add yet another daemon to maintain.

```sh
dsup root@vps
```

That is the whole setup. `dsup` forwards the remote Docker socket over SSH and
talks to it through a local one. **No command runs on the server** — not even
the `docker` CLI, which the usual approach (`DOCKER_HOST=ssh://…`, built on
`docker system dial-stdio`) does require there.

Your `~/.ssh/config` applies as-is, so aliases, keys and jump hosts keep
working:

```
Host prod
    HostName 10.0.0.4
    User admin
    ProxyJump bastion
```

```sh
dsup prod
```

### Debug a production incident

A container is gone and you do not yet know why. The list shows it at a
glance — `✖ err 137` is an out-of-memory kill, not a crash:

```
  ✖ err 137   batch   acme/batch:0.9   —   —
```

Type `ba` to find it, `↵` to read its logs, `ctrl+r` to restart it. A few
keystrokes, one screen, no switching between `docker ps`, `docker logs` and a
second terminal — and the same keys whether the host is local or a VPS on the
other side of the planet.

## Installation

```sh
pipx install dsup            # latest release
pipx install dsup==0.2.1     # a given version: two equals signs
pipx upgrade dsup            # update
```

`uv tool install dsup` and `uv tool upgrade dsup` do the same. Both install
`dsup` in its own environment and put the command in `~/.local/bin`.

Python 3.10+. Linux and macOS. Windows is not supported: the SSH tunnel relies
on a local Unix socket, which does not exist there.

### If something goes wrong

| You see | What to do |
|---|---|
| `Invalid requirement: 'dsup=0.2.1'` | pip pins a version with two equals signs: `dsup==0.2.1`. |
| `pipx: command not found` | Install pipx (`brew install pipx` or `sudo apt install pipx`), run `pipx ensurepath`, then open a new terminal. |
| pip warns that a scripts folder *is not on PATH* | Add that folder to your PATH: `fish_add_path <folder>` in fish, or `export PATH="<folder>:$PATH"` in `~/.zshrc` or `~/.bashrc`. |
| pipx says *File exists at ~/.local/bin/dsup* and leaves it in place | Another `dsup` already owns that name, often a development install. `pipx install --force dsup` takes it over. |
| `dsup --version` shows an older version | Several `dsup` are on your PATH and the first one wins. `type -a dsup` lists them. Remove a leftover pip install with the `python3` next to it: `<folder>/python3 -m pip uninstall dsup`. |

## Usage

### Local

`dsup` talks to the machine's Docker socket:

```sh
dsup                     # running containers, refreshed every 2s
dsup --all               # include stopped containers
dsup --refresh 5         # refresh interval
dsup --filter api        # initial filter (start of the name or of a word in it)
```

### Remote, over SSH

Pass the host as an argument:

```sh
dsup admin@prod-eu-1     # user@host
dsup prod-eu-1           # or a ~/.ssh/config alias
dsup --disconnect prod-eu-1
```

#### Nothing runs on the server

`dsup` opens an SSH tunnel to the remote Docker socket and talks to it through
a local one:

```
ssh -fN -L ~/.dsup/<id>.sock:/var/run/docker.sock prod-eu-1
```

Note the `-N`: no remote command. This is what sets it apart from
`DOCKER_HOST=ssh://…`, which executes `docker system dial-stdio` on the far
end and therefore needs the Docker CLI installed there. Here, the socket is
all that is touched.

It also removes a limit you would hit later: docker-py caps its SSH connection
pool at 9, against 25 over a Unix socket. Log and stats streams eat through
nine quickly on a busy host.

#### You type your password once

The tunnel opens *before* the interface takes over the terminal. SSH can
therefore ask for a password, a key passphrase, or confirmation of an unknown
host — and you can answer, with no time limit.

The tunnel then outlives `dsup`. Quit, relaunch, and it starts immediately
with nothing to type, until you run `--disconnect`. A key removes the question
for good:

```sh
ssh-copy-id admin@prod-eu-1
```

Once the interface is running, no connection can ask anything: automatic
reconnections use `BatchMode` and fail cleanly rather than demanding a
password over your display.

#### Rootless Docker

The socket lives elsewhere:

```sh
dsup prod-eu-1 --remote-socket /run/user/1000/docker.sock
```

> **Security** — the local socket grants full control of the remote daemon,
> which is equivalent to root on that server. `~/.dsup/` is created with `0700`
> permissions for that reason. This is also why an SSH tunnel is the minimum
> acceptable exposure, and why port 2375 should never be open.

## In the browser

For people who would rather click than type a command, `dsup` also runs in a
Chrome tab. The toolbar button asks for a host, a user and an SSH password,
and opens the usual `dsup` screen — keys, mouse and colors included.

### Setup, once

1. Install the browser mode:

   ```sh
   dsup --install-web
   ```

2. In Chrome, open `chrome://extensions`, turn on **Developer mode** (top
   right), click **Load unpacked** and pick `~/.dsup/web/extension`. The folder
   is hidden: in the macOS file dialog, `⌘⇧G` lets you type its path.
3. Pin **dsup** from the puzzle-piece menu of the toolbar.
4. Click the button, enter the host, the user and the password: `dsup` opens in
   a new tab.

The extension is loaded from your disk rather than from the Chrome Web Store,
which is why Developer mode is needed. Chrome 137 or newer is required (for
WebAssembly JSPI); Edge, Brave, Chromium, Vivaldi and Arc receive the bridge's
registration too. `dsup --uninstall-web` removes it all.

### Updates

`pipx upgrade dsup`, then open a new tab: nothing else. `pip` cannot run code
at install time, but each time the popup or a tab opens, Chrome starts
`dsup.bridge`, which first brings the extension in line with the installed
`dsup` — only the files that changed are rewritten. Only a new unkernel
version, which has to be downloaded, asks for `dsup --install-web` again; the
tab says so.

### Which dsup the browser runs

`dsup --install-web` records the Python of the `dsup` you ran it with. Chrome
starts the bridge with that Python, and the tab runs that installation's
`dsup`. Updates reach the browser from that installation, and only from it.

So if you have more than one — a pipx install and a development venv, for
example — run `--install-web` with the one you want in the browser:

```sh
~/.local/bin/dsup --install-web     # the pipx install
cat ~/.dsup/web/dsup-bridge         # its exec line names the Python in use
```

Mind an activated venv: it puts its own `dsup` first on your PATH, so a plain
`dsup --install-web` run inside it points the browser at the venv. After a
switch, Chrome needs nothing: the extension stays in the same folder, and the
next tab runs the installation you chose.

### How it works

```
Chrome tab ── unkernel (Linux in WebAssembly, Alpine) ── python3 -m dsup user@host
                     │  guest TCP
                     ▼
            dsup.bridge (native messaging) ── ssh ──▶ your server
```

- **The terminal is real Linux.** [unkernel](https://github.com/pithings/unkernel)
  boots Alpine inside the page; the first launch installs Python, Textual,
  docker-py and OpenSSH from Alpine's packages (once — they are kept in the
  browser's storage), then runs the very `dsup` installed on your machine.
- **The network goes through `dsup` itself.** A browser cannot open TCP
  sockets, so Chrome starts `dsup.bridge` — a native-messaging host registered
  by `--install-web` — for as long as the tab is open. Nothing listens on a
  port, no daemon outlives the tab, no third-party proxy sees the traffic, and
  only the `dsup` extension may start it.
- **The password stays in the browser.** It is handed to `ssh` through
  `SSH_ASKPASS`, answered by the page itself, never written to disk and never
  sent anywhere but the SSH session, which is encrypted end to end from the
  tab to the server. A refused password or an unknown host key is asked in the
  page.
- **`localhost` means your machine.** A host of `localhost` reaches your
  computer's loopback (a Vagrant box, colima, an SSH container on
  `127.0.0.1:2222`), not the Linux inside the tab.
- Everything downloaded by `--install-web` — unkernel, its Alpine image,
  xterm.js — is pinned by version and SHA-256 in `dsup/web.py`; a mismatch is
  refused.

## Keyboard shortcuts

| Key | Main screen | | Key | Detail screen |
|---|---|---|---|---|
| `↓` / `↑` | next / previous row | | `↓` / `↑` | scroll (or `j`/`k`) |
| `PgDn` / `PgUp` | one screen down / up | | `→` / `←` | scroll sideways, 8 columns (or `l`/`h`) |
| `Home` / `End` | top / bottom of list | | `$` / `0` | end of the longest line on screen / first column |
| `a`–`z`, `0`–`9`, `-` `_` `.` | filter as you type · `⌫` erases · `Esc` clears | | `PgDn` / `PgUp` | one screen down / up |
| `↵` | details and logs of the selected container | | `g` / `G` | top / bottom, G resumes follow (or `Home`/`End`) |
| `ctrl+u` | start — `↵` confirms | | `/` | search the buffer |
| `ctrl+r` | restart — `↵` confirms | | `n` / `N` | next / previous match |
| `ctrl+s` | stop — `↵` confirms | | `f` | toggle live follow |
| `ctrl+k` | kill — `↵` confirms | | `w` | toggle line wrapping |
| `ctrl+d` | rm — `↵` confirms | | `v` | select lines to copy |
| `ctrl+l` | refresh / retry now | | `↵` / `q` | back |
| `?` | show secondary keys | | | |
| `Esc` | quit (once the filter is empty) · `ctrl+c` anytime | | | |

In the list, every letter goes to the filter: typing `re` keeps the
containers whose name starts with `re`, or has a word that does —
`recette-api` and `mariadb-recette` alike, words being split on `-`, `_` and
`.`. The cursor jumps to the first match, so `↵` opens it right away. That is
why actions live on `ctrl`: typing a name can never restart or remove a
container.

The detail screen opens on the newest lines, the last 500 already loaded;
`PgUp` (`fn`+`↑` on a Mac) walks back through them a screen at a time.

Without wrapping, a line wider than the screen is cut at its edge: `→` reveals
the rest, eight columns at a time, and the top bar shows the first visible
column (`col 41`). A search scrolls sideways too, to bring the match on screen.
With wrapping on (`w`), every line fits and sideways scrolling does nothing.

Every action shows an inverted red banner first: `↵` confirms, any other key
cancels — and does nothing else, so a `ctrl` key hit by accident, followed by
more typing, never goes through. Scrolling up in the logs stops the follow; `G` or `f`
resume it.

### Copying logs

`v` in the detail screen starts a line selection on the last visible line — or on
the current match after a search. `j`/`k` extend it, `g`/`G` reach the start
or end of the buffer, `a` takes the whole buffer, `y` or `↵` copies, `Esc`
cancels. Lines are copied whole: not cut at the screen width, not split by
wrapping, and beyond what fits on screen. Follow mode resumes afterwards if it
was on.

With the mouse, drag across the logs to select text, down to the character; it
is copied as soon as you release the button. Dragging past the top or bottom
edge keeps scrolling, and the wheel or a two-finger swipe scrolls the logs up
and down. A sideways swipe, or `Shift` + wheel, scrolls them sideways in the
Chrome tab, and in terminals that report these gestures to the application.
VS Code's terminal does not: use `→`/`←` there. In the Chrome tab, the logs
follow your fingers both ways, and a quick flick goes as far as the gesture.

`dsup` handles the mouse itself rather than leaving it to the terminal: on the
alternate screen, many terminals — VS Code's among them — turn the wheel and
trackpad gestures into arrow keys, which would erase the selection and move the
cursor in the container list. To use your terminal's own selection anyway, hold
the modifier it provides: Option in iTerm2, Shift in most Linux terminals; in
VS Code on macOS, enable `terminal.integrated.macOptionClickForcesSelection`
and hold Option.

## Behavior worth knowing

- The list appears immediately; CPU and memory fill in as readings arrive (the
  first CPU sample shows `—`, since the value is a delta between two points).
- Unreachable daemon or lost connection: the screen degrades and retries every
  5s on its own (`ctrl+l` forces an attempt).
- The log buffer is capped at 2,000 lines, so a very chatty container cannot
  exhaust memory.
- Copies go to the system clipboard through `pbcopy`, `wl-copy`, `xclip` or
  `xsel`. Without one of them — typically when `dsup` itself runs inside an SSH
  session — they fall back to OSC 52, which depends on the terminal: iTerm2
  requires *Applications in terminal may access clipboard*, Terminal.app does
  not support it.
- `Ctrl-C` and `SIGTERM` restore the terminal cleanly.

## Development

```sh
git clone https://github.com/ainayves/docker-tui && cd docker-tui
python3 -m venv venv
source venv/bin/activate          # fish: source venv/bin/activate.fish
pip install -e ".[dev]"
```

Two traps hide in those four lines, and neither has anything to do with `dsup`
itself.

**Activation depends on your shell.** `venv/bin/activate` is a POSIX shell
script: fish does not share that syntax and fails on `case "$(uname)" in`. The
venv ships one script per shell — `activate.fish` for fish, `activate.csh` for
csh/tcsh, `Activate.ps1` for PowerShell. Source the one for your shell.

**`pip install -e ".[dev]"` is not optional.** Installing the dependencies
alone is not enough: `dsup` is an entry point declared in `[project.scripts]`,
and the `venv/bin/dsup` executable only exists once the package itself is
installed. Skip that step and the venv is active, `textual` and `docker` are
present, yet the command is nowhere to be found:

```
(venv) $ dsup
fish: Unknown command: dsup
```

The `-e` installs in editable mode — a link to your sources, so changes under
`dsup/` take effect without reinstalling. The `[dev]` suffix adds pytest and
mypy; without it, `python -m pytest` answers `No module named pytest`.

`requirements.txt` and `requirements-dev.txt` restate the same dependencies for
tools that expect them, but `pyproject.toml` remains the source of truth: all
three are kept in sync by hand.

With the venv activated, `dsup` is the development one, ahead of any pipx
install. Outside it, reach the development one as `./venv/bin/dsup`.

### Trying your changes in the browser

`./venv/bin/dsup --install-web` points the browser at your working copy: with
the editable install, every new tab runs your current code.
`~/.local/bin/dsup --install-web` brings it back to the released version. See
[Which dsup the browser runs](#which-dsup-the-browser-runs).

### Verifying

```sh
pytest                   # no Docker daemon, no network access
mypy                     # strict, over dsup/ and tests/
dsup --version
```

The test suite needs no containers: the Docker layer sits behind a protocol and
the tests inject a fake gateway (`FakeGateway` in `tests/conftest.py`).
`subprocess.run` is replaced everywhere `dsup/tunnel.py` shells out to `ssh`.
A suite that takes more than a few seconds is therefore a signal that some test
is attempting a real connection — watch for it when adding tests here.

CI replays all of it on Python 3.10 through 3.13 plus macOS, and additionally
checks the entry point (`dsup --version`), which the suite never exercises
since it imports `main()` directly.

### Releasing

The version lives in **exactly one place**, `dsup/__init__.py`: hatch reads it
from there, and CI refuses to publish when the tag does not match. That is the
guard that matters, because a version number consumed on PyPI can never be
reused.

```sh
# 1. bump __version__ in dsup/__init__.py
# 2. add the matching entry to CHANGELOG.md
git commit -am "version 0.2.0"
git push origin master        # code only, CI only
git tag v0.2.0
git push origin v0.2.0        # this is what publishes
```

The tag triggers `release.yml`, which replays mypy and the tests, builds,
publishes to PyPI, then creates a GitHub Release with the notes taken from the
changelog. For a consequence-free rehearsal, run the same workflow manually and
pick `testpypi` — the only dry run available before the first real upload.

The README is also the PyPI page, frozen at release time: a README change
reaches PyPI with the next version only. Images are therefore linked by
absolute `raw.githubusercontent.com` URL, since PyPI cannot resolve a
relative path into the repository.

## License

MIT — see [LICENSE](LICENSE).
