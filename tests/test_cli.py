"""CLI behaviour tests that never touch the real package manager."""

from __future__ import annotations

import io
import json
import os
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from unittest.mock import patch

from sentinelcli import cli
from sentinelcli.catalog import Catalog
from tests.support import make_catalog, make_snapshot


def run_cli(args: list[str], snapshot=None, *, candidates=None, policy=None,
            stdin=None):
    snapshot = snapshot or make_snapshot()
    out, err = io.StringIO(), io.StringIO()
    with ExitStack() as stack:
        stack.enter_context(redirect_stdout(out))
        stack.enter_context(redirect_stderr(err))
        stack.enter_context(patch.object(cli, "_state", return_value=snapshot))
        if candidates is not None:
            stack.enter_context(patch.object(cli, "apt_candidates", return_value=candidates))
        if policy is not None:
            stack.enter_context(patch.object(cli, "apt_policy", return_value=policy))
        if stdin is not None:
            stack.enter_context(patch.object(cli.sys, "stdin", stdin))
        code = cli.main(args)
    return code, out.getvalue(), err.getvalue()


class GlobalFlagTests(unittest.TestCase):
    def test_flags_are_extracted_anywhere(self) -> None:
        cleaned, options = cli._extract_globals(
            ["list", "--no-color", "--ascii", "--theme", "mono", "-c", "cyber"])
        self.assertEqual(cleaned, ["list", "-c", "cyber"])
        self.assertTrue(options.no_color)
        self.assertTrue(options.ascii)
        self.assertEqual(options.theme, "mono")

    def test_theme_equals_form(self) -> None:
        cleaned, options = cli._extract_globals(["--theme=mono", "list"])
        self.assertEqual(cleaned, ["list"])
        self.assertEqual(options.theme, "mono")

    def test_bad_theme(self) -> None:
        with self.assertRaises(cli.CliError):
            cli._extract_globals(["--theme", "solarized", "list"])

    def test_missing_theme_value(self) -> None:
        with self.assertRaises(cli.CliError):
            cli._extract_globals(["--theme"])

    def test_environment_defaults(self) -> None:
        with patch.dict(os.environ, {"SENTINELCLI_ASCII": "0", "SENTINELCLI_THEME": "mono"}):
            _, options = cli._extract_globals([])
        self.assertFalse(options.ascii)
        self.assertEqual(options.theme, "mono")

        with patch.dict(os.environ, {"SENTINELCLI_ASCII": "1"}):
            _, options = cli._extract_globals([])
        self.assertTrue(options.ascii)


class ListTests(unittest.TestCase):
    def test_list_text(self) -> None:
        code, out, err = run_cli(["list", "-c", "essentials"])
        self.assertEqual(code, 0, err)
        self.assertIn("SENTINELCLI", out)
        self.assertIn("ESSENTIALS", out)
        self.assertIn("Unzip", out)
        self.assertNotIn("\x1b[", out)

    def test_list_json(self) -> None:
        code, out, err = run_cli(["list", "--json", "-c", "snap"])
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["count"], 8)
        self.assertEqual(payload["catalog"], "SentinelCLI")
        self.assertEqual(len(payload["packages"]), 8)
        first = payload["packages"][0]
        self.assertIn("installed", first)
        self.assertIn("available", first)

    def test_unknown_category(self) -> None:
        code, out, err = run_cli(["list", "-c", "nope"])
        self.assertEqual(code, 2)
        self.assertIn("unknown category", err)


