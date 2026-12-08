"""Helpers, strings, paths and output sanitising tests."""

from __future__ import annotations

import os
import shlex
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sentinelcli.util import (
    age_days,
    command_line,
    new_log_path,
    plural,
    sanitize_output,
    shorten,
    state_dir,
)


class TextTests(unittest.TestCase):
    def test_shorten(self) -> None:
        self.assertEqual(shorten("hello", 10), "hello")
        self.assertEqual(shorten("hello world", 8), "hello w…")
        self.assertEqual(shorten("hello", 0), "")
        self.assertEqual(shorten("hello", 1), "h")
        self.assertEqual(shorten("  a   b  ", 10), "a b")

    def test_pad(self) -> None:
        from sentinelcli.util import pad
        self.assertEqual(pad("abc", 5), "abc  ")
        self.assertEqual(pad("abcdef", 4), "abc…")

    def test_plural(self) -> None:
        self.assertEqual(plural(1, "package"), "package")
        self.assertEqual(plural(2, "package"), "packages")
        self.assertEqual(plural(0, "entry", "entries"), "entries")

    def test_age_days(self) -> None:
        self.assertIsNone(age_days(None))
        self.assertEqual(age_days(30), "just now")
        self.assertEqual(age_days(3 * 3600), "3h ago")
        self.assertEqual(age_days(3 * 86400), "3d ago")
        self.assertEqual(age_days(90 * 86400), "3mo ago")

    def test_sanitize_output(self) -> None:
        self.assertEqual(sanitize_output("\x1b[31mred\x1b[0m\n"), "red")
        self.assertEqual(sanitize_output("progress 10%\rprogress 50%\n"), "progress 50%")
        self.assertEqual(sanitize_output("a\tb\x07\n"), "a    b")

    def test_command_line(self) -> None:
        for argv in (["apt-get", "install", "a b"], ["echo", "it's"],
                     ["sh", "-c", "echo $HOME"]):
            self.assertEqual(shlex.split(command_line(argv)), argv)


class PathTests(unittest.TestCase):
    def test_state_dir_respects_xdg(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"XDG_STATE_HOME": tmp}):
                path = state_dir()
                self.assertEqual(path, Path(tmp) / "sentinelcli")
                self.assertTrue(path.is_dir())
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700)

    def test_new_log_paths_do_not_collide(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"XDG_STATE_HOME": tmp}):
                first = new_log_path("test")
                self.assertTrue(first.parent.is_dir())
                first.touch()
                second = new_log_path("test")
                self.assertNotEqual(first, second)
                self.assertTrue(second.name.startswith("test-"))
                self.assertTrue(second.name.endswith(".log"))

    def test_state_dir_fallback(self) -> None:
        # An unwritable XDG location should fall back rather than crash.
        with tempfile.TemporaryDirectory() as tmp:
            blocker = Path(tmp) / "file"
            blocker.write_text("x", encoding="utf-8")
            with patch.dict(os.environ, {"XDG_STATE_HOME": str(blocker)}):
                path = state_dir()
                self.assertTrue(path.is_dir())
                self.assertEqual(path.name, f"sentinelcli-{os.getuid()}")


if __name__ == "__main__":
    unittest.main()
