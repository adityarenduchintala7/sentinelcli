"""System detection helpers, command building and operation tests."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sentinelcli import system
from sentinelcli.system import (
    Operation,
    apt_candidates,
    install_command,
    parse_policy,
    plan_install,
    plan_remove,
    plan_update,
    remove_command,
    run_operations,
    stream_command,
    update_command,
)
from tests.support import make_catalog, make_snapshot


class SnapshotTests(unittest.TestCase):
    def test_snap_availability_requires_snap(self) -> None:
        catalog = make_catalog()
        code = catalog.resolve("code")[0]
        self.assertTrue(make_snapshot(snap_version="2.78").is_available(code))
        self.assertFalse(make_snapshot(snap_version=None).is_available(code))

    def test_apt_availability(self) -> None:
        catalog = make_catalog()
        nmap = catalog.resolve("nmap")[0]
        self.assertTrue(make_snapshot(apt_checked=False).is_available(nmap))
        self.assertFalse(make_snapshot(apt_unavailable=frozenset({"nmap"})).is_available(nmap))

    def test_privilege_labels(self) -> None:
        self.assertEqual(make_snapshot().privilege_label, "SUDO CACHED")
        self.assertEqual(make_snapshot(sudo_cached=False).privilege_label, "SUDO LOCKED")
        self.assertEqual(make_snapshot(is_root=True).privilege_label, "ROOT")
        self.assertEqual(make_snapshot(sudo_available=False).privilege_label, "NO SUDO")

    def test_supported_distros(self) -> None:
        self.assertTrue(make_snapshot(distro_id="ubuntu").supported_distro)
        self.assertTrue(make_snapshot(distro_id="debian").supported_distro)
        self.assertFalse(make_snapshot(distro_id="fedora").supported_distro)


class CommandTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        catalog = make_catalog()
        cls.nmap = catalog.resolve("nmap")[0]
        cls.code = catalog.resolve("code")[0]

    def test_apt_install_command_as_user(self) -> None:
        cmd = install_command(self.nmap, make_snapshot())
        self.assertEqual(cmd[:3], ["sudo", "-n", "env"])
        self.assertIn("DEBIAN_FRONTEND=noninteractive", cmd)
        self.assertIn("apt-get", cmd)
        self.assertIn("install", cmd)
        self.assertIn("-y", cmd)
        self.assertEqual(cmd[-1], "nmap")

    def test_apt_install_command_as_root(self) -> None:
        cmd = install_command(self.nmap, make_snapshot(is_root=True))
        self.assertEqual(cmd[:4], ["env", "DEBIAN_FRONTEND=noninteractive",
                                   "NEEDRESTART_SUSPEND=1", "LC_ALL=C"])
        self.assertNotIn("sudo", cmd)

    def test_snap_install_command(self) -> None:
        cmd = install_command(self.code, make_snapshot())
        self.assertEqual(cmd, ["sudo", "-n", "snap", "install", "code", "--classic"])

    def test_remove_commands(self) -> None:
        self.assertEqual(remove_command(self.nmap, make_snapshot(is_root=True))[-3:],
                         ["remove", "-y", "nmap"])
        self.assertEqual(remove_command(self.code, make_snapshot()),
                         ["sudo", "-n", "snap", "remove", "code"])

    def test_update_command(self) -> None:
        cmd = update_command(make_snapshot(is_root=True))
        self.assertEqual(cmd[-1], "update")
        self.assertIn("apt-get", cmd)

    def test_plan_update(self) -> None:
        operations = plan_update(make_snapshot())
        self.assertEqual(len(operations), 1)
        self.assertEqual(operations[0].label, "apt package indexes")
        self.assertIsNotNone(operations[0].command)


class PlanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        catalog = make_catalog()
        cls.nmap = catalog.resolve("nmap")[0]
        cls.code = catalog.resolve("code")[0]
        cls.git = catalog.resolve("git")[0]

    def test_install_plan(self) -> None:
        snapshot = make_snapshot(installed_apt=frozenset({"git"}))
        ops = plan_install([self.nmap, self.git], snapshot)
        self.assertEqual(len(ops), 2)
        self.assertIsNotNone(ops[0].command)
        self.assertIsNone(ops[1].command)
        self.assertEqual(ops[1].skip, "already installed")

    def test_install_plan_skips_unavailable_apt(self) -> None:
        snapshot = make_snapshot(apt_unavailable=frozenset({"nmap"}))
        ops = plan_install([self.nmap], snapshot)
        self.assertIsNone(ops[0].command)
        self.assertEqual(ops[0].skip, "not in apt sources")

    def test_install_plan_skips_missing_snap(self) -> None:
        snapshot = make_snapshot(snap_version=None)
        ops = plan_install([self.code], snapshot)
        self.assertIsNone(ops[0].command)
        self.assertEqual(ops[0].skip, "snap is not installed")

    def test_install_plan_deduplicates_targets(self) -> None:
        ops = plan_install([self.nmap, self.nmap], make_snapshot())
        self.assertEqual(len(ops), 1)

    def test_remove_plan(self) -> None:
        snapshot = make_snapshot(installed_apt=frozenset({"nmap"}))
        ops = plan_remove([self.nmap, self.git], snapshot)
        self.assertIsNotNone(ops[0].command)
        self.assertIsNone(ops[1].command)
        self.assertEqual(ops[1].skip, "not installed")

    def test_remove_plan_snap(self) -> None:
        snapshot = make_snapshot(installed_snap=frozenset({"code"}))
        ops = plan_remove([self.code], snapshot)
        self.assertEqual(ops[0].command[-3:], ["snap", "remove", "code"])


class PolicyTests(unittest.TestCase):
    SAMPLE = """nmap:
  Installed: (none)
  Candidate: 7.94+dfsg-3build2
  Version table:
     7.94+dfsg-3build2 500
        500 http://archive.ubuntu.com/ubuntu noble/main amd64 Packages
