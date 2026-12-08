"""Shared fixtures for the SentinelCLI test suite."""

from __future__ import annotations

from sentinelcli.catalog import Catalog
from sentinelcli.system import Snapshot


def make_catalog() -> Catalog:
    return Catalog()


def make_snapshot(**overrides) -> Snapshot:
    data = {
        "os_name": "Ubuntu 24.04.5 LTS",
        "os_version": "24.04",
        "distro_id": "ubuntu",
        "codename": "noble",
        "kernel": "6.8.0-test",
        "apt_version": "2.8.4",
        "snap_version": "2.78",
        "is_root": False,
        "sudo_available": True,
        "sudo_cached": True,
        "installed_apt": frozenset(),
        "installed_snap": frozenset(),
        "apt_unavailable": frozenset(),
        "apt_checked": True,
        "apt_lists_age_days": 1.5,
    }
    data.update(overrides)
    return Snapshot(**data)
