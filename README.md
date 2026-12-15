# Walkie

**Walkie — voice mode for Claude Code on your VPS.**

Talk to Claude on your phone, and have it drive the real Claude Code sessions running on your server.

Claude Code has no voice mode. The Claude app does. Walkie is a small MCP server that you
install on your own VPS. You add it to claude.ai as a custom connector, and then Claude (on the web, the
desktop app, or in voice mode on your phone) can open Claude Code in one of your projects, type a
prompt, wait for the answer, read it back to you, and ask you before it approves anything.

```
 you, talking          claude.ai / Claude app          your VPS
 ───────────   ──▶   ─────────────────────────  ──▶  ─────────────────────────────────────────────
                      custom connector (OAuth)        Caddy (HTTPS)
                                                        └─ Walkie server (user walkie)
                                                             └─ SSH, may only run the gate
                                                                  └─ herdr-core terminals (you)
                                                                       └─ claude, in ~/Projects/...
```

The sessions are ordinary, interactive Claude Code sessions in [herdr-core](https://github.com/herdrdev/herdr-core)
terminals, so you can also attach to the same session from your laptop (`hc attach <name>`) and keep
going where the voice chat left off.

## What you need

- A VPS with Ubuntu 22.04+ or Debian 12+, and root access (sudo).
- A normal Linux user on it for your projects (not root). Create one with `sudo adduser alice` if needed.
- Ports 80 and 443 open to the internet (check your cloud provider's firewall).
- A domain name pointed at the server (an A record), or nothing at all: without one, the installer uses
  a free `<your-ip>.sslip.io` name.
- A Claude plan that lets you add custom connectors, and a Claude account for Claude Code.

## Install

Run this on the VPS, with your own user and domain:

```sh
curl -fsSL https://raw.githubusercontent.com/maztohir/walkie/main/install.sh \
  | sudo bash -s -- --user alice --domain walkie.example.com
```

Or from a clone:

```sh
git clone https://github.com/maztohir/walkie.git
cd walkie
sudo ./install.sh --user alice --domain walkie.example.com
```

The installer sets up herdr-core and Claude Code for `alice`, installs the server as a systemd service,
puts Caddy in front of it with an automatic HTTPS certificate, and checks that every part answers. At
the end it prints two things you need in the next step: the **connector URL** and the **password**.

| Option | What it does |
|---|---|
| `--user NAME` | The user who owns your projects and runs Claude Code. Default: the user who ran sudo. |
| `--domain NAME` | The public host name. Leave it out to use `<your-ip>.sslip.io`. |
| `--roots A,B` | Folders in the user's home that Claude Code may open in. Default: `Projects`. |
| `--port N` | Local port of the server. Default: `8787`. |
| `--no-caddy --url https://…` | Use your own HTTPS proxy (nginx, Cloudflare Tunnel, …) instead of Caddy. Proxy it to `127.0.0.1:8787`. |
| `--no-claude` | Don't install Claude Code if it's missing. |

Then log in to Claude Code once on the server, as that user:

```sh
sudo -iu alice claude
```

Finish the login, then type `/exit`. Put your projects in `~alice/Projects/`, one folder each.

## Bring your work context to the VPS

Walkie works best when Claude Code on the VPS knows your work as well as Claude Code on your laptop
does. On a fresh VPS it doesn't: no repos, no CLAUDE.md files, no memory, no past sessions. It's like
handing your task to a new colleague on their first day. So before you rely on it, copy three things
from your laptop:

- **Your repos**, with their `CLAUDE.md` files.
- **Your Claude Code folder, `~/.claude`**: your global `CLAUDE.md`, settings, skills, agents and
  commands, plus each project's memory and session history (in `~/.claude/projects/`).
- **Anything else your projects need to run**, such as `.env` files, if you're fine with having them
  on the server.

### Use the same paths as your laptop

Claude Code keeps each project's memory and sessions in a folder named after the project's full path,
for example `~/.claude/projects/-Users-alice-Projects-my-app/`. If the project lives at
`/Users/alice/Projects/my-app` on your Mac but at `/home/alice/Projects/my-app` on the VPS, Claude Code
on the VPS won't find that memory, and you can't resume your laptop sessions there.

The simple fix is to give the VPS user the same home folder as your laptop when you create it:

```sh
sudo mkdir -p /Users
sudo adduser --home /Users/alice alice
```

Then run the installer with `--user alice`, and every path matches. If your user already exists with
`/home/alice`, you can instead rename the project folders after you copy them, for example
`-Users-alice-Projects-my-app` to `-home-alice-Projects-my-app`.

### Copy your repos

Git is the cleanest way. On the VPS, as your user:

```sh
mkdir -p ~/Projects && cd ~/Projects
git clone git@github.com:alice/my-app.git
```

Your committed `CLAUDE.md` files come along. For work you haven't committed yet, or for `.env` files
that aren't in git, rsync the folder from your laptop instead:

```sh
rsync -av --exclude node_modules --exclude .venv ~/Projects/my-app/ alice@your-vps:~/Projects/my-app/
```

### Copy `~/.claude`

From your laptop:

```sh
rsync -av --exclude .credentials.json ~/.claude/ alice@your-vps:~/.claude/
```

This leaves your login behind on purpose: log in to Claude Code on the VPS on its own
(`sudo -iu alice claude`), so each machine has its own credentials. After the copy, open
`~/.claude/settings.json` on the VPS and check for anything that only works on your laptop, such as
hooks that call macOS tools or paths to apps that aren't on the server.

### Keep them in sync

There's no live sync, so copy again when it matters: before you leave your desk, run the same rsync
commands to the VPS, and when you're back, run them the other way (swap the two paths) to bring the
VPS's memory and sessions home. For code, just commit and push on one side and pull on the other.

Try not to change the same file on both machines between two syncs, because only one of the two
changes can survive. Adding `-u` to rsync (`rsync -avu …`) helps: it skips any file that is newer on
the other side, instead of overwriting it. The commands above don't use `--delete`, so a sync never
removes files on the other side.

## Connect from claude.ai (web)

1. Open [claude.ai](https://claude.ai) and go to **Settings → Connectors**.
2. Click **Add custom connector**.
3. Give it a name, for example `Walkie`, and paste the connector URL from the installer,
   for example `https://walkie.example.com/mcp`. Leave the advanced OAuth fields empty.
4. Click **Add**, then **Connect**. A login page from your server opens. Enter the password and click
   **Allow**.

On a Team or Enterprise plan, an owner may need to add the connector in the organization settings first.

To try it, start a new chat, make sure the connector is turned on in the chat's tools menu, and ask:
*"What Claude Code sessions do I have on my server?"*

## Use it from your phone, by voice

Connectors you add on the web are available in the Claude mobile app with the same account, so there's
nothing more to set up.

1. Open the Claude app and start a new chat.
2. Check that **Walkie** is on in the chat's tools menu.
3. Tap the voice button and talk. For example:
   - *"Where were we on my-app?"* (Claude finds your recent session and offers to resume it.)
   - *"Open my-app and ask Claude Code why the login test fails."*
   - *"Is it done yet?"*
   - *"Yes, allow it."* (Claude only answers a permission question after you say so.)
   - *"Close the my-app terminal."*

Claude reads you short summaries, not code. A long task keeps running on the server while you're away;
ask again later and Claude picks up the answer.

## Optional: the Alex skill

The connector already tells Claude the basic rules (never approve on its own, keep it short in voice).
The **Alex** skill in [plugin/alex](plugin/alex/skills/work-assistant/SKILL.md) goes further: it makes
Claude act like a project manager at your keyboard, with short prompts in your own words and spoken
summaries.

To add it, build the zip on any machine with the repo:

```sh
scripts/build-plugin.sh      # writes dist/work-assistant.zip and dist/alex.zip
```

Then upload `dist/work-assistant.zip` in claude.ai under **Settings → Capabilities → Skills**. If you'd
rather not use skills, paste the text of `SKILL.md` (without the header) into a claude.ai Project's
instructions and talk to Claude inside that Project.

## The tools

| Tool | What it does |
|---|---|
| `claude_code_overview` | Open terminals and their status (idle, working, blocked, done), recent sessions, workspaces. |
| `claude_code_open` | Open Claude Code in a workspace, or resume a session by its id. |
| `claude_code_prompt` | Type a prompt, wait up to 55 seconds, and return Claude's answer from its transcript. |
| `claude_code_wait` | Keep waiting for a long turn. Returns early when Claude asks a question. |
| `claude_code_read` | The screen as plain text. |
| `claude_code_keys` | Press keys, from a fixed list (1-9, enter, esc, arrows, shift+tab, …), to answer menus. |
| `claude_code_type` | Type text and Enter even while Claude asks something. |
| `claude_code_close` | Close a terminal. The session stays saved and can be resumed. |
| `vps_shell` | Run a quick shell command in a workspace folder (60 second limit). |

## Watch the terminals yourself

Every terminal is a normal herdr-core terminal of your user. SSH in as that user, then:

```sh
hc ls                 # list them
hc attach my-app      # take over (ctrl+\ to detach)
```

If you use the Herdr desktop app, each workspace also gets its own space with a tab per terminal.

## Security

Read this before you install. Walkie gives whoever has the password a way to run Claude Code and
shell commands as your user on your server.

- **The password is the key.** The installer makes a random one. Anyone who knows it can connect. Keep
  it private, and change it if it leaks (see below).
- **OAuth tokens** are stored hashed, expire after an hour (refresh tokens after 30 days), and are only
  given to redirect addresses on `claude.ai` and `claude.com` (plus `localhost`, for the MCP inspector).
  Five wrong passwords lock the login page for 10 minutes.
- **The server runs as its own system user**, `walkie`, with systemd hardening. It reaches your
  user over SSH with a key that is pinned to one program, the gate (`app/bin/term_gate.py`), with
  `restrict,command=…` in `authorized_keys`. The key can't open a shell, a tunnel or a pty.
- **The gate** only opens folders inside your roots (default `~/Projects`), only accepts plain terminal
  names and session ids, only presses keys from a fixed list, and logs every request to
  `~/.local/state/walkie/gate.log`.
- **Claude Code's own permission prompts still apply.** Walkie never answers them by itself, and
  the instructions tell Claude to ask you first. Your Claude Code settings (permission mode, allowed
  tools) decide what runs without a question, so keep them as strict as you like.
- **`vps_shell` is real shell access as your user.** It refuses some obviously dangerous commands
  (sudo, git push, deleting the home folder, reading SSH keys and login files), but that's a guard rail
  against mistakes, not a sandbox. To turn it off:

  ```sh
  sudo -iu alice sh -c 'mkdir -p ~/.config/walkie && touch ~/.config/walkie/shell-off'
  ```

- **Tool output is filtered** for common token shapes (GitHub, GitLab, Slack, AWS, `sk-…` keys, private
  keys) and the password. Other secrets in your files could still be read back to Claude, so treat
  everything in your workspaces as visible to the chat.

Change the password:

```sh
sudo sh -c 'python3 -c "import secrets; print(secrets.token_urlsafe(18))" > /var/lib/walkie/password'
sudo cat /var/lib/walkie/password
```

The new password works at once. Already connected apps keep their tokens until they expire; to log
everyone out right away, also run `sudo rm /var/lib/walkie/oauth.json`.

## Update and uninstall

Update: run the install command again. Your password and logins stay.

Uninstall (keeps herdr-core, Claude Code, Caddy and your projects):

```sh
sudo ./uninstall.sh            # add --purge to also delete the password and logins
```

## Troubleshooting

- **The installer says HTTPS does not answer.** Check that your domain's A record points at the server
  and that ports 80 and 443 are open in your cloud firewall. Then `journalctl -u caddy -n 50`.
- **claude.ai says it can't connect.** Open `https://your-domain/` in a browser; you should see a short
  JSON message. If not, check `journalctl -u walkie -n 50`.
- **"cannot reach the terminal host" or "the terminal host gave no answer".** The SSH link is broken.
  Run the installer again; it checks the link and tells you what's wrong. An `AllowUsers` line in
  `/etc/ssh/sshd_config` that leaves out your user is a common cause.
- **A terminal opens but stays at a login screen.** Log in to Claude Code once as your user
  (`sudo -iu alice claude`).
- **"no terminal named …".** The terminal is gone, for example after a reboot. Ask Claude to resume
  the session; the session itself is saved.

## Development

The server uses only the Python standard library (3.10+). Run the tests:

```sh
cd app && python3 -m unittest discover -s tests
```

The terminal tests run the real gate against a fake herdr-core (`app/tests/fake_hc.py`), so they need
no server. To smoke-test an installed server from anywhere:

```sh
cd app
WALKIE_LIVE_URL=https://walkie.example.com WALKIE_LIVE_PASSWORD='…' \
  python3 -m unittest discover -s tests -p test_live.py -v
```

| Path | What it is |
|---|---|
| `app/server.py` | The MCP endpoint, the OAuth login and the output filter. |
| `app/tools_term.py` | The tool definitions; sends each call over SSH to the gate. |
| `app/bin/term_gate.py` | Runs as your user and drives herdr-core. The only thing the SSH key may run. |
| `app/settings.py` | Every setting, from environment variables. |
| `install.sh`, `uninstall.sh` | The installer and uninstaller. |
| `plugin/alex` | The Alex skill. |

## License

[MIT](LICENSE)