missing:
  Installed: (none)
  Candidate: (none)
"""

    def test_parse_policy(self) -> None:
        blocks = parse_policy(self.SAMPLE)
        self.assertEqual(blocks["nmap"]["Candidate"], "7.94+dfsg-3build2")
        self.assertEqual(blocks["nmap"]["Installed"], "(none)")
        self.assertEqual(blocks["missing"]["Candidate"], "(none)")

    def test_apt_candidates(self) -> None:
        completed = subprocess.CompletedProcess(["apt-cache"], 0, self.SAMPLE, "")
        with patch.object(system.shutil, "which", return_value="/usr/bin/apt-cache"), \
                patch.object(system, "_run", return_value=completed):
            result = apt_candidates(["nmap", "missing"])
        self.assertEqual(result, {"nmap": "7.94+dfsg-3build2", "missing": None})

    def test_apt_candidates_without_apt_cache(self) -> None:
        with patch.object(system.shutil, "which", return_value=None):
            self.assertIsNone(apt_candidates(["nmap"]))

    def test_apt_candidates_empty(self) -> None:
        self.assertEqual(apt_candidates([]), {})


class RunOperationsTests(unittest.TestCase):
    def test_events_and_log(self) -> None:
        catalog = make_catalog()
        nmap = catalog.resolve("nmap")[0]
        operations = [
            Operation(nmap, "echo", ["/bin/sh", "-c", "echo hello"]),
            Operation(None, "skip", None, "already installed"),
            Operation(nmap, "fail", ["/bin/sh", "-c", "exit 4"]),
        ]
        events: list[dict] = []
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "run.log"
            run_operations(operations, events.append, log_path=log)
            text = log.read_text(encoding="utf-8")
        self.assertTrue(any(e["type"] == "start" for e in events))
        self.assertTrue(any(e["type"] == "line" and e.get("text") == "hello" for e in events))
        results = [e for e in events if e["type"] == "result"]
        self.assertEqual([e["status"] for e in results], ["ok", "skipped", "failed"])
        self.assertEqual(results[2]["detail"], "exit 4")
        self.assertEqual(events[-1]["type"], "done")
        self.assertEqual(events[-1]["log"], str(log))
        self.assertIn("$ ", text)
        self.assertIn("# exit 4", text)
        self.assertIn("# end", text)

    def test_unwritable_log_still_finishes(self) -> None:
        events: list[dict] = []
        operations = [Operation(None, "echo", ["/bin/sh", "-c", "echo ok"])]
        with tempfile.TemporaryDirectory() as tmp:
            # A directory is a valid Path but cannot be opened as a log file.
            run_operations(operations, events.append, log_path=Path(tmp))
        self.assertEqual(events[-1]["type"], "done")
        self.assertIsNone(events[-1]["log"])
        self.assertEqual([e["status"] for e in events if e["type"] == "result"],
                         ["ok"])

    def test_command_not_found(self) -> None:
        events: list[dict] = []
        operations = [Operation(None, "missing", ["definitely-not-a-real-binary-xyz"])]
        with tempfile.TemporaryDirectory() as tmp:
            run_operations(operations, events.append, log_path=Path(tmp) / "run.log")
        results = [e for e in events if e["type"] == "result"]
        self.assertEqual(results[0]["status"], "failed")
        self.assertEqual(results[0]["detail"], "exit 127")
        lines = [e["text"] for e in events if e["type"] == "line"]
        self.assertTrue(any("command not found" in line for line in lines))

    def test_stream_command_output(self) -> None:
        lines: list[str] = []
        code = stream_command(["/bin/sh", "-c", "printf '\\033[31mred\\033[0m\\n'"],
                              on_line=lines.append)
        self.assertEqual(code, 0)
        self.assertEqual(lines, ["red"])


if __name__ == "__main__":
    unittest.main()
