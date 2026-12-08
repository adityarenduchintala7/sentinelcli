# SentinelCLI

A terminal UI for installing curated Ubuntu apt and snap packages.

SentinelCLI is a small Python TUI for setting up Ubuntu machines without
digging through apt search output. It keeps the catalog in one JSON file,
shows what is already installed, builds an install plan, and only runs apt or
snap after you confirm.

```text
 ▚▞ SENTINELCLI  //  UBUNTU PACKAGE CONSOLE         ◆ 3 MARKED   ● NOBLE   APT 2.8.4   SUDO LOCKED
██████──────────────────────────────────────────────────────────────────────────────────────────────
┌ CATEGORIES ────────────┐ ┌ ☠ CYBER LAB // 61 ────────────────────────────────────────────────────┐
│ ✦ ESSENTIALS        12 │ │▌[■] KeePassXC             APT    Offline password manager            █│
│▌☠ CYBER LAB         61 │ │ [ ] Nmap                  APT  ✓ Network discovery and port scanner  █│
│ ⚔ ARSENAL           21 │ │ [■] Zenmap                APT    Graphical Nmap front-end            █│
│ ⌁ WIRELESS          26 │ │ [■] Wireshark             APT    Network protocol analyzer           █│
│ ⌘ DEVELOPMENT       62 │ │ [ ] tshark                APT    Terminal network protocol analyzer  █│
│ ▣ CONTAINERS         9 │ │ [ ] tcpdump               APT  ✓ Command-line packet capture         █│
│ ⇄ NETWORKING        35 │ │ [ ] Netcat                APT  ✓ Swiss-army knife for TCP/IP         █│
│ ▷ MEDIA             32 │ │ [ ] Socat                 APT    Multipurpose relay for data streams  │
│ ▤ OFFICE            21 │ │ [ ] Masscan               APT    Very fast port scanner               │
│ ◍ INTERNET          19 │ │ [ ] Nikto                 APT    Web server vulnerability scanner     │
│ ⚙ UTILITIES         41 │ │ [ ] WhatWeb               APT    Web technology fingerprinting        │
│ ◉ GAMING            25 │ │ [ ] dirb                  APT    Web content scanner                  │
│ ⬡ VIRTUALIZATION     5 │ │ [ ] Gobuster              APT    Directory and DNS brute-forcer       │
│ ◇ EDUCATION         23 │ │ [ ] ffuf                  APT    Fast web fuzzer                      │
│ ⬢ SNAP SHELF         8 │ │ [ ] SQLMap                APT    Automatic SQL injection tool         │
│                        │ │ [ ] Hydra                 APT    Network login cracker                │
│                        │ │ [ ] John the Ripper       APT    Password cracker                     │
│                        │ │ [ ] Hashcat               APT    GPU-accelerated password recovery    │
│                        │ │ [ ] Bettercap             APT    Swiss-army knife for network attacks │
│                        │ │ [ ] Ettercap              APT    MITM attack suite                    │
│                        │ │ [ ] mitmproxy             APT    Interactive HTTPS proxy              │
└────────────────────────┘ └───────────────────────────────────────────────────────────────────────┘
█████───────────────────────────────────────────────────────────────────────────────────────────────
 ▌ KeePassXC   APT    NOT INSTALLED
   ▸ Offline password manager
 ▸ 3 marked · press i to install
 ↑↓ move  space mark  a all  i install  / search  tab pane  ? keymap  q quit
```

## Features

- 400 packages across 15 categories, all from official Ubuntu apt and snap sources.
- Browse and search the catalog, mark packages, and inspect details.
- Review the exact install plan before anything runs.
- `--dry-run`, confirmation prompts, and sudo only when a job starts.
- Truecolor, 256-colour, monochrome, and ASCII terminals.
- No dependencies outside the Python standard library.

## Requirements

- Ubuntu 22.04 / 24.04, or a compatible Debian-family system
- Python **3.10+**
- `apt` (`apt-get`, `apt-cache`) for apt packages
- `snap` optional; snap entries are disabled when snapd is not installed
- A terminal of at least **68 × 17** for the TUI

