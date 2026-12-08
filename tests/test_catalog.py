"""Catalog integrity, search and resolution tests."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sentinelcli.catalog import Catalog, CatalogError, default_catalog_path
from tests.support import make_catalog, make_snapshot


class CatalogIntegrityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = make_catalog()

    def test_size_and_categories(self) -> None:
        self.assertEqual(len(self.catalog), 400)
        self.assertEqual(len(self.catalog.categories), 15)
        self.assertEqual(sum(self.catalog.count(c.id) for c in self.catalog.categories), 400)

    def test_unique_ids_and_targets(self) -> None:
        ids = [pkg.id for pkg in self.catalog.packages]
        targets = [(pkg.source, pkg.package) for pkg in self.catalog.packages]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(targets), len(set(targets)))

    def test_entries_are_valid(self) -> None:
        category_ids = {c.id for c in self.catalog.categories}
        for pkg in self.catalog.packages:
            self.assertIn(pkg.source, ("apt", "snap"), pkg.id)
            self.assertIn(pkg.category, category_ids, pkg.id)
            self.assertTrue(pkg.name.strip(), pkg.id)
            self.assertTrue(pkg.package.strip(), pkg.id)
            self.assertTrue(pkg.description.strip(), pkg.id)
            if pkg.is_snap:
                self.assertEqual(pkg.package, pkg.package.lower(), pkg.id)

    def test_categories_keep_insertion_order(self) -> None:
        self.assertEqual(
            [c.id for c in self.catalog.categories],
            ["essentials", "cyber", "arsenal", "wireless", "development",
             "containers", "networking", "media", "office", "internet",
             "utilities", "gaming", "virtualization", "education", "snap"],
        )

    def test_unknown_category_is_an_error(self) -> None:
        with self.assertRaises(CatalogError):
            self.catalog.packages_in("nope")

    def test_installed_targets(self) -> None:
        found = self.catalog.installed_targets({"nmap", "git"}, {"code"})
        self.assertIn("nmap", found)
        self.assertIn("git", found)
        self.assertIn("snap:code", found)
        self.assertNotIn("curl", found)


class SearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = make_catalog()

    def test_exact_name_ranks_first(self) -> None:
        hits = self.catalog.search("nmap")
        self.assertEqual(hits[0].id, "nmap")
        self.assertIn("zenmap", {p.id for p in hits})

    def test_multi_token_search(self) -> None:
        hits = self.catalog.search("password manager")
        ids = {p.id for p in hits}
        self.assertIn("keepassxc", ids)
        self.assertIn("snap:bitwarden", ids)

    def test_description_search(self) -> None:
        hits = self.catalog.search("packet capture")
        self.assertIn("wireshark", {p.id for p in hits})
        self.assertIn("tcpdump", {p.id for p in hits})

    def test_empty_and_missing_queries(self) -> None:
        self.assertEqual(self.catalog.search("   "), [])
        self.assertEqual(self.catalog.search("zzzz-no-such-package"), [])

    def test_search_is_case_insensitive(self) -> None:
        self.assertEqual(
            [p.id for p in self.catalog.search("NMAP")],
            [p.id for p in self.catalog.search("nmap")],
        )


class ResolveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = make_catalog()

    def test_package_name_beats_foreign_alias(self) -> None:
        # Zenmap lists "nmap" as an alias; the real Nmap must still win.
        matches = self.catalog.resolve("nmap")
        self.assertEqual([p.id for p in matches], ["nmap"])

    def test_case_and_whitespace(self) -> None:
        self.assertEqual(self.catalog.resolve("  NMAP ")[0].id, "nmap")

    def test_display_name(self) -> None:
        self.assertEqual(self.catalog.resolve("KeePassXC")[0].id, "keepassxc")

    def test_alias(self) -> None:
        self.assertEqual(self.catalog.resolve("keepass")[0].id, "keepassxc")

    def test_snap_target(self) -> None:
        self.assertEqual(self.catalog.resolve("code")[0].id, "snap:code")

    def test_unknown(self) -> None:
        self.assertEqual(self.catalog.resolve("not-a-package-at-all"), [])


class CatalogPathTests(unittest.TestCase):
    def test_default_path_exists(self) -> None:
        self.assertTrue(default_catalog_path().is_file())

    def test_environment_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "catalog.json"
            path.write_text('{"categories": [], "packages": []}', encoding="utf-8")
            with patch.dict(os.environ, {"SENTINELCLI_CATALOG": str(path)}):
                self.assertEqual(default_catalog_path(), path)
                with self.assertRaises(CatalogError):
                    Catalog()

    def test_missing_file_is_a_catalog_error(self) -> None:
        with self.assertRaises(CatalogError):
            Catalog("/nonexistent/sentinelcli-catalog.json")

    def test_unsafe_package_name_is_rejected(self) -> None:
        payload = {
            "categories": [{"id": "test", "name": "Test", "tagline": ""}],
            "packages": [{
                "id": "bad", "name": "Bad", "source": "apt",
                "package": "-o", "category": "test",
                "description": "Injected option",
            }],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "catalog.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(CatalogError):
                Catalog(path)


class PackageTests(unittest.TestCase):
    def test_to_dict_and_flags(self) -> None:
        catalog = make_catalog()
        code = catalog.resolve("code")[0]
        data = code.to_dict()
        self.assertEqual(data["source"], "snap")
        self.assertTrue(data["classic"])
        self.assertTrue(code.is_snap)
        self.assertIn("snap install", code.command_label)
        self.assertEqual(code.package, "code")

    def test_installed_flags(self) -> None:
        catalog = make_catalog()
        nmap = catalog.resolve("nmap")[0]
        snapshot = make_snapshot(installed_apt=frozenset({"nmap"}))
        self.assertTrue(snapshot.is_installed(nmap))
        self.assertTrue(snapshot.is_available(nmap))
        self.assertFalse(make_snapshot(installed_apt=frozenset()).is_installed(nmap))


if __name__ == "__main__":
    unittest.main()
