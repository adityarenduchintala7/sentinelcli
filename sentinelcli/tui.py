"""SentinelCLI's interactive terminal interface.

The UI is intentionally dependency-free: raw termios input, a cell-based
renderer and ANSI truecolour (with 256-colour and monochrome fallbacks).
"""

from __future__ import annotations

import os
import queue
import re
import select
import shutil
import signal
import sys
import termios
import threading
import time
import tty
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from .catalog import Catalog, Package
from .system import (
    Operation,
    Snapshot,
    auth_sudo,
    detect,
    plan_install,
    plan_update,
    run_operations,
)
from .theme import ASCII_GLYPHS, Glyphs, Palette, Screen, Style, get_palette, unicode_ok
from .util import new_log_path, shorten

MIN_W = 68
MIN_H = 17

MOUSE_RE = re.compile(r"\x1b\[<(\d+);(\d+);(\d+)([Mm])")


@dataclass(frozen=True)
class Key:
    name: str
    char: str = ""
    x: int = 0
    y: int = 0
    button: int = 0
    release: bool = False


_SEQ = [
    ("\x1b[Z", "shift_tab"),
    ("\x1b[5~", "pgup"), ("\x1b[6~", "pgdn"),
    ("\x1b[3~", "delete"),
    ("\x1b[H", "home"), ("\x1b[F", "end"),
    ("\x1bOH", "home"), ("\x1bOF", "end"),
    ("\x1b[1~", "home"), ("\x1b[7~", "home"),
    ("\x1b[4~", "end"), ("\x1b[8~", "end"),
    ("\x1b[A", "up"), ("\x1bOA", "up"),
    ("\x1b[B", "down"), ("\x1bOB", "down"),
    ("\x1b[C", "right"), ("\x1bOC", "right"),
    ("\x1b[D", "left"), ("\x1bOD", "left"),
]


def parse_keys(data: bytes) -> list[Key]:
    text = data.decode("utf-8", "ignore")
    keys: list[Key] = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\x1b":
            mouse = MOUSE_RE.match(text, i)
            if mouse:
                b, x, y = (int(mouse.group(n)) for n in (1, 2, 3))
                release = mouse.group(4) == "m"
                name = "mouse"
                if b == 64:
                    name = "wheel_up"
                elif b == 65:
                    name = "wheel_down"
                keys.append(Key(name, x=x, y=y, button=b, release=release))
                i = mouse.end()
                continue
            matched = False
            for seq, name in _SEQ:
                if text.startswith(seq, i):
                    keys.append(Key(name))
                    i += len(seq)
                    matched = True
                    break
            if matched:
                continue
            # CSI with modifiers such as ESC[1;5A
            mod = re.match(r"\x1b\[[0-9;]*([ABCDHF])", text[i:])
            if mod:
                names = {"A": "up", "B": "down", "C": "right", "D": "left",
                         "H": "home", "F": "end"}
                keys.append(Key(names[mod.group(1)]))
                i += mod.end()
                continue
            keys.append(Key("esc"))
            i += 1
            continue
        if ch in "\r\n":
            keys.append(Key("enter"))
        elif ch == "\t":
            keys.append(Key("tab"))
        elif ch in "\x7f\x08":
            keys.append(Key("backspace"))
        elif ch == "\x03":
            keys.append(Key("ctrl_c"))
        elif ch == "\x15":
            keys.append(Key("ctrl_u"))
        elif ch == "\x0c":
            keys.append(Key("ctrl_l"))
        elif ch == " ":
            keys.append(Key("space", " "))
        elif ord(ch) < 32:
            keys.append(Key("ctrl", ch))
        else:
            keys.append(Key("char", ch))
        i += 1
    return keys


class Terminal:
    def __init__(self) -> None:
        self.fd = sys.stdin.fileno()
        self.saved: list | None = None
        self.in_screen = False

    @staticmethod
    def _write(text: str) -> None:
        sys.stdout.write(text)
        sys.stdout.flush()

    def _raw_on(self) -> None:
        if self.saved is None:
            self.saved = termios.tcgetattr(self.fd)
            tty.setraw(self.fd)

    def _raw_off(self) -> None:
        if self.saved is not None:
            try:
                termios.tcsetattr(self.fd, termios.TCSADRAIN, self.saved)
            finally:
                self.saved = None

    def enter(self) -> None:
        self._raw_on()
        self._write("\x1b[?1049h\x1b[?25l\x1b[2J\x1b[H"
                    "\x1b[?1000h\x1b[?1006h")
        self.in_screen = True

    def leave(self) -> None:
        if self.in_screen:
            self._write("\x1b[?1000l\x1b[?1006l\x1b[?25h\x1b[?1049l")
            self.in_screen = False
        self._raw_off()

    def message(self, text: str) -> None:
        self._write(text)