## Quick start

From this checkout:

```sh
./bin/sentinelcli                 # open the console
./bin/sentinelcli list -c cyber   # browse without the TUI
./bin/sentinelcli info nmap
./bin/sentinelcli install --dry-run nmap code
```

To put `sentinelcli` on your `PATH` without installing anything:

```sh
make link
```

This creates `~/.local/bin/sentinelcli`. Make sure that directory is on
`PATH`; for zsh, add this to `~/.zshrc` and open a new terminal:

```sh
export PATH="$HOME/.local/bin:$PATH"
```

Or install it as a Python package with [pipx](https://pipx.pypa.io/):

```sh
pipx install .
```

You can also run the module directly:

```sh
python3 -m sentinelcli preview --plain
```

## The TUI

Start it with `sentinelcli` or `sentinelcli tui`. The TUI browses the curated
catalog; use the CLI to install an arbitrary apt package by name.

| Key | Action |
| --- | --- |
| `↑` `↓` / `j` `k` | Move through categories or packages |
| `←` `→` / `tab` | Switch between the category pane and the package pane |
| `space` | Mark / unmark a package |
| `a` | Mark every installable package in view |
| `c` | Clear all marks |
| `i` or `enter` | Open the install plan for the marked packages |
| `enter` | Start the install from the plan (after review) |
| `/` | Filter the whole catalog |
| `esc` | Clear the filter, or step back |
| `r` | Refresh installed state and apt availability |
| `u` | Refresh apt package indexes (uses sudo) |
| `?` | Show the keymap |
| `q` | Quit |
| `ctrl-l` | Repaint the screen |
| mouse | Click a category or package; click again to mark |

Nothing runs until you review the plan and press `enter`. During a job,
`ctrl-c` does not interrupt `dpkg`; let it finish and inspect the summary.

### Visual modes

The UI paints its own near-black canvas. It uses truecolour when
`COLORTERM=truecolor`, otherwise xterm-256 colours. Monochrome keeps
bold/dim/underline cues without colour.

```sh
./bin/sentinelcli --theme mono
./bin/sentinelcli --ascii
./bin/sentinelcli --no-color
./bin/sentinelcli preview --theme mono --ascii --plain
```

`NO_COLOR`, `SENTINELCLI_THEME=mono`, and `SENTINELCLI_ASCII=1` do the same via
the environment. The static preview is useful for testing layout without a TTY:

```sh
./bin/sentinelcli preview --demo --width 100 --height 30
./bin/sentinelcli preview --plain --demo > /tmp/sentinelcli.txt
./bin/sentinelcli preview --query wireshark
```

## CLI

```text
sentinelcli [global options] <command> [args...]

tui        open the interactive console (default when no command is given)
list       list catalog packages, optionally by category
search     search the curated catalog; optionally search the apt index
info       show package details, availability, and install/remove commands
install    plan, confirm, and install apt or snap packages
remove     plan, confirm, and remove installed packages
update     refresh apt package indexes
doctor     diagnose apt, snap, sudo, indexes, and the catalog
preview    render the TUI to stdout without a TTY
```

Examples:

```sh
sentinelcli list -c development
sentinelcli list --installed
sentinelcli list --json
sentinelcli search password
sentinelcli search --apt ffuf
sentinelcli info code
sentinelcli info --json nmap
sentinelcli install nmap wireshark
sentinelcli install --update nmap
sentinelcli install -n code
sentinelcli remove -n firefox
sentinelcli update --dry-run
sentinelcli doctor --json
```

Global options can appear anywhere:

```text
--theme sentinel|mono    colour theme
--no-color               prefer the monochrome theme
--ascii                  force ASCII box drawing
--version                print the version
```

### Safety model

- SentinelCLI only runs `apt-get` and `snap`. It never adds repositories, keys,
  PPAs, or third-party sources.
- `install` and `remove` print the plan and ask for confirmation, unless
  `--yes` is given. Non-interactive stdin is refused without `--yes`.
- `--dry-run` prints the plan and exits before sudo or package manager calls.
- sudo is checked with `sudo -n true`; if a password is needed, a normal
  `sudo -v` prompt appears only after the plan is accepted.
- apt runs with `DEBIAN_FRONTEND=noninteractive` and
  `--force-confdef --force-confold`, so existing configuration files are kept
  and dpkg prompts do not hang the UI.
- Child output is stripped of ANSI escapes and control characters before it is
  rendered. Full logs live under
  `${XDG_STATE_HOME:-~/.local/state}/sentinelcli/logs/`.
- The catalog is validated at load time; package names are checked before any
  raw apt name reaches apt-cache or apt-get.

## Catalog

The catalog is [`sentinelcli/data/catalog.json`](sentinelcli/data/catalog.json).
It is validated for unique IDs, unique apt/snap targets, known categories, and
safe package names.

Arsenal and Wireless cover security and radio tools that ship in Ubuntu.
Arch-only packages, PPAs, and source builds are left out.

| Category | Packages | Focus |
| --- | ---: | --- |
| Essentials | 12 | First-boot tools |
| Cyber Lab | 61 | Recon, exploitation, forensics |
| Arsenal | 21 | Ubuntu-native red-team classics |
| Wireless | 26 | Wi-Fi auditing, SDR and radio |
| Development | 62 | Compilers, runtimes, editors |
| Containers | 9 | Docker, Podman, Kubernetes tooling |
| Networking | 35 | Diagnostics, IDS and network utilities |
| Media | 32 | Audio, video, images |
| Office | 21 | Documents and productivity |
| Internet | 19 | Browsers, chat, downloads |
| Utilities | 41 | Files, disks, system tools |
| Gaming | 25 | Stores, emulators, tools |
| Virtualization | 5 | VMs and machine emulation |
| Education | 23 | Learning and science |
| Snap Shelf | 8 | Classic snap-only applications |

Installability is checked against your current apt indexes. If a package was
added to Ubuntu after your last index refresh, run `sentinelcli update` or use
`sentinelcli install --update <package>`.

`SENTINELCLI_CATALOG=/path/to/catalog.json` can point at an alternate catalog
with the same schema.

## Development

```sh
make check          # compile, then run the unit tests
make smoke          # drive the real TUI in a pseudo-terminal and quit cleanly
make preview        # render the UI at 100 × 30
```

The tests cover catalog integrity, search resolution, apt policy parsing,
command construction, install/remove plans, operation events, log sanitising,
CLI dry-runs, every TUI view, key parsing, mouse input, terminal fallbacks, and
contrast ratios.

Manual checks:

```sh
./bin/sentinelcli preview --plain --demo
./bin/sentinelcli install --dry-run nmap code
./bin/sentinelcli remove --dry-run firefox
./bin/sentinelcli doctor
./bin/sentinelcli                 # then browse, search, mark, and review
```

## Project layout

```text
bin/sentinelcli          executable checkout launcher
sentinelcli/
  cli.py                 argument parsing and scriptable commands
  tui.py                 full-screen app, views, input, fake-terminal preview
  theme.py               palette, glyphs, cell renderer
  catalog.py             catalog model, validation, search, resolver
  system.py              detection, sudo, plans, command execution
  util.py                text, paths, sanitising
  data/catalog.json      curated package catalog
tests/
  test_*.py              unit tests
  pty_smoke.py           real pseudo-terminal smoke test
```

## Limitations

- SentinelCLI targets Ubuntu and compatible Debian-family distributions. It
  displays other distributions as unsupported and will not pretend apt is
  present.
- Package availability is only as fresh as the apt indexes.
- There is no rollback: `apt-get` and `snap` remain the source of truth.
- The TUI requires an interactive TTY and a reasonably large window. Use the
  CLI or `sentinelcli preview` in narrow or headless environments.
- The catalog is opinionated. Free-form apt names are accepted by the CLI only
  after an `apt-cache` existence check.
