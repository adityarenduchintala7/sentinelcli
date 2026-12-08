"""Catalog model, search and resolver for SentinelCLI."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

SOURCES = ("apt", "snap")
PACKAGE_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]*(?::[a-z0-9-]+)?$")


class CatalogError(RuntimeError):
    pass


@dataclass(frozen=True)
class Category:
    id: str
    name: str
    tagline: str


@dataclass(frozen=True)
class Package:
    id: str
    name: str
    source: str
    package: str
    category: str
    description: str
    aliases: tuple[str, ...] = ()
    note: str | None = None
    classic: bool = False

    @property
    def is_snap(self) -> bool:
        return self.source == "snap"

    @property
    def command_label(self) -> str:
        if self.is_snap:
            return "snap install " + self.package + (" --classic" if self.classic else "")
        return "apt-get install " + self.package

    def to_dict(self) -> dict:
        data = {
            "id": self.id,
            "name": self.name,
            "source": self.source,
            "package": self.package,
            "category": self.category,
            "description": self.description,
        }
        if self.aliases:
            data["aliases"] = list(self.aliases)
        if self.note:
            data["note"] = self.note
        if self.classic:
            data["classic"] = True
        return data


def default_catalog_path() -> Path:
    override = os.environ.get("SENTINELCLI_CATALOG")
    if override:
        return Path(override).expanduser()
    return Path(__file__).with_name("data") / "catalog.json"


class Catalog:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else default_catalog_path()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise CatalogError(f"cannot read catalog {self.path}: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise CatalogError(f"invalid catalog {self.path}: {exc}") from exc

        self.name = str(data.get("name") or "SentinelCLI")
        self.version = data.get("version", 1)
        categories: list[Category] = []
        seen_categories: set[str] = set()
        for raw in data.get("categories", []):
            try:
                category = Category(
                    id=str(raw["id"]),
                    name=str(raw["name"]),
                    tagline=str(raw.get("tagline", "")),
                )
            except (KeyError, TypeError) as exc:
                raise CatalogError(f"bad category entry: {raw!r}") from exc
            if category.id in seen_categories:
                raise CatalogError(f"duplicate category id: {category.id}")
            seen_categories.add(category.id)
            categories.append(category)
        if not categories:
            raise CatalogError("catalog has no categories")
        self.categories = tuple(categories)
        self._category_by_id = {c.id: c for c in categories}

        packages: list[Package] = []
        seen_ids: set[str] = set()
        seen_targets: set[tuple[str, str]] = set()
        for raw in data.get("packages", []):
            if not isinstance(raw, dict):
                raise CatalogError(f"bad package entry: {raw!r}")
            try:
                pkg = Package(
                    id=str(raw["id"]),
                    name=str(raw["name"]),
                    source=str(raw["source"]),
                    package=str(raw["package"]),
                    category=str(raw["category"]),
                    description=str(raw["description"]),
                    aliases=tuple(str(a) for a in raw.get("aliases", [])),
                    note=str(raw["note"]) if raw.get("note") else None,
                    classic=bool(raw.get("classic", False)),
                )
            except KeyError as exc:
                raise CatalogError(f"bad package entry {raw!r}: missing {exc}") from exc
            if pkg.source not in SOURCES:
                raise CatalogError(f"{pkg.id}: unknown source {pkg.source!r}")
            if pkg.category not in self._category_by_id:
                raise CatalogError(f"{pkg.id}: unknown category {pkg.category!r}")
            if not PACKAGE_RE.fullmatch(pkg.package):
                raise CatalogError(f"{pkg.id}: unsafe package name {pkg.package!r}")
            if pkg.id in seen_ids:
                raise CatalogError(f"duplicate package id: {pkg.id}")
            target = (pkg.source, pkg.package)
            if target in seen_targets:
                raise CatalogError(f"duplicate target: {pkg.source}:{pkg.package}")
            seen_ids.add(pkg.id)
            seen_targets.add(target)
            packages.append(pkg)
        if not packages:
            raise CatalogError("catalog has no packages")
        self.packages = tuple(packages)
        self._by_id = {p.id: p for p in packages}
        self._by_target = {(p.source, p.package): p for p in packages}
        self._by_category: dict[str, list[Package]] = {c.id: [] for c in categories}
        for pkg in packages:
            self._by_category[pkg.category].append(pkg)
        self._package_name = {p.package for p in packages}

        # Lower-cased search haystacks, built once.
        self._haystacks: dict[str, str] = {}
        for pkg in packages:
            cat = self._category_by_id[pkg.category]
            parts = [pkg.name, pkg.package, pkg.id, pkg.description, cat.name, cat.tagline]
            parts.extend(pkg.aliases)
            self._haystacks[pkg.id] = " ".join(parts).casefold()

    # -- lookups ----------------------------------------------------------
    def category(self, category_id: str) -> Category:
        try:
            return self._category_by_id[category_id]
        except KeyError as exc:
            raise CatalogError(f"unknown category: {category_id}") from exc

    def packages_in(self, category_id: str) -> list[Package]:
        self.category(category_id)
        return list(self._by_category[category_id])

    def count(self, category_id: str) -> int:
        return len(self._by_category[category_id])

    def get(self, package_id: str) -> Package | None:
        return self._by_id.get(package_id)

    def get_target(self, source: str, package: str) -> Package | None:
        return self._by_target.get((source, package))

    def has_package_name(self, package: str) -> bool:
        return package in self._package_name

    def installed_targets(self, apt_installed: set[str],
                          snap_installed: set[str]) -> set[str]:
        found: set[str] = set()
        for pkg in self.packages:
            names = apt_installed if pkg.source == "apt" else snap_installed
            if pkg.package in names:
                found.add(pkg.id)
        return found

    # -- search -----------------------------------------------------------
    def search(self, query: str) -> list[Package]:
        q = " ".join(query.casefold().split())
        if not q:
            return []
        tokens = q.split()
        scored: list[tuple[int, str, Package]] = []
        for pkg in self.packages:
            haystack = self._haystacks[pkg.id]
            if not all(token in haystack for token in tokens):
                continue
            names = [pkg.name.casefold(), pkg.package.casefold(),
                     pkg.id.casefold(), *(a.casefold() for a in pkg.aliases)]
            if q in names:
                score = 0
            elif any(name.startswith(q) for name in names):
                score = 1
            elif any(q in name for name in names):
                score = 2
            elif any(t in pkg.description.casefold() for t in tokens):
                score = 3
            else:
                score = 4
            scored.append((score, pkg.name.casefold(), pkg))
        scored.sort(key=lambda item: (item[0], item[1], item[2].category))
        return [pkg for _, _, pkg in scored]

    def resolve(self, term: str) -> list[Package]:
        """Return exact matches, preferring id/package/name over aliases.

        A package's own name always beats another package's alias: ``nmap``
        resolves to Nmap even though Zenmap lists ``nmap`` as an alias.
        """
        q = " ".join(term.casefold().split())
        if not q:
            return []
        strong: list[Package] = []
        display: list[Package] = []
        aliased: list[Package] = []
        for pkg in self.packages:
            if q in (pkg.id.casefold(), pkg.package.casefold()):
                strong.append(pkg)
            elif q == pkg.name.casefold():
                display.append(pkg)
            elif any(q == alias.casefold() for alias in pkg.aliases):
                aliased.append(pkg)
        for tier in (strong, display, aliased):
            if tier:
                return tier
        return []

    def __len__(self) -> int:
        return len(self.packages)
