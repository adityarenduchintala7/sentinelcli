"""Drive the real TUI through a pseudo-terminal and verify it exits cleanly.

This is deliberately separate from the unit tests: it needs forkpty and a real
terminal size, and should be run on a workstation rather than in a dumb CI
runner. Exits non-zero on failure.
"""

from __future__ import annotations

import fcntl
import os
import pty
import select
import signal
import struct
import sys
import termios
import time


def main() -> int:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    executable = os.path.join(root, "bin", "sentinelcli")
    env = {
        **os.environ,
        "TERM": "xterm-256color",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "COLORTERM": "truecolor",
        "XDG_STATE_HOME": os.path.join("/tmp", "sentinelcli-pty-state"),
    }
    pid, fd = pty.fork()
    if pid == 0:  # child
        os.chdir(root)
        os.execvpe(executable, [executable], env)

    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
    output = bytearray()
    seen = 0
    sent: list[bytes] = []
    phases = [
        (b"CATEGORIES", b"/nmap\r"),
        (b"SEARCH //", b"?"),
        (b"KEYMAP // PRESS ANY KEY", b"xq"),
    ]
    deadline = time.monotonic() + 10
    status = None
    try:
        while time.monotonic() < deadline and len(sent) < len(phases):
            try:
                ready, _, _ = select.select([fd], [], [], 0.2)
            except InterruptedError:
                continue
            if ready:
                try:
                    chunk = os.read(fd, 65536)
                except OSError:
                    break
                if not chunk:
                    break
                output.extend(chunk)
            marker, keys = phases[len(sent)]
            if marker in output[seen:]:
                seen = len(output)
                os.write(fd, keys)
                sent.append(keys)
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                break
        # Let the app consume xq and exit.
        while time.monotonic() < deadline:
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                break
            try:
                ready, _, _ = select.select([fd], [], [], 0.2)
            except InterruptedError:
                continue
            if ready:
                try:
                    output.extend(os.read(fd, 65536))
                except OSError:
                    break
    finally:
        if status is None:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            _, status = os.waitpid(pid, 0)
        os.close(fd)

    text = output.decode("utf-8", "replace")
    if len(sent) < len(phases):
        print(f"pty smoke: only {len(sent)} phases completed", file=sys.stderr)
        return 1
    if "SEARCH //" not in text:
        print("pty smoke: search view never painted", file=sys.stderr)
        return 1
    if "KEYMAP // PRESS ANY KEY" not in text:
        print("pty smoke: keymap never painted", file=sys.stderr)
        return 1
    if not os.WIFEXITED(status) or os.WEXITSTATUS(status) != 0:
        print(f"pty smoke: non-zero exit status {status}", file=sys.stderr)
        return 1
    if "\x1b[?1049l" not in text:
        print("pty smoke: alternate screen was not restored", file=sys.stderr)
        return 1
    print(f"pty smoke: OK · {len(output)} bytes · browse, search, keymap, clean exit")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