class SearchTests(unittest.TestCase):
    def test_search_text(self) -> None:
        code, out, err = run_cli(["search", "nmap"])
        self.assertEqual(code, 0, err)
        self.assertIn("Nmap", out)
        self.assertIn("Zenmap", out)
        self.assertIn('"nmap"', out)

    def test_search_json(self) -> None:
        code, out, err = run_cli(["search", "--json", "password"])
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["query"], "password")
        self.assertIn("keepassxc", {p["id"] for p in payload["catalog"]})

    def test_empty_search(self) -> None:
        code, out, err = run_cli(["search", "zzzz-not-a-package"])
        self.assertEqual(code, 0)
        self.assertIn("no catalog entries matched", out)

    def test_search_apt(self) -> None:
        with patch.object(cli, "_apt_search",
                          return_value=[("cowsay", "A talking cow")]):
            code, out, err = run_cli(["search", "--apt", "cow"])
        self.assertEqual(code, 0, err)
        self.assertIn("APT INDEX", out)
        self.assertIn("cowsay", out)


class InfoTests(unittest.TestCase):
    POLICY = {"nmap": {"Installed": "(none)", "Candidate": "7.94"}}

    def test_info_catalog(self) -> None:
        code, out, err = run_cli(["info", "nmap"], policy=self.POLICY)
        self.assertEqual(code, 0, err)
        self.assertIn("Nmap", out)
        self.assertIn("7.94", out)
        self.assertIn("sudo apt-get install -y nmap", out)

    def test_info_json(self) -> None:
        code, out, err = run_cli(["info", "--json", "nmap"], policy=self.POLICY)
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["id"], "nmap")
        self.assertTrue(payload["available"])
        self.assertFalse(payload["installed"])
        self.assertEqual(payload["apt_candidate"], "7.94")

    def test_info_raw_apt_package(self) -> None:
        code, out, err = run_cli(
            ["info", "cowsay"], candidates={"cowsay": "6.0"},
            policy={"cowsay": {"Installed": "(none)", "Candidate": "6.0"}})
        self.assertEqual(code, 0, err)
        self.assertIn("Uncatalogued apt package", out)
        self.assertIn("not installed", out)

    def test_info_unknown(self) -> None:
        code, out, err = run_cli(["info", "not-real"], candidates={})
        self.assertEqual(code, 2)
        self.assertIn("no catalog entry or apt package", err)


class InstallTests(unittest.TestCase):
    CANDIDATES = {"nmap": "7.94", "wireshark": "4.2.0"}

    def test_dry_run_shows_plan_without_sudo(self) -> None:
        code, out, err = run_cli(
            ["install", "-n", "nmap", "code"], candidates=self.CANDIDATES)
        self.assertEqual(code, 0, err)
        self.assertIn("DRY RUN", out)
        self.assertIn("sudo apt-get install -y nmap", out)
        self.assertIn("sudo snap install code --classic", out)
        self.assertIn("targets: 2", out)
        self.assertIn("1 apt", out)
        self.assertIn("1 snap", out)

    def test_dry_run_as_root_has_no_sudo(self) -> None:
        code, out, err = run_cli(
            ["install", "-n", "nmap"], make_snapshot(is_root=True),
            candidates=self.CANDIDATES)
        self.assertEqual(code, 0, err)
        self.assertIn("    apt-get install -y nmap", out)
        self.assertNotIn("sudo apt-get install", out)

    def test_unknown_apt_package_is_rejected(self) -> None:
        code, out, err = run_cli(
            ["install", "-n", "cowsay"], candidates={"cowsay": None})
        self.assertEqual(code, 2)
        self.assertIn("not found in apt sources", err)

    def test_missing_snap_is_rejected(self) -> None:
        code, out, err = run_cli(
            ["install", "-n", "code"], make_snapshot(snap_version=None))
        self.assertEqual(code, 2)
        self.assertIn("snap is not installed", err)

    def test_already_installed_is_skipped(self) -> None:
        snapshot = make_snapshot(installed_apt=frozenset({"nmap"}))
        code, out, err = run_cli(["install", "nmap"], snapshot)
        self.assertEqual(code, 0, err)
        self.assertIn("already installed", out)
        self.assertIn("nothing to do", out)

    def test_no_yes_without_tty_is_refused(self) -> None:
        code, out, err = run_cli(
            ["install", "nmap"], candidates=self.CANDIDATES, stdin=io.StringIO())
        self.assertEqual(code, 2)
        self.assertIn("refusing to change the system", err)
        self.assertIn("--yes", err)

    def test_ambiguous_name(self) -> None:
        code, out, err = run_cli(
            ["install", "-n", "password"], candidates=self.CANDIDATES)
        self.assertEqual(code, 2)
        self.assertIn("ambiguous", err)

    def test_unsafe_raw_name_is_rejected(self) -> None:
        code, out, err = run_cli(
            ["install", "-n", "/bad"], candidates={})
        self.assertEqual(code, 2)
        self.assertIn("invalid package name", err)

    def test_unsafe_info_name_is_rejected(self) -> None:
        code, out, err = run_cli(["info", "/bad"], candidates={})
        self.assertEqual(code, 2)
        self.assertIn("invalid package name", err)

    def test_update_dry_run(self) -> None:
        code, out, err = run_cli(["update", "--dry-run"])
        self.assertEqual(code, 0, err)
        self.assertIn("apt-get update", out)
        self.assertIn("DRY RUN", out)

    def test_remove_dry_run(self) -> None:
        snapshot = make_snapshot(installed_apt=frozenset({"nmap"}))
        code, out, err = run_cli(["remove", "-n", "nmap"], snapshot)
        self.assertEqual(code, 0, err)
        self.assertIn("apt-get remove -y nmap", out)
        self.assertIn("DRY RUN", out)


