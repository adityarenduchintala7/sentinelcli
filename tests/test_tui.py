"""TUI rendering, key parsing and interaction tests."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

from sentinelcli import tui
from sentinelcli.catalog import Catalog
from sentinelcli.system import Operation
from sentinelcli.theme import (
    ASCII_GLYPHS,
    Glyphs,
    Palette,
    Screen,
    get_palette,
    unicode_ok,
)
from sentinelcli.tui import App, Key, parse_keys, render_preview
from sentinelcli.util import ANSI_RE
from tests.support import make_catalog, make_snapshot


def plain(frame: str) -> str:
    return ANSI_RE.sub("", frame)


class KeyParsingTests(unittest.TestCase):
    def test_arrows_and_function_keys(self) -> None:
        names = [k.name for k in parse_keys(
            b"\x1b[A\x1b[B\x1b[C\x1b[D\x1b[5~\x1b[6~\x1b[H\x1b[F")]
        self.assertEqual(names, ["up", "down", "right", "left", "pgup",
                                 "pgdn", "home", "end"])

    def test_modified_arrow(self) -> None:
        self.assertEqual([k.name for k in parse_keys(b"\x1b[1;5A")], ["up"])

    def test_shift_tab(self) -> None:
        self.assertEqual([k.name for k in parse_keys(b"\x1b[Z")], ["shift_tab"])

    def test_chars_and_controls(self) -> None:
        keys = parse_keys(b"a \r\t\x7f\x03\x15/\x1b")
        self.assertEqual(
            [k.name for k in keys],
            ["char", "space", "enter", "tab", "backspace", "ctrl_c",
             "ctrl_u", "char", "esc"],
        )
        self.assertEqual(keys[0].char, "a")
        self.assertEqual(keys[1].char, " ")

    def test_mouse_press_and_wheel(self) -> None:
        press = parse_keys(b"\x1b[<0;10;5M")[0]
        self.assertEqual((press.name, press.x, press.y, press.button,
                          press.release), ("mouse", 10, 5, 0, False))
        release = parse_keys(b"\x1b[<0;10;5m")[0]
        self.assertTrue(release.release)
        wheel = parse_keys(b"\x1b[<64;10;5M")[0]
        self.assertEqual(wheel.name, "wheel_up")
        self.assertEqual(parse_keys(b"\x1b[<65;10;5M")[0].name, "wheel_down")

    def test_unknown_escape_is_esc(self) -> None:
        self.assertEqual([k.name for k in parse_keys(b"\x1b]")], ["esc", "char"])


class ScreenTests(unittest.TestCase):
    def setUp(self) -> None:
        self.palette = get_palette("sentinel", truecolor=True)

    def test_put_right_and_clipping(self) -> None:
        screen = Screen(10, 2, self.palette)
        screen.put_right(9, 0, "abc")
        self.assertEqual(screen.cells[0][7][0], "a")
        self.assertEqual(screen.cells[0][9][0], "c")
        screen.put(-2, 0, "xyz")
        self.assertEqual(screen.cells[0][0][0], "z")
        screen.put(20, 0, "z")
        self.assertEqual(screen.cells[0][9][0], "c")

    def test_text_inherits_background(self) -> None:
        screen = Screen(5, 1, self.palette)
        screen.fill_rect(0, 0, 5, 1, self.palette.style(bg="focus_bg"))
        screen.put(0, 0, "x", self.palette.style(fg="text"))
        self.assertEqual(screen.cells[0][0][1].bg, "focus_bg")

    def test_box_fill_and_border(self) -> None:
        screen = Screen(20, 5, self.palette)
        screen.box(0, 0, 20, 5, title="TITLE")
        self.assertEqual(screen.cells[0][0][1].fg, "border")
        self.assertEqual(screen.cells[1][1][1].bg, "panel")
        self.assertIn("TITLE", plain(screen.render()))

    def test_contrast_meets_aa(self) -> None:
        palette = self.palette

        def lum(rgb):
            values = [v / 255 for v in rgb]
            linear = [c / 12.92 if c <= 0.03928
                      else ((c + 0.055) / 1.055) ** 2.4 for c in values]
            return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

        def ratio(a, b):
            la, lb = lum(a), lum(b)
            high, low = max(la, lb), min(la, lb)
            return (high + 0.05) / (low + 0.05)

        backgrounds = {"canvas": palette.colors["canvas"],
                       "panel": palette.colors["panel"],
                       "alt": palette.colors["panel_alt"],
                       "focus": palette.colors["focus_bg"]}
        for role in ("text", "muted", "dim", "cyan", "ice", "violet",
                     "magenta", "lime", "amber", "red", "snap"):
            for name, bg in backgrounds.items():
                with self.subTest(role=role, background=name):
                    self.assertGreaterEqual(ratio(palette.colors[role], bg), 4.5)
        chips = {
            "chip_apt": "ice",
            "chip_snap": "snap",
            "chip_magenta": "magenta",
            "chip_cyan": "cyan",
            "chip_violet": "ice",
            "chip_lime": "lime",
            "chip_amber": "amber",
            "chip_red": "red",
        }
        for bg, fg in chips.items():
            with self.subTest(chip=bg):
                self.assertGreaterEqual(
                    ratio(palette.colors[fg], palette.colors[bg]), 4.5)

    def test_truecolour_and_256_fallbacks(self) -> None:
        true = Palette("sentinel", truecolor=True)
        self.assertIn("38;2;0;229;255", true.ansi(true.style(fg="cyan")))
        fallback = Palette("sentinel", truecolor=False)
        self.assertIn("38;5;51", fallback.ansi(fallback.style(fg="cyan")))

    def test_mono_has_no_colour(self) -> None:
        mono = Palette("mono", truecolor=True)
        seq = mono.ansi(mono.style(fg="cyan", bg="canvas", bold=True))
        self.assertEqual(seq, "\x1b[1m")
        self.assertNotIn("38;", seq)
        self.assertNotIn("48;", seq)


class PreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = make_catalog()

    def test_browse_preview(self) -> None:
        snapshot = make_snapshot()
        frame = plain(render_preview(
            self.catalog, snapshot, width=100, height=30, demo=True))
        self.assertIn("SENTINELCLI", frame)
        self.assertIn("CATEGORIES", frame)
        self.assertIn("CYBER LAB", frame)
        self.assertIn("4 MARKED", frame)
        self.assertEqual(len(frame.split("\r\n")), 30)

    def test_search_preview(self) -> None:
        frame = plain(render_preview(
            self.catalog, make_snapshot(), width=100, height=26, query="wireshark"))
        self.assertIn("SEARCH //", frame)
        self.assertIn("Wireshark", frame)

    def test_ascii_preview(self) -> None:
        frame = plain(render_preview(
            self.catalog, make_snapshot(), width=90, height=24, ascii=True))
        self.assertIn("+ CATEGORIES", frame)
        self.assertNotIn("┌", frame)
        self.assertNotIn("▚", frame)
        self.assertTrue(all(ord(ch) < 128 for ch in frame), "ASCII mode leaked Unicode")

    def test_category_icons(self) -> None:
        frame = plain(render_preview(
            self.catalog, make_snapshot(), width=100, height=30, demo=True))
        self.assertIn("☠ CYBER LAB", frame)
        self.assertIn("⚔ ARSENAL", frame)
        self.assertIn("⌁ WIRELESS", frame)
        glyphs = Glyphs()
        for category in self.catalog.categories:
            self.assertNotEqual(glyphs.icon(category.id), glyphs.dot, category.id)

    def test_tiny_preview(self) -> None:
        frame = plain(render_preview(
            self.catalog, make_snapshot(), width=40, height=10))
        self.assertIn("TERMINAL TOO SMALL", frame)
        self.assertIn("need 68 x 17", frame)

    def test_mono_preview_has_no_colour_sgr(self) -> None:
        frame = render_preview(
            self.catalog, make_snapshot(), width=90, height=24, theme="mono")
        self.assertNotIn("\x1b[38;", frame)
        self.assertNotIn("\x1b[48;", frame)
        self.assertIn("SENTINELCLI", plain(frame))

    def test_unknown_category_falls_back(self) -> None:
        frame = plain(render_preview(
            self.catalog, make_snapshot(), width=90, height=24, category="nope"))
        self.assertIn("SENTINELCLI", frame)


class InteractionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = make_catalog()

    def make_app(self, **snapshot):
        app = App(self.catalog, make_snapshot(**snapshot),
                  glyphs=ASCII_GLYPHS, category="cyber")
        return app

    def test_mark_and_unmark(self) -> None:
        app = self.make_app()
        first = app.current_package()
        self.assertIsNotNone(first)
        app.handle(Key("space"))
        self.assertIn(first.id, app.selected)
        app.handle(Key("space"))
        self.assertNotIn(first.id, app.selected)

    def test_mark_all_and_clear(self) -> None:
        app = self.make_app()
        app.handle(Key("char", "a"))
        expected = {p.id for p in self.catalog.packages_in("cyber")
                    if app.snapshot.is_available(p) and not app.snapshot.is_installed(p)}
        self.assertEqual(app.selected, expected)
        app.handle(Key("char", "c"))
        self.assertEqual(app.selected, set())

    def test_search_flow(self) -> None:
        app = self.make_app()
        app.handle(Key("char", "/"))
        for ch in "nmap":
            app.handle(Key("char", ch))
        self.assertEqual(app.query, "nmap")
        self.assertEqual(app.current_package().id, "nmap")
        app.handle(Key("enter"))
        self.assertFalse(app.search_editing)
        app.handle(Key("esc"))
        self.assertEqual(app.query, "")
        self.assertFalse(app.search_editing)

    def test_backspace_and_escape_in_search(self) -> None:
        app = self.make_app()
        app.handle(Key("char", "/"))
        for ch in "abc":
            app.handle(Key("char", ch))
        app.handle(Key("backspace"))
        self.assertEqual(app.query, "ab")
        app.handle(Key("esc"))
        self.assertEqual(app.query, "")

    def test_help_round_trip(self) -> None:
        app = self.make_app()
        app.handle(Key("char", "?"))
        self.assertEqual(app.view, "help")
        frame = plain(app.render_frame(100, 30))
        self.assertIn("KEYMAP", frame)
        app.handle(Key("char", "x"))
        self.assertEqual(app.view, "browse")

    def test_compact_help_keeps_essential_keys(self) -> None:
        app = self.make_app()
        app.handle(Key("char", "?"))
        frame = plain(app.render_frame(68, 17))
        self.assertIn("KEYMAP", frame)
        for label in ("mark / unmark", "review plan", "search all", "quit"):
            self.assertIn(label, frame)

    def test_update_needs_two_presses(self) -> None:
        app = self.make_app()
        with patch.object(app, "_start_job") as start:
            app.handle(Key("char", "u"))
            self.assertTrue(app.confirm_update)
            start.assert_not_called()
            app.handle(Key("char", "u"))
            self.assertFalse(app.confirm_update)
            start.assert_called_once()
            operations, kind = start.call_args.args
            self.assertEqual(kind, "update")
            self.assertEqual(len(operations), 1)

    def test_other_keys_cancel_update_confirmation(self) -> None:
        app = self.make_app()
        app.handle(Key("char", "u"))
        self.assertTrue(app.confirm_update)
        app.handle(Key("down"))
        self.assertFalse(app.confirm_update)

    def test_review_open_and_back(self) -> None:
        app = self.make_app()
        app.selected.add("nmap")
        app.handle(Key("char", "i"))
        self.assertEqual(app.view, "review")
        frame = plain(app.render_frame(100, 24))
        self.assertIn("INSTALL PLAN", frame)
        self.assertIn("apt-get install -y nmap", frame)
        app.handle(Key("char", "i"))
        self.assertEqual(app.view, "review")  # only enter may start the job
        app.handle(Key("esc"))
        self.assertEqual(app.view, "browse")

    def test_review_header_summarises_sources(self) -> None:
        app = self.make_app()
        app.selected.update({"nmap", "wireshark"})
        app.handle(Key("char", "i"))
        frame = plain(app.render_frame(100, 24))
        self.assertIn("2 TARGETS", frame)
        self.assertIn("2 APT", frame)
        self.assertIn("0 SNAP", frame)

    def test_tiny_and_resize_rendering(self) -> None:
        app = self.make_app()
        self.assertIn("TERMINAL TOO SMALL", plain(app.render_frame(50, 12)))
        self.assertEqual(len(plain(app.render_frame(100, 30)).split("\r\n")), 30)

    def test_details_keep_state_at_minimum_width(self) -> None:
        app = self.make_app()
        app.query = "ubuntu-restricted-extras"
        app.focus = "packages"
        frame = plain(app.render_frame(68, 17))
        self.assertIn("NOT INSTALLED", frame)

    def test_mouse_selects_package(self) -> None:
        app = self.make_app()
        app.render_frame(100, 30)
        self.assertIsNotNone(app.geom)
        right_x = app.geom["left_w"] + 1
        app.handle(Key("mouse", x=right_x + 3, y=app.geom["body_top"] + 1 + 4))
        self.assertEqual(app.pkg_index, 3)
        self.assertEqual(app.focus, "packages")

    def test_wheel_moves_packages(self) -> None:
        app = self.make_app()
        app.render_frame(100, 30)
        app.handle(Key("wheel_down", x=60, y=10))
        self.assertGreater(app.pkg_index, 0)

    def test_summary_rows(self) -> None:
        app = self.make_app()
        nmap = self.catalog.resolve("nmap")[0]
        wireshark = self.catalog.resolve("wireshark")[0]
        app.operations = [
            Operation(nmap, "Nmap", ["x"]),
            Operation(wireshark, "Wireshark", ["x"]),
            Operation(None, "skip", None, "already installed"),
        ]
        app.results = {
            0: {"status": "ok", "detail": "done"},
            1: {"status": "failed", "detail": "exit 100"},
        }
        rows = app._summary_rows()
        self.assertEqual(rows[0][0], "ok")
        self.assertEqual(rows[0][3], "installed")
        self.assertEqual(rows[1][0], "failed")
        self.assertEqual(rows[2][0], "failed")
        self.assertEqual(rows[2][3], "not started")
        app.view = "summary"
        frame = plain(app.render_frame(100, 20))
        self.assertIn("INSTALL COMPLETE", frame)

    def test_authenticate_returns_immediately_for_root(self) -> None:
        app = self.make_app(is_root=True)
        self.assertTrue(app._authenticate())

    def test_authenticate_suspends_terminal_for_password(self) -> None:
        app = self.make_app(sudo_cached=False)
        calls: list[str] = []

        class FakeTerminal:
            def leave(self):
                calls.append("leave")

            def message(self, text):
                calls.append("message")

            def enter(self):
                calls.append("enter")

        app.term = FakeTerminal()
        with patch.object(tui, "auth_sudo", side_effect=[False, True]):
            self.assertTrue(app._authenticate())
        self.assertEqual(calls, ["leave", "message", "message", "enter"])

    def test_authenticate_failure_restores_terminal(self) -> None:
        app = self.make_app(sudo_cached=False)
        calls: list[str] = []

        class FakeTerminal:
            def leave(self):
                calls.append("leave")

            def message(self, text):
                calls.append("message")

            def enter(self):
                calls.append("enter")

        app.term = FakeTerminal()
        with patch.object(tui, "auth_sudo", side_effect=[False, False]):
            self.assertFalse(app._authenticate())
        self.assertEqual(calls, ["leave", "message", "message", "enter"])
        self.assertEqual(app.message_kind, "error")

    def test_install_refuses_missing_apt_or_snap(self) -> None:
        app = self.make_app(apt_version=None)
        app.selected = {"nmap"}
        with patch.object(app, "_start_job") as start:
            app._start_install()
            start.assert_not_called()
            self.assertIn("apt-get is not available", app.message)

        app = self.make_app(snap_version=None)
        app.selected = {"snap:code"}
        with patch.object(app, "_start_job") as start:
            app._start_install()
            start.assert_not_called()
            self.assertIn("snap is not installed", app.message)

    def test_install_flow_with_fake_worker(self) -> None:
        app = self.make_app(is_root=True)
        app.selected = {"nmap"}

        def fake_run(operations, emit, *, log_path=None):
            for index, op in enumerate(operations):
                emit({"type": "start", "index": index, "label": op.label})
                emit({"type": "result", "index": index, "status": "ok",
                      "detail": "done"})
            emit({"type": "done", "log": None})

        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(os.environ, {"XDG_STATE_HOME": tmp}), \
                patch.object(tui, "run_operations", fake_run):
            app._start_install()
            self.assertEqual(app.view, "run")
            self.assertIsNotNone(app.worker)
            app.worker.join(5)
            app._drain_events()
            self.assertEqual(app.view, "summary")
            self.assertEqual(app.results[0]["status"], "ok")
            frame = plain(app.render_frame(100, 20))
            self.assertIn("INSTALL COMPLETE", frame)


class DisplayCommandTests(unittest.TestCase):
    def test_display_install(self) -> None:
        catalog = make_catalog()
        snapshot = make_snapshot()
        self.assertEqual(tui.display_command(catalog.resolve("nmap")[0], snapshot),
                         "sudo apt-get install -y nmap")
        self.assertEqual(tui.display_command(catalog.resolve("code")[0], snapshot),
                         "sudo snap install code --classic")

    def test_display_install_as_root(self) -> None:
        catalog = make_catalog()
        snapshot = make_snapshot(is_root=True)
        self.assertEqual(tui.display_command(catalog.resolve("nmap")[0], snapshot),
                         "apt-get install -y nmap")


if __name__ == "__main__":
    unittest.main()