class App:
    def __init__(
        self,
        catalog: Catalog,
        snapshot: Snapshot,
        *,
        palette: Palette | None = None,
        glyphs: Glyphs | None = None,
        category: str = "cyber",
        demo: bool = False,
    ) -> None:
        self.catalog = catalog
        self.snapshot = snapshot
        self.palette = palette or get_palette("sentinel")
        self.g = glyphs or (Glyphs() if unicode_ok() else ASCII_GLYPHS)
        self.unicode = self.g is not ASCII_GLYPHS
        self.term: Terminal | None = None
        self.running = True
        self.dirty = True
        self.force_clear = False
        self.resized = False

        self.category_ids = [c.id for c in catalog.categories]
        self.cat_index = self.category_ids.index(category) if category in self.category_ids else 0
        self.pkg_index = 0
        self.pkg_offset = 0
        self.cat_offset = 0
        self.focus = "packages"
        self.query = ""
        self.search_editing = False
        self.selected: set[str] = set()
        self.message = ""
        self.message_kind = "info"

        self.view = "browse"
        self.help_return = "browse"
        self.review_offset = 0
        self.summary_offset = 0
        self.spinner_index = 0
        self.confirm_update = False

        self.operations: list[Operation] = []
        self.results: dict[int, dict] = {}
        self.run_index: int | None = None
        self.run_current = ""
        self.run_lines: deque[str] = deque(maxlen=2000)
        self.started_at = 0.0
        self.finished_at = 0.0
        self.job_kind = "install"
        self.log_path: str | None = None
        self.worker_done = False
        self.worker: threading.Thread | None = None
        self.events: queue.Queue[dict] = queue.Queue()
        self.geom: dict | None = None

        if demo:
            for pkg in self.catalog.packages_in(self.current_category().id)[:4]:
                if self.snapshot.is_available(pkg) and not self.snapshot.is_installed(pkg):
                    self.selected.add(pkg.id)

    # -- helpers ----------------------------------------------------------
    def style(self, fg: str | None = None, bg: str | None = None, **kw) -> Style:
        return self.palette.style(fg, bg, **kw)

    def current_category(self):
        return self.catalog.categories[self.cat_index]

    def visible_packages(self) -> list[Package]:
        if self.query:
            return self.catalog.search(self.query)
        return self.catalog.packages_in(self.current_category().id)

    def current_package(self) -> Package | None:
        packages = self.visible_packages()
        if not packages:
            return None
        self.pkg_index = max(0, min(self.pkg_index, len(packages) - 1))
        return packages[self.pkg_index]

    def selected_packages(self) -> list[Package]:
        return [pkg for pkg in self.catalog.packages if pkg.id in self.selected]

    def selectable(self, pkg: Package) -> bool:
        return self.snapshot.is_available(pkg) and not self.snapshot.is_installed(pkg)

    def toast(self, text: str, kind: str = "info") -> None:
        self.message = text
        self.message_kind = kind
        self.dirty = True

    # -- navigation -------------------------------------------------------
    def _set_category(self, index: int) -> None:
        index = max(0, min(index, len(self.catalog.categories) - 1))
        if index != self.cat_index or self.query:
            self.cat_index = index
            self.query = ""
            self.search_editing = False
            self.pkg_index = 0
            self.pkg_offset = 0
            self.message = ""
        self.focus = "categories"
        self.dirty = True

    def _move_category(self, delta: int) -> None:
        if self.query:
            self.query = ""
            self.search_editing = False
        index = max(0, min(self.cat_index + delta, len(self.catalog.categories) - 1))
        if index != self.cat_index:
            self.cat_index = index
            self.pkg_index = 0
            self.pkg_offset = 0
            self.message = ""
        self.dirty = True

    def _move_package(self, delta: int) -> None:
        packages = self.visible_packages()
        if not packages:
            return
        self.pkg_index = max(0, min(self.pkg_index + delta, len(packages) - 1))
        self.dirty = True

    def _toggle_current(self) -> None:
        pkg = self.current_package()
        if pkg is None:
            return
        if self.snapshot.is_installed(pkg):
            self.toast(f"{pkg.name} is already installed", "warn")
            return
        if not self.snapshot.is_available(pkg):
            self.toast(f"{pkg.name} is not available in apt sources", "error")
            return
        if pkg.id in self.selected:
            self.selected.remove(pkg.id)
            self.toast(f"unmarked {pkg.name}", "info")
        else:
            self.selected.add(pkg.id)
            self.toast(f"marked {pkg.name} {self.g.dot} {len(self.selected)} total", "ok")

    def _mark_all(self) -> None:
        added = 0
        for pkg in self.visible_packages():
            if self.selectable(pkg) and pkg.id not in self.selected:
                self.selected.add(pkg.id)
                added += 1
        scope = "filter" if self.query else self.current_category().name
        if added:
            self.toast(f"marked {added} {scope} packages", "ok")
        else:
            self.toast(f"nothing new to mark in {scope}", "info")

    def _clear_marks(self) -> None:
        if self.selected:
            count = len(self.selected)
            self.selected.clear()
            self.toast(f"cleared {count} marked packages", "info")
        else:
            self.toast("nothing is marked", "info")

    def _query_changed(self) -> None:
        self.pkg_index = 0
        self.pkg_offset = 0
        self.focus = "packages"
        self.dirty = True

    def _refresh(self, announce: bool = True) -> None:
        if announce:
            self.toast(f"scanning apt + snap packages{self.g.ellipsis}", "info")
            self.draw(force=True)
        try:
            self.snapshot = detect(self.catalog)
        except Exception as exc:  # keep the UI usable
            self.toast(f"refresh failed: {exc}", "error")
            return
        if announce:
            if self.snapshot.apt_checked:
                self.toast("package state refreshed", "ok")
            else:
                self.toast("refreshed, but apt availability is unknown", "warn")
        self.dirty = True

    def _open_help(self) -> None:
        if self.view != "help":
            self.help_return = self.view
            self.view = "help"
            self.dirty = True

    # -- actions ----------------------------------------------------------
    def _authenticate(self) -> bool:
        if self.snapshot.is_root:
            return True
        # Verify the ticket instead of trusting a snapshot taken at startup.
        if auth_sudo(self.snapshot, interactive=False):
            return True
        if not self.snapshot.sudo_available:
            self.toast("sudo is not installed; cannot elevate", "error")
            return False
        assert self.term is not None
        self.term.leave()
        self.term.message(
            "\n  \x1b[1mSentinelCLI\x1b[0m  //  PRIVILEGE CHECK\n"
            "  apt needs administrator rights. A sudo prompt may appear.\n\n"
        )
        ok = auth_sudo(self.snapshot, interactive=True)
        if ok:
            self.term.message(f"  access granted. returning to SentinelCLI{self.g.ellipsis}\n")
        else:
            self.term.message(f"  access denied. returning to SentinelCLI{self.g.ellipsis}\n")
        self.term.enter()
        self.force_clear = True
        self.dirty = True
        if not ok:
            self.toast("sudo authentication failed", "error")
        return ok

    def _start_job(self, operations: list[Operation], kind: str) -> None:
        self.job_kind = kind
        self.operations = operations
        self.results = {}
        self.run_lines.clear()
        self.run_index = None
        self.run_current = ""
        self.worker_done = False
        self.spinner_index = 0
        self.log_path = None
        runnable = [op for op in operations if op.command]
        if runnable and not self._authenticate():
            return
        self.view = "run"
        self.started_at = time.monotonic()
        self.finished_at = 0.0
        self.summary_offset = 0
        self.message = ""
        self.dirty = True
        if not runnable:
            for index, op in enumerate(operations):
                self.results[index] = {
                    "status": "skipped" if op.skip else "ok",
                    "detail": op.skip or "nothing to do",
                }
            self.view = "summary"
            self.finished_at = time.monotonic()
            return
        self.log_path = None
        try:
            self.log_path = str(new_log_path("install"))
        except OSError:
            pass
        self.worker = threading.Thread(
            target=run_operations,
            args=(operations, self.events.put),
            kwargs={"log_path": Path(self.log_path) if self.log_path else None},
            daemon=True,
        )
        try:
            self.worker.start()
        except RuntimeError as exc:
            self.view = "browse"
            self.toast(f"could not start install: {exc}", "error")

    def _start_install(self) -> None:
        packages = self.selected_packages()
        if not packages:
            self.toast("nothing is marked yet", "warn")
            return
        if any(pkg.source == "apt" for pkg in packages) and not self.snapshot.apt_version:
            self.toast("apt-get is not available on this system", "error")
            return
        if any(pkg.is_snap for pkg in packages) and not self.snapshot.snap_version:
            self.toast(f"snap is not installed {self.g.dot} unmark snap packages or install snapd", "error")
            return
        operations = plan_install(packages, self.snapshot)
        self._start_job(operations, "install")
        if self.view not in ("run", "summary"):
            self.view = "review"
            self.dirty = True

    def _start_update(self) -> None:
        if not self.snapshot.apt_version:
            self.toast("apt is not available on this system", "error")
            return
        if not self.confirm_update:
            self.confirm_update = True
            self.toast(f"press u again to refresh apt indexes with sudo {self.g.dot} esc cancels", "warn")
            return
        self.confirm_update = False
        self._start_job(plan_update(self.snapshot), "update")

    # -- event pump -------------------------------------------------------
    def _drain_events(self) -> None:
        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                return
            kind = event.get("type")
            if kind == "start":
                self.run_index = event.get("index")
                self.run_current = event.get("label") or ""
                self.dirty = True
            elif kind == "line":
                self.run_lines.append(event.get("text", ""))
                self.dirty = True
            elif kind == "result":
                self.results[event["index"]] = {
                    "status": event.get("status"),
                    "detail": event.get("detail", ""),
                }
                self.dirty = True
            elif kind == "fatal":
                self.message = f"install error: {event.get('text', 'unknown error')}"
                self.message_kind = "error"
                self.dirty = True
            elif kind == "done":
                self.worker_done = True
                if event.get("log"):
                    self.log_path = event["log"]
                if self.view == "run":
                    self.view = "summary"
                    self.finished_at = time.monotonic()
                    self.summary_offset = 0
                self.dirty = True

    # -- input ------------------------------------------------------------
    def handle(self, key: Key) -> None:
        if key.name == "ctrl_c":
            if self.view == "run":
                return  # never interrupt dpkg from SentinelCLI
            if self.view == "help":
                self.view = self.help_return
                self.dirty = True
                return
            self.running = False
            return
        if key.name == "ctrl_l":
            self.force_clear = True
            self.dirty = True
            return
        if key.name in ("mouse", "wheel_up", "wheel_down"):
            self._handle_mouse(key)
            return
        if self.view == "help":
            self.view = self.help_return
            self.dirty = True
            return
        if self.view == "run":
            return
        if self.view == "summary":
            self._handle_summary_key(key)
            return
        if self.view == "review":
            self._handle_review_key(key)
            return
        self._handle_browse_key(key)

    def _handle_browse_key(self, key: Key) -> None:
        if self.confirm_update and not (
                key.name == "char" and key.char == "u" and not self.search_editing):
            self.confirm_update = False
            self.message = ""
        if self.search_editing:
            if key.name == "char":
                if key.char.isprintable() and len(self.query) < 64:
                    self.query += key.char
                    self._query_changed()
            elif key.name == "space":
                if len(self.query) < 64:
                    self.query += " "
                    self._query_changed()
            elif key.name == "backspace":
                self.query = self.query[:-1]
                self._query_changed()
                if not self.query:
                    self.search_editing = False
            elif key.name == "ctrl_u":
                self.query = ""
                self.search_editing = False
                self._query_changed()
            elif key.name == "esc":
                self.query = ""
                self.search_editing = False
                self._query_changed()
            elif key.name == "enter":
                self.search_editing = False
                self.dirty = True
            elif key.name == "up":
                self._move_package(-1)
            elif key.name == "down":
                self._move_package(1)
            elif key.name == "pgup":
                self._move_package(-10)
            elif key.name == "pgdn":
                self._move_package(10)
            elif key.name == "home":
                self.pkg_index = 0
                self.dirty = True
            elif key.name == "end":
                packages = self.visible_packages()
                self.pkg_index = max(0, len(packages) - 1)
                self.dirty = True
            return

        if key.name == "char":
            ch = key.char
            if ch == "/":
                self.search_editing = True
                self.message = ""
                self.focus = "packages"
                self.dirty = True
            elif ch == "q":
                self.running = False
            elif ch == "?":
                self._open_help()
            elif ch == "j":
                if self.focus == "categories":
                    self._move_category(1)
                else:
                    self._move_package(1)
            elif ch == "k":
                if self.focus == "categories":
                    self._move_category(-1)
                else:
                    self._move_package(-1)
            elif ch == "h":
                self.focus = "categories"
                self.dirty = True
            elif ch == "l":
                self.focus = "packages"
                self.dirty = True
            elif ch == "g":
                if self.focus == "categories":
                    self._move_category(-self.cat_index)
                else:
                    self.pkg_index = 0
                    self.dirty = True
            elif ch == "G":
                if self.focus == "categories":
                    self._move_category(len(self.catalog.categories) - 1 - self.cat_index)
                else:
                    packages = self.visible_packages()
                    self.pkg_index = max(0, len(packages) - 1)
                    self.dirty = True
            elif ch == "a":
                self._mark_all()
            elif ch == "c":
                self._clear_marks()
            elif ch == "i":
                self._start_review()
            elif ch == "u":
                self._start_update()
            elif ch == "r":
                self._refresh()
            return

        if key.name in ("up", "down"):
            delta = -1 if key.name == "up" else 1
            if self.focus == "categories":
                self._move_category(delta)
            else:
                self._move_package(delta)
        elif key.name in ("left",):
            self.focus = "categories"
            self.dirty = True
        elif key.name in ("right",):
            self.focus = "packages"
            self.dirty = True
        elif key.name in ("tab", "shift_tab"):
            self.focus = "categories" if self.focus == "packages" else "packages"
            self.dirty = True
        elif key.name == "space":
            if self.focus == "categories":
                self.focus = "packages"
                self.dirty = True
            else:
                self._toggle_current()
        elif key.name == "enter":
            if self.focus == "categories":
                self.focus = "packages"
                self.dirty = True
            elif self.selected:
                self._start_review()
            else:
                self.toast(f"space marks packages {self.g.dot} i opens the install plan", "info")
        elif key.name == "pgup":
            if self.focus == "categories":
                self._move_category(-5)
            else:
                self._move_package(-10)
        elif key.name == "pgdn":
            if self.focus == "categories":
                self._move_category(5)
            else:
                self._move_package(10)
        elif key.name == "home":
            if self.focus == "categories":
                self._move_category(-self.cat_index)
            else:
                self.pkg_index = 0
                self.dirty = True
        elif key.name == "end":
            if self.focus == "categories":
                self._move_category(len(self.catalog.categories) - 1 - self.cat_index)
            else:
                self.pkg_index = max(0, len(self.visible_packages()) - 1)
                self.dirty = True
        elif key.name == "esc":
            if self.query:
                self.query = ""
                self.search_editing = False
                self._query_changed()
            else:
                self.focus = "categories"
                self.dirty = True

    def _start_review(self) -> None:
        if not self.selected:
            self.toast("nothing is marked yet", "warn")
            return
        self.view = "review"
        self.review_offset = 0
        self.message = ""
        self.dirty = True

    def _handle_review_key(self, key: Key) -> None:
        if key.name == "char":
            if key.char == "q":
                self.running = False
            elif key.char == "?":
                self._open_help()
            elif key.char == "j":
                self.review_offset += 1
                self.dirty = True
            elif key.char == "k":
                self.review_offset = max(0, self.review_offset - 1)
                self.dirty = True
            return
        if key.name in ("esc",):
            self.view = "browse"
            self.message = ""
            self.dirty = True
        elif key.name in ("enter",):
            self._start_install()
        elif key.name in ("up", "down"):
            self.review_offset = max(0, self.review_offset + (-1 if key.name == "up" else 1))
            self.dirty = True
        elif key.name == "pgup":
            self.review_offset = max(0, self.review_offset - 10)
            self.dirty = True
        elif key.name == "pgdn":
            self.review_offset += 10
            self.dirty = True
        elif key.name == "home":
            self.review_offset = 0
            self.dirty = True
        elif key.name == "end":
            self.review_offset = max(0, len(self.selected_packages()) - 1)
            self.dirty = True

    def _handle_summary_key(self, key: Key) -> None:
        if key.name == "char":
            if key.char == "q":
                self.running = False
            elif key.char == "?":
                self._open_help()
            elif key.char == "j":
                self.summary_offset += 1
                self.dirty = True
            elif key.char == "k":
                self.summary_offset = max(0, self.summary_offset - 1)
                self.dirty = True
            return
        if key.name in ("enter", "esc"):
            self._close_summary()
        elif key.name in ("up", "down"):
            self.summary_offset = max(0, self.summary_offset + (-1 if key.name == "up" else 1))
            self.dirty = True
        elif key.name == "pgup":
            self.summary_offset = max(0, self.summary_offset - 10)
            self.dirty = True
        elif key.name == "pgdn":
            self.summary_offset += 10
            self.dirty = True
        elif key.name == "home":
            self.summary_offset = 0
            self.dirty = True
        elif key.name == "end":
            self.summary_offset = max(0, len(self.operations) - 1)
            self.dirty = True

    def _close_summary(self) -> None:
        failed = 0
        already = 0
        if self.job_kind == "install":
            for index, op in enumerate(self.operations):
                result = self.results.get(index, {})
                status = result.get("status")
                if status == "failed":
                    failed += 1
                elif status in ("ok", "skipped"):
                    if op.package:
                        self.selected.discard(op.package.id)
                    if status == "skipped":
                        already += 1
        self.view = "browse"
        self.summary_offset = 0
        self._refresh(announce=False)
        if self.job_kind == "update":
            self.message = "apt package indexes refreshed"
            self.message_kind = "ok"
        elif failed:
            self.message = f"{failed} failed {self.g.dot} marked packages were kept for a retry"
            self.message_kind = "error"
        elif already and not any(op.command for op in self.operations):
            self.message = f"nothing to install {self.g.dot} those packages were already present"
            self.message_kind = "info"
        else:
            self.message = f"install complete {self.g.dot} all selected packages are installed"
            self.message_kind = "ok"
        self.dirty = True

    # -- mouse ------------------------------------------------------------
    def _handle_mouse(self, key: Key) -> None:
        if self.confirm_update:
            self.confirm_update = False
            self.message = ""
            self.dirty = True
        if key.name == "wheel_up" or key.name == "wheel_down":
            delta = -3 if key.name == "wheel_up" else 3
            if self.view in ("review", "summary"):
                if self.view == "review":
                    self.review_offset = max(0, self.review_offset + delta)
                else:
                    self.summary_offset = max(0, self.summary_offset + delta)
                self.dirty = True
                return
            if self.view != "browse" or not self.geom:
                return
            body = self.geom
            if body["body_top"] <= key.y - 1 < body["body_top"] + body["body_h"]:
                if key.x - 1 < body["left_w"]:
                    self.focus = "categories"
                    self._move_category(-1 if delta < 0 else 1)
                else:
                    self.focus = "packages"
                    self._move_package(delta)
            return
        if key.release or key.button != 0 or not self.geom:
            return
        if self.view != "browse":
            return
        body = self.geom
        x = key.x - 1
        y = key.y - 1
        row = y - (body["body_top"] + 1)
        if row < 0 or row >= body["body_h"] - 2:
            return
        if x < body["left_w"]:
            index = row + body["cat_offset"]
            if 0 <= index < len(self.catalog.categories):
                self._set_category(index)
        elif x > body["left_w"]:
            index = row + body["pkg_offset"]
            packages = self.visible_packages()
            if 0 <= index < len(packages):
                was_focused = self.focus == "packages" and index == self.pkg_index
                self.focus = "packages"
                self.pkg_index = index
                self.dirty = True
                if was_focused:
                    self._toggle_current()

    # -- rendering --------------------------------------------------------
    def _size(self) -> tuple[int, int]:
        if self.term is not None:
            try:
                size = os.get_terminal_size(self.term.fd)
                return size.columns, size.lines
            except OSError:
                pass
        size = shutil.get_terminal_size((100, 30))
        return size.columns, size.lines

    def draw(self, force: bool = False) -> None:
        if not self.dirty and not force:
            return
        width, height = self._size()
        frame = self.render_frame(width, height)
        prefix = "\x1b[2J" if self.force_clear else ""
        self.force_clear = False
        sys.stdout.write(prefix + frame)
        sys.stdout.flush()
        self.dirty = False

    def render_frame(self, width: int | None = None, height: int | None = None) -> str:
        if width is None or height is None:
            width, height = self._size()
        width = max(1, width)
        height = max(1, height)
        self.geom = None
        screen = Screen(width, height, self.palette, self.g)
        screen.fill(self.style(bg="canvas"))
        if width < MIN_W or height < MIN_H:
            self._render_tiny(screen, width, height)
            return screen.render()
        subtitle = {
            "browse": "UBUNTU PACKAGE CONSOLE",
            "review": "INSTALL PLAN",
            "run": "INSTALL IN PROGRESS",
            "summary": "INSTALL RESULT",
            "help": "KEYMAP",
        }.get(self.view, "UBUNTU PACKAGE CONSOLE")
        self._render_header(screen, width, subtitle)
        if self.view == "browse":
            self._render_browse(screen, width, height)
        elif self.view == "review":
            self._render_review(screen, width, height)
        elif self.view == "run":
            self._render_run(screen, width, height)
        elif self.view == "summary":
            self._render_summary(screen, width, height)
        elif self.view == "help":
            self._render_help(screen, width, height)
        self._render_footer(screen, width, height)
        return screen.render()

    def _render_tiny(self, screen: Screen, width: int, height: int) -> None:
        if width < 12 or height < 5:
            screen.put(0, 0, "SentinelCLI: terminal too small", self.style(fg="red", bold=True))
            return
        box_w = min(width - 2, 60)
        box_h = min(height - 2, 8)
        x = (width - box_w) // 2
        y = (height - box_h) // 2
        screen.box(x, y, box_w, box_h, title="TERMINAL TOO SMALL",
                   border=self.style(fg="red"), title_style=self.style(fg="red", bold=True))
        lines = [
            f"need {MIN_W} x {MIN_H} {self.g.dot} have {width} x {height}",
            "resize the window or use: sentinelcli list / sentinelcli install",
        ]
        for i, line in enumerate(lines):
            screen.put(x + 2, y + 2 + i, self._clip(line, box_w - 4), self.style(fg="muted"))
        screen.put(x + 2, y + box_h - 2, "q quit", self.style(fg="cyan", bold=True))

    def _clip(self, text: str, limit: int) -> str:
        return shorten(text, limit, self.g.ellipsis)

    def _put_chip(self, screen: Screen, x: int, y: int, text: str,
                  fg: str, bg: str, *, bold: bool = True) -> int:
        return screen.put(x, y, f" {text} ",
                          self.style(fg=fg, bg=bg, bold=bold))

    def _chip_row(self, screen: Screen, x: int, y: int,
                  chips: list[tuple[str, str, str]], limit: int) -> int:
        for text, fg, bg in chips:
            if x + len(text) + 2 > limit:
                break
            x = self._put_chip(screen, x, y, text, fg, bg)
            x += 1
        return x

    def _header_chips(self, compact: bool = False):
        marked = (f"{self.g.diamond} {len(self.selected)} MARKED" if self.selected else "")
        codename = self.snapshot.codename.upper() or "LINUX"
        apt = self.snapshot.apt_version
        privilege = self.snapshot.privilege_label
        if not compact:
            chips = []
            if marked:
                chips.append((marked, "magenta", "chip_magenta"))
            chips.append((f"{self.g.bullet} {codename}", "cyan", "chip_cyan"))
            if apt:
                chips.append((f"APT {apt}", "ice", "chip_violet"))
            chips.append((privilege, "lime" if "CACHED" in privilege or privilege == "ROOT"
                          else "amber",
                          "chip_lime" if "CACHED" in privilege or privilege == "ROOT"
                          else "chip_amber"))
            return chips
        chips = []
        if self.selected:
            chips.append((f"{self.g.diamond} {len(self.selected)}", "magenta",
                          "chip_magenta"))
        chips.append((f"{self.g.bullet} {codename}", "cyan", "chip_cyan"))
        short_priv = {
            "SUDO LOCKED": "LOCKED",
            "SUDO CACHED": "CACHED",
            "NO SUDO": "NO SUDO",
            "ROOT": "ROOT",
        }.get(privilege, privilege)
        chips.append((short_priv, "lime" if "CACHED" in privilege or privilege == "ROOT"
                      else "amber",
                      "chip_lime" if "CACHED" in privilege or privilege == "ROOT"
                      else "chip_amber"))
        return chips

    def _render_header(self, screen: Screen, width: int, subtitle: str) -> None:
        x = 1
        x = screen.put(x, 0, self.g.brand, self.style(fg="magenta", bold=True))
        x = screen.put(x, 0, self.g.brand_alt, self.style(fg="cyan", bold=True))
        x = screen.put(x, 0, " ", self.style())
        x = screen.put(x, 0, "SENTINEL", self.style(fg="cyan", bold=True))
        x = screen.put(x, 0, "CLI", self.style(fg="magenta", bold=True))
        x = screen.put(x, 0, "  //  ", self.style(fg="border"))
        x = screen.put(x, 0, subtitle, self.style(fg="muted"))

        variants = [self._header_chips(compact=False),
                    self._header_chips(compact=True)]
        if self.selected:
            variants.append([(f"{self.g.diamond} {len(self.selected)}", "magenta", "chip_magenta"),
                             (self.snapshot.privilege_label, "amber", "chip_amber")])
        for chips in variants:
            total = sum(len(text) + 2 for text, *_ in chips) + max(0, len(chips) - 1)
            if total <= width - x - 2:
                cx = width - total - 1
                for index, (text, fg, bg) in enumerate(chips):
                    if index:
                        cx += 1
                    cx = self._put_chip(screen, cx, 0, text, fg, bg)
                break
        else:
            if width - x - 2 >= 8:
                status = self._clip(
                    f"{len(self.selected)} MARKED {self.g.dot} {self.snapshot.privilege_label}"
                    if self.selected else self.snapshot.privilege_label,
                    width - x - 2,
                )
                screen.put_right(width - 1, 0, status, self.style(fg="dim"))

        screen.hline(0, 1, width, self.style(fg="border"))
        cursor = 0
        for segment, color in ((self.g.bar_full * 3, "magenta"),
                               (self.g.bar_full * 2, "violet"),
                               (self.g.bar_full, "cyan")):
            cursor = screen.put(cursor, 1, segment,
                                self.style(fg=color, bold=True))

    def _render_footer(self, screen: Screen, width: int, height: int) -> None:
        msg_y = height - 2
        key_y = height - 1
        icon, text, kind = self._footer_message()
        style = {
            "info": self.style(fg="muted"),
            "ok": self.style(fg="lime"),
            "warn": self.style(fg="amber"),
            "error": self.style(fg="red", bold=True),
            "dim": self.style(fg="dim"),
        }.get(kind, self.style(fg="muted"))
        screen.put(1, msg_y, f"{icon} " if icon else "", style)
        screen.put(3 if icon else 1, msg_y, self._clip(text, width - 4), style)
        self._render_keys(screen, key_y, width, self._footer_keys())

    def _footer_message(self) -> tuple[str, str, str]:
        if self.view == "run":
            log = f" {self.g.dot} log {self._clip(self.log_path, 48)}" if self.log_path else ""
            return "!", f"apt/dpkg is working {self.g.dot} do not close this window" + log, "warn"
        if self.view == "summary":
            if self.log_path:
                return self.g.arrow, f"log saved to {self.log_path}", "dim"
            return self.g.arrow, "no log was written", "dim"
        if self.message:
            icons = {"info": self.g.arrow, "ok": self.g.ok, "warn": "!",
                     "error": self.g.fail, "dim": self.g.arrow}
            return icons.get(self.message_kind, self.g.arrow), self.message, self.message_kind
        if self.view == "help":
            return self.g.arrow, f"sudo only on job start {self.g.dot} no repositories added", "dim"
        if self.view == "review":
            packages = self.selected_packages()
            apt = sum(1 for p in packages if p.source == "apt")
            snap = len(packages) - apt
            priv = ("sudo password will be requested" if not self.snapshot.is_root
                    and not self.snapshot.sudo_cached else self.snapshot.privilege_label.lower())
            return self.g.arrow, f"{apt} apt {self.g.dot} {snap} snap {self.g.dot} {priv}", "info"
        if self.search_editing:
            return self.g.arrow, f"FILTER  {self.query}{self.g.cursor}", "info"
        if self.query:
            return self.g.arrow, f"FILTER  {self.query}  {self.g.dot}  esc clears  {self.g.dot}  / edits", "info"
        pkg = self.current_package()
        if pkg and pkg.note:
            return "!", pkg.note, "warn"
        if self.selected:
            return self.g.arrow, f"{len(self.selected)} marked {self.g.dot} press i to install", "ok"
        if self.focus == "categories":
            return self.g.arrow, f"choose a category {self.g.dot} right arrow or tab opens the package list", "dim"
        if pkg and self.snapshot.is_installed(pkg):
            return self.g.ok, f"{pkg.name} is already installed {self.g.dot} space is disabled", "ok"
        if pkg and not self.snapshot.is_available(pkg):
            reason = ("snap is not installed on this machine" if pkg.is_snap
                      else "not available from your apt sources")
            return self.g.fail, f"{pkg.name} {self.g.dot} {reason}", "error"
        return self.g.arrow, f"space marks {self.g.dot} i installs {self.g.dot} / searches the whole catalog", "dim"

    def _footer_keys(self) -> list[tuple[str, str]]:
        if self.view == "browse" and self.confirm_update:
            return [("u", "confirm index sync"), ("esc", "cancel")]
        if self.view == "run":
            return [("wait", "do not close"), ("ctrl-c", "ignored while dpkg runs")]
        if self.view == "summary":
            return [(f"{self.g.up}{self.g.down}", "scroll"), ("enter", "close"),
                    ("?", "keymap"), ("q", "quit")]
        if self.view == "review":
            return [(f"{self.g.up}{self.g.down}", "scroll"), ("enter", "install"),
                    ("esc", "back"), ("?", "keymap"), ("q", "quit")]
        if self.view == "help":
            return [("any key", "close")]
        if self.search_editing:
            return [("type", "filter"), ("enter", "keep"), ("esc", "clear"),
                    (f"{self.g.up}{self.g.down}", "browse")]
        if self.focus == "categories":
            return [(f"{self.g.up}{self.g.down}", "move"), ("enter", "open"),
                    ("tab", "pane"), ("/", "search"), ("?", "keymap"), ("q", "quit")]
        pairs = [(f"{self.g.up}{self.g.down}", "move"), ("space", "mark"),
                 ("i", "install"), ("/", "search"), ("tab", "pane"),
                 ("?", "keymap"), ("q", "quit")]
        if self.selected:
            pairs.insert(2, ("a", "all"))
        return pairs

    def _render_keys(self, screen: Screen, y: int, width: int,
                     pairs: list[tuple[str, str]]) -> None:
        x = 1
        key_style = self.style(fg="cyan", bg="panel_alt", bold=True)
        label_style = self.style(fg="muted")
        sep_style = self.style(fg="dim")
        for index, (key, label) in enumerate(pairs):
            needed = len(key) + 1 + len(label) + (2 if index else 0)
            if x + needed > width - 1:
                break
            if index:
                x = screen.put(x, y, "  ", sep_style)
            x = screen.put(x, y, key, key_style)
            x = screen.put(x, y, " " + label, label_style)

    def _put_flow(self, screen: Screen, x: int, y: int, width: int,
                  segments: list[tuple[str, Style]]) -> int:
        used = 0
        for text, style in segments:
            if used >= width:
                break
            piece = self._clip(text, width - used) if len(text) > width - used else text
            screen.put(x + used, y, piece, style)
            used += len(piece)
        return x + used

    def _render_browse(self, screen: Screen, width: int, height: int) -> None:
        body_top = 2
        details_h = 3
        body_h = height - 2 - details_h - 2
        left_w = 26 if width >= 100 else 24 if width >= 86 else 21 if width >= 74 else 20
        left_w = min(left_w, width // 3)
        right_x = left_w + 1
        right_w = width - right_x
        inner_h = body_h - 2
        packages = self.visible_packages()
        category = self.current_category()

        # clamp scrolls before drawing
        if packages:
            self.pkg_index = max(0, min(self.pkg_index, len(packages) - 1))
            if self.pkg_index < self.pkg_offset:
                self.pkg_offset = self.pkg_index
            elif self.pkg_index >= self.pkg_offset + inner_h:
                self.pkg_offset = self.pkg_index - inner_h + 1
            self.pkg_offset = max(0, min(self.pkg_offset, max(0, len(packages) - inner_h)))
        else:
            self.pkg_offset = 0
        cats = self.catalog.categories
        if self.cat_index < self.cat_offset:
            self.cat_offset = self.cat_index
        elif self.cat_index >= self.cat_offset + inner_h:
            self.cat_offset = self.cat_index - inner_h + 1
        self.cat_offset = max(0, min(self.cat_offset, max(0, len(cats) - inner_h)))

        left_active = self.focus == "categories"
        right_active = self.focus == "packages"
        screen.box(0, body_top, left_w, body_h, title="CATEGORIES",
                   border=self.style(fg="border_hot" if left_active else "border"),
                   title_style=self.style(fg="cyan" if left_active else "muted", bold=True))
        title = (f"SEARCH // {len(packages)} HITS" if self.query
                 else f"{self.g.icon(category.id)} {category.name.upper()} // {len(packages)}")
        screen.box(right_x, body_top, right_w, body_h, title=title,
                   border=self.style(fg="border_hot" if right_active else "border"),
                   title_style=self.style(fg="magenta" if self.query else "cyan",
                                          bold=True))

        # category rows
        for row in range(inner_h):
            index = self.cat_offset + row
            if index >= len(cats):
                break
            cat = cats[index]
            y = body_top + 1 + row
            selected = index == self.cat_index
            if selected:
                screen.fill_rect(1, y, left_w - 2, 1,
                                 self.style(bg="focus_bg" if left_active else "panel_alt"))
            screen.put(1, y, self.g.cursor if selected else " ",
                       self.style(fg="cyan" if selected else "dim", bold=True))
            screen.put(2, y, self.g.icon(cat.id),
                       self.style(fg="magenta" if selected else "dim", bold=selected))
            name_style = (self.style(fg="text", bold=True) if selected
                          else self.style(fg="muted"))
            name = cat.name.upper()
            count = str(self.catalog.count(cat.id))
            room = max(1, left_w - 7 - len(count))
            screen.put(4, y, self._clip(name, room), name_style)
            screen.put_right(left_w - 3, y, count,
                             self.style(fg="cyan" if selected else "dim"))
        self._draw_scrollbar(screen, left_w - 2, body_top + 1, inner_h,
                             len(cats), self.cat_offset)

        # package rows
        row_x = right_x + 2
        content_w = right_w - 4
        if not packages:
            mid = body_top + max(1, inner_h // 2)
            label = "NO MATCHES" if self.query else "EMPTY CATEGORY"
            screen.put(right_x + max(2, (right_w - len(label)) // 2), mid,
                       label, self.style(fg="magenta", bold=True))
            hint = "backspace or esc clears the filter" if self.query else "pick another category"
            screen.put(right_x + max(2, (right_w - len(hint)) // 2), mid + 1,
                       hint, self.style(fg="dim"))
        else:
            name_w = max(9, min(20, int(content_w * 0.29)))
            desc_w = max(0, content_w - name_w - 13)
            for row in range(inner_h):
                index = self.pkg_offset + row
                if index >= len(packages):
                    break
                pkg = packages[index]
                y = body_top + 1 + row
                focused = index == self.pkg_index and right_active
                if focused:
                    screen.fill_rect(right_x + 1, y, right_w - 2, 1,
                                     self.style(bg="focus_bg"))
                    screen.put(right_x + 1, y, self.g.cursor,
                               self.style(fg="cyan", bold=True))
                elif row % 2:
                    screen.fill_rect(right_x + 1, y, right_w - 2, 1,
                                     self.style(bg="panel_alt"))
                selected = pkg.id in self.selected
                installed = self.snapshot.is_installed(pkg)
                available = self.snapshot.is_available(pkg)
                marker = self.g.on if selected else self.g.off
                marker_style = self.style(
                    fg="magenta" if selected else "muted" if focused else "dim",
                    bold=selected,
                )
                x = screen.put(row_x, y, marker, marker_style)
                x += 1
                name_style = self.style(fg="text", bold=selected or focused)
                x = screen.put(x, y, self._clip(pkg.name, name_w).ljust(name_w),
                               name_style)
                x += 1
                x = self._put_chip(
                    screen, x, y, "SNAP" if pkg.is_snap else "APT",
                    "snap" if pkg.is_snap else "ice",
                    "chip_snap" if pkg.is_snap else "chip_apt",
                )
                x += 1
                if installed:
                    status, status_style = self.g.ok, self.style(fg="lime", bold=True)
                elif not available:
                    status, status_style = "!", self.style(fg="red", bold=True)
                else:
                    status, status_style = " ", self.style(fg="dim")
                x = screen.put(x, y, status, status_style)
                x += 1
                if desc_w:
                    desc_style = self.style(fg="muted")
                    screen.put(x, y, self._clip(pkg.description, desc_w), desc_style)
            self._draw_scrollbar(screen, right_x + right_w - 2, body_top + 1,
                                 inner_h, len(packages), self.pkg_offset)

        # details
        details_y = body_top + body_h
        screen.hline(0, details_y, width, self.style(fg="border"))
        accent = 0
        for segment, color in ((self.g.bar_full * 2, "magenta"),
                               (self.g.bar_full * 2, "violet"),
                               (self.g.bar_full, "cyan")):
            accent = screen.put(accent, details_y, segment,
                                self.style(fg=color, bold=True))
        pkg = self.current_package()
        if pkg:
            screen.put(1, details_y + 1, self.g.cursor, self.style(fg="cyan", bold=True))
            if self.snapshot.is_installed(pkg):
                state, state_fg, state_bg = "INSTALLED", "lime", "chip_lime"
            elif not self.snapshot.is_available(pkg):
                state, state_fg, state_bg = "UNAVAILABLE", "red", "chip_red"
            else:
                state, state_fg, state_bg = "NOT INSTALLED", "muted", "panel_alt"
            segments = [(pkg.name, self.style(fg="text", bold=True))]
            if pkg.name.casefold() != pkg.package.casefold():
                segments.append((" ", self.style()))
                segments.append((f"({pkg.package})", self.style(fg="dim")))
            source = "SNAP" if pkg.is_snap else "APT"
            source_fg = "snap" if pkg.is_snap else "ice"
            source_bg = "chip_snap" if pkg.is_snap else "chip_apt"
            state_text = f" {state} "
            source_w = len(source) + 2
            name_budget = max(0, width - 8 - source_w - len(state_text))
            end = self._put_flow(screen, 3, details_y + 1, name_budget, segments)
            chip_x = end + 2
            chip_x = self._put_chip(screen, chip_x, details_y + 1, source,
                                    source_fg, source_bg)
            screen.put(chip_x + 2, details_y + 1, state_text,
                       self.style(fg=state_fg, bg=state_bg, bold=True))
            desc = pkg.description
            if self.query:
                desc += f"  {self.g.dot}  matched in {self.catalog.category(pkg.category).name}"
            screen.put(3, details_y + 2, self.g.arrow,
                       self.style(fg="magenta", bold=True))
            screen.put(5, details_y + 2, self._clip(desc, width - 6),
                       self.style(fg="muted"))
        elif self.query:
            screen.put(3, details_y + 1, "No package matches that filter.",
                       self.style(fg="text", bold=True))
            screen.put(3, details_y + 2, f"backspace to widen the search {self.g.dot} esc to clear",
                       self.style(fg="dim"))
        else:
            screen.put(3, details_y + 1, "No package selected.",
                       self.style(fg="muted"))

        self.geom = {
            "body_top": body_top, "body_h": body_h, "left_w": left_w,
            "cat_offset": self.cat_offset, "pkg_offset": self.pkg_offset,
            "inner_h": inner_h,
        }

    def _render_review(self, screen: Screen, width: int, height: int) -> None:
        packages = self.selected_packages()
        x, y = 2, 2
        w, h = width - 4, height - 4
        inner_h = h - 2
        if self.review_offset > max(0, len(packages) - 1):
            self.review_offset = max(0, len(packages) - 1)
        screen.box(x, y, w, h, title=f"INSTALL PLAN // {len(packages)} PACKAGES",
                   border=self.style(fg="border_hot"),
                   title_style=self.style(fg="cyan", bold=True))
        if not packages:
            screen.put(x + 2, y + 2, "No packages marked. Press esc and choose a few.",
                       self.style(fg="muted"))
            return
        apt = sum(1 for pkg in packages if not pkg.is_snap)
        snap = len(packages) - apt
        privilege = self.snapshot.privilege_label
        chips = [
            (f"{len(packages)} TARGETS", "text", "panel_alt"),
            (f"{apt} APT", "ice", "chip_apt"),
            (f"{snap} SNAP", "snap", "chip_snap"),
            (privilege, "lime" if "CACHED" in privilege or privilege == "ROOT"
             else "amber",
             "chip_lime" if "CACHED" in privilege or privilege == "ROOT"
             else "chip_amber"),
        ]
        header_h = 1 if inner_h >= 5 else 0
        if header_h:
            self._chip_row(screen, x + 2, y + 1, chips, x + w - 2)
        list_top = y + 1 + header_h
        list_h = inner_h - header_h
        # Keep the focused review row visible.
        if self.review_offset > 0 and self.review_offset > len(packages) - list_h:
            self.review_offset = max(0, len(packages) - list_h)
        name_w = max(12, min(24, int(w * 0.25)))
        for row in range(list_h):
            index = self.review_offset + row
            if index >= len(packages):
                break
            pkg = packages[index]
            ry = list_top + row
            if row % 2:
                screen.fill_rect(x + 1, ry, w - 2, 1, self.style(bg="panel_alt"))
            screen.put(x + 2, ry, self.g.on, self.style(fg="magenta", bold=True))
            screen.put(x + 6, ry, self._clip(pkg.name, name_w).ljust(name_w),
                       self.style(fg="text", bold=True))
            self._put_chip(
                screen, x + 7 + name_w, ry, "SNAP" if pkg.is_snap else "APT",
                "snap" if pkg.is_snap else "ice",
                "chip_snap" if pkg.is_snap else "chip_apt",
            )
            command = display_command(pkg, self.snapshot)
            screen.put(x + 13 + name_w, ry,
                       self._clip(command, max(0, w - name_w - 16)),
                       self.style(fg="muted"))
        self._draw_scrollbar(screen, x + w - 2, list_top, list_h, len(packages),
                             self.review_offset)
        self.geom = {"review": True, "inner_h": list_h, "panel_top": list_top}

    def _render_run(self, screen: Screen, width: int, height: int) -> None:
        total = max(1, len(self.operations))
        done = len(self.results)
        elapsed = time.monotonic() - self.started_at if self.started_at else 0
        minutes, seconds = divmod(int(elapsed), 60)
        phase = self.g.spinner[self.spinner_index % len(self.g.spinner)]
        if self.run_index is not None:
            position = self.run_index + 1
        else:
            position = min(done + 1, total)
        screen.box(0, 2, width, 5, title="INSTALL // APT + SNAP",
                   border=self.style(fg="border_hot"),
                   title_style=self.style(fg="cyan", bold=True))
        x = 2
        x = screen.put(x, 3, phase + " ", self.style(fg="magenta", bold=True))
        x = screen.put(x, 3, f"{position}/{total}  ", self.style(fg="cyan", bold=True))
        screen.put(x, 3, self._clip(self.run_current or ("preparing" + self.g.ellipsis), width - x - 14),
                   self.style(fg="text", bold=True))
        clock = f"{minutes:02d}:{seconds:02d}"
        screen.put_right(width - 2, 3, clock, self.style(fg="muted"))
        bar_w = max(8, width - 24)
        filled = int(bar_w * done / total)
        screen.put(2, 4, self.g.bar_full * filled, self.style(fg="lime", bold=True))
        if filled < bar_w:
            head_x = 2 + filled
            screen.put(head_x, 4, self.g.cursor,
                       self.style(fg="magenta", bold=True))
            screen.put(head_x + 1, 4, self.g.bar_empty * (bar_w - filled - 1),
                       self.style(fg="border"))
        screen.put(2 + bar_w + 1, 4, f"{int(done * 100 / total):3d}%",
                   self.style(fg="cyan", bold=True))
        helper = f"live output below {self.g.dot} apt and snap are writing to the log"
        screen.put(2, 5, self._clip(helper, width - 4), self.style(fg="dim"))

        log_y = 7
        log_h = max(4, height - 9)
        inner_h = log_h - 2
        screen.box(0, log_y, width, log_h, title="LIVE OUTPUT",
                   border=self.style(fg="border"),
                   title_style=self.style(fg="muted", bold=True))
        lines = list(self.run_lines)[-inner_h:]
        if not lines:
            screen.put(2, log_y + 1, f"waiting for package manager output{self.g.ellipsis}",
                       self.style(fg="dim"))
        for row, line in enumerate(lines):
            style = self.style(fg="muted")
            low = line.casefold()
            if line.startswith("$") or line.startswith("#"):
                style = self.style(fg="cyan" if line.startswith("$") else "dim")
            elif any(word in low for word in ("error", "failed", "e:", "warning")):
                style = self.style(fg="red")
            elif line.startswith("Setting up") or line.startswith("Unpacking"):
                style = self.style(fg="lime")
            screen.put(2, log_y + 1 + row, self._clip(line, width - 4), style)

    def _summary_rows(self) -> list[tuple[str, str, str, str]]:
        rows: list[tuple[str, str, str, str]] = []
        for index, op in enumerate(self.operations):
            result = self.results.get(index)
            if result is None:
                status, detail = "failed", "not started"
            else:
                status = result.get("status", "failed")
                detail = result.get("detail", "")
            if status == "ok":
                state = "updated" if self.job_kind == "update" else "installed"
            elif status == "skipped":
                state = detail
            else:
                state = detail or "failed"
            source = ""
            if op.package:
                source = "SNAP" if op.package.is_snap else "APT"
            rows.append((status, op.label, source, state))
        return rows

    def _render_summary(self, screen: Screen, width: int, height: int) -> None:
        rows = self._summary_rows()
        ok = sum(1 for status, *_ in rows if status == "ok")
        failed = sum(1 for status, *_ in rows if status == "failed")
        skipped = sum(1 for status, *_ in rows if status == "skipped")
        x, y = 2, 2
        w, h = width - 4, height - 4
        inner_h = h - 2
        if failed:
            border, title = "red", f"INSTALL COMPLETE // {ok} OK // {failed} FAILED"
        elif self.job_kind == "update":
            border, title = "lime", "INDEX SYNC COMPLETE"
        else:
            border, title = "lime", f"INSTALL COMPLETE // {ok} OK // {skipped} SKIPPED"
        screen.box(x, y, w, h, title=title,
                   border=self.style(fg=border),
                   title_style=self.style(fg="red" if failed else "lime", bold=True))
        elapsed = max(0.0, self.finished_at - self.started_at)
        chips = [
            (f"{ok} OK", "lime", "chip_lime"),
            (f"{failed} FAILED", "red", "chip_red"),
            (f"{skipped} SKIPPED", "amber", "chip_amber"),
            (f"{elapsed:.1f}s", "muted", "panel_alt"),
        ]
        header_h = 1 if inner_h >= 5 else 0
        if header_h:
            self._chip_row(screen, x + 2, y + 1, chips, x + w - 2)
        list_top = y + 1 + header_h
        list_h = inner_h - header_h
        if self.summary_offset > max(0, len(rows) - list_h):
            self.summary_offset = max(0, len(rows) - list_h)
        icon_map = {
            "ok": (self.g.ok, self.style(fg="lime", bold=True)),
            "failed": (self.g.fail, self.style(fg="red", bold=True)),
            "skipped": (self.g.dot, self.style(fg="amber", bold=True)),
        }
        for row in range(list_h):
            index = self.summary_offset + row
            if index >= len(rows):
                break
            status, label, source, detail = rows[index]
            ry = list_top + row
            if row % 2:
                screen.fill_rect(x + 1, ry, w - 2, 1, self.style(bg="panel_alt"))
            icon, icon_style = icon_map.get(status, ("?", self.style(fg="red")))
            screen.put(x + 2, ry, icon, icon_style)
            screen.put(x + 4, ry, self._clip(label, 28).ljust(28),
                       self.style(fg="text", bold=status != "skipped"))
            if source:
                self._put_chip(
                    screen, x + 33, ry, source,
                    "snap" if source == "SNAP" else "ice",
                    "chip_snap" if source == "SNAP" else "chip_apt",
                )
            screen.put(x + 39, ry, self._clip(detail, max(0, w - 42)),
                       self.style(fg="muted"))
        self._draw_scrollbar(screen, x + w - 2, list_top, list_h, len(rows),
                             self.summary_offset)
        self.geom = {"summary": True, "inner_h": list_h, "panel_top": list_top}

    def _render_help(self, screen: Screen, width: int, height: int) -> None:
        w = min(width - 6, 82)
        h = max(8, height - 4)
        x = (width - w) // 2
        y = 2
        screen.box(x, y, w, h, title="KEYMAP // PRESS ANY KEY",
                   border=self.style(fg="border_hot", bold=True),
                   title_style=self.style(fg="cyan", bold=True))
        if h < 20:
            # The minimum window cannot fit the full legend. Use two tight
            # columns so the important keys still fit with the safety notes.
            pairs = [
                (f"{self.g.up}{self.g.down} / jk", "move"),
                (f"{self.g.left}{self.g.right} / tab", "switch pane"),
                ("space", "mark / unmark"),
                ("a", "mark all in view"),
                ("c", "clear marks"),
                ("i", "review plan"),
                ("/", "search all"),
                ("esc", "clear / back"),
                ("r", "refresh state"),
                ("u", "sync indexes"),
                ("?", "keymap"),
                ("q", "quit"),
            ]
            columns = 2
        else:
            pairs = [
                (f"{self.g.up} {self.g.down} / j k", "move the cursor"),
                (f"{self.g.left} {self.g.right} / tab", "switch category / package pane"),
                ("space", "mark or unmark a package"),
                ("a", "mark every installable package in view"),
                ("c", "clear all marks"),
                ("i", "review the install plan"),
                ("/", "filter the whole catalog"),
                ("esc", "clear the filter, or step back"),
                ("r", "refresh installed state and apt availability"),
                ("u", "sync apt package indexes (uses sudo)"),
                ("?", "open this keymap"),
                ("q", "quit SentinelCLI"),
            ]
            columns = 1
        rows = max(1, (len(pairs) + columns - 1) // columns)
        col_w = max(1, (w - 4) // columns)
        key_w = min(26 if columns == 1 else 16,
                    max(11 if columns > 1 else 18, col_w // 3))
        for index, (key, label) in enumerate(pairs):
            column = index // rows
            row = index % rows
            rx = x + 3 + column * col_w
            ry = y + 1 + row
            screen.put(rx, ry, key, self.style(fg="cyan", bold=True))
            label_room = max(1, col_w - key_w - 1)
            screen.put(rx + key_w, ry, self._clip(label, label_room),
                       self.style(fg="muted"))
        note_y = y + 2 + rows
        if h < 20:
            notes = [
                "Commands are shown before anything runs.",
                "Sudo appears only after you confirm.",
                "Use the cyber catalog only on systems you own.",
            ]
        else:
            notes = [
                "Every install command is shown in the install plan before it runs.",
                "Sudo is requested only when a job starts. No repositories are added.",
                "The cyber catalog is for systems and networks you own or may test.",
            ]
        for i, note in enumerate(notes):
            if note_y + i >= y + h - 1:
                break
            screen.put(x + 3, note_y + i, self._clip(note, w - 6), self.style(fg="dim"))

    def _draw_scrollbar(self, screen: Screen, x: int, y: int, height: int,
                        total: int, offset: int) -> None:
        if height <= 0 or total <= height:
            return
        thumb = max(1, int(height * height / total))
        max_offset = max(1, total - height)
        pos = int(offset / max_offset * (height - thumb))
        pos = max(0, min(pos, height - thumb))
        for row in range(thumb):
            screen.put(x, y + pos + row, self.g.bar_full,
                       self.style(fg="cyan", bold=True))

    # -- main loop --------------------------------------------------------
    def _on_resize(self, _signum, _frame) -> None:
        self.resized = True

    def run(self) -> None:
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise RuntimeError("sentinelcli needs an interactive terminal")
        self.term = Terminal()
        previous = signal.getsignal(signal.SIGWINCH)
        signal.signal(signal.SIGWINCH, self._on_resize)
        try:
            self.term.enter()
            self.dirty = True
            while self.running:
                if self.resized:
                    self.resized = False
                    self.force_clear = True
                    self.dirty = True
                if self.view == "run":
                    self._drain_events()
                    self.spinner_index += 1
                    self.dirty = True
                if self.dirty:
                    self.draw()
                timeout = 0.08 if self.view == "run" else 0.45
                try:
                    ready, _, _ = select.select([self.term.fd], [], [], timeout)
                except InterruptedError:
                    ready = []
                if ready:
                    try:
                        data = os.read(self.term.fd, 4096)
                    except OSError:
                        break
                    if not data:
                        break
                    for key in parse_keys(data):
                        self.handle(key)
                if self.view == "run":
                    self._drain_events()
            self._drain_events()
        finally:
            signal.signal(signal.SIGWINCH, previous)
            self.term.leave()


def display_command(pkg: Package, snapshot: Snapshot) -> str:
    sudo = "" if snapshot.is_root else "sudo "
    if pkg.is_snap:
        return f"{sudo}snap install {pkg.package}" + (" --classic" if pkg.classic else "")
    return f"{sudo}apt-get install -y {pkg.package}"


def render_preview(
    catalog: Catalog,
    snapshot: Snapshot,
    *,
    width: int = 100,
    height: int = 30,
    category: str = "cyber",
    theme: str = "sentinel",
    ascii: bool = False,
    query: str = "",
    demo: bool = False,
) -> str:
    palette = get_palette(theme)
    glyphs = ASCII_GLYPHS if ascii or not unicode_ok() else Glyphs()
    app = App(catalog, snapshot, palette=palette, glyphs=glyphs,
              category=category, demo=demo)
    if query:
        app.query = query
        app.focus = "packages"
        app.pkg_index = 0
    return app.render_frame(width, height)