class DoctorTests(unittest.TestCase):
    def test_doctor_json(self) -> None:
        code, out, err = run_cli(["doctor", "--json"])
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["ok"])
        labels = {check["check"] for check in payload["checks"]}
        self.assertIn("apt", labels)
        self.assertIn("sudo", labels)
        self.assertIn("catalog", labels)
        self.assertEqual(payload["snapshot"]["catalog"], 400)

    def test_doctor_text(self) -> None:
        code, out, err = run_cli(["doctor"])
        self.assertEqual(code, 0, err)
        self.assertIn("DIAGNOSTICS", out)
        self.assertIn("all critical checks passed", out)


class PreviewTests(unittest.TestCase):
    def test_preview_plain(self) -> None:
        code, out, err = run_cli(
            ["preview", "--plain", "--demo", "--width", "90", "--height", "24"])
        self.assertEqual(code, 0, err)
        self.assertIn("SENTINELCLI", out)
        self.assertIn("CATEGORIES", out)
        self.assertIn("CYBER LAB", out)
        self.assertNotIn("\x1b[", out)

    def test_preview_mono(self) -> None:
        code, out, err = run_cli(
            ["preview", "--theme", "mono", "--plain", "--width", "90", "--height", "24"])
        self.assertEqual(code, 0, err)
        self.assertIn("SENTINELCLI", out)

    def test_preview_unknown_category(self) -> None:
        code, out, err = run_cli(["preview", "-c", "nope"])
        self.assertEqual(code, 2)
        self.assertIn("unknown category", err)


class MiscTests(unittest.TestCase):
    def test_parser_has_all_commands(self) -> None:
        parser = cli.build_parser()
        text = parser.format_help()
        for command in ("tui", "list", "search", "info", "install",
                        "remove", "update", "doctor", "preview"):
            self.assertIn(command, text)

    def test_display_command_hides_internal_flags(self) -> None:
        command = ["sudo", "-n", "env", "DEBIAN_FRONTEND=noninteractive",
                   "LC_ALL=C", "apt-get", "install", "-y", "-o",
                   "Dpkg::Options::=--force-confdef", "nmap"]
        self.assertEqual(cli.display_command(command),
                         "sudo apt-get install nmap")

    def test_display_command_snap(self) -> None:
        self.assertEqual(
            cli.display_command(["sudo", "-n", "snap", "install", "code", "--classic"]),
            "sudo snap install code --classic")

    def test_version_output(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit) as caught:
            cli.main(["--version"])
        self.assertEqual(caught.exception.code, 0)
        self.assertIn("sentinelcli 1.0.0", out.getvalue())


if __name__ == "__main__":
    unittest.main()
