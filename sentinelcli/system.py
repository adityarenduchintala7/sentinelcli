"""Ubuntu detection, privilege handling and package operations."""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from .catalog import Catalog, Package
from .util import command_line, new_log_path, sanitize_output

APT_ENV = (
    "DEBIAN_FRONTEND=noninteractive",
    "NEEDRESTART_SUSPEND=1",
    "LC_ALL=C",
)
APT_OPTS = (
    "-o", "Dpkg::Options::=--force-confdef",
    "-o", "Dpkg::Options::=--force-confold",
)


@dataclass
class Snapshot:
    os_name: str = "Ubuntu"
    os_version: str = ""
    distro_id: str = "ubuntu"
    codename: str = "noble"
    kernel: str = ""
    apt_version: str | None = None
    snap_version: str | None = None
    is_root: bool = False
    sudo_available: bool = False
    sudo_cached: bool = False
    installed_apt: frozenset[str] = field(default_factory=frozenset)
    installed_snap: frozenset[str] = field(default_factory=frozenset)
    apt_unavailable: frozenset[str] = field(default_factory=frozenset)
    apt_checked: bool = False
    apt_lists_age_days: float | None = None

    @property
    def supported_distro(self) -> bool:
        return self.distro_id in ("ubuntu", "debian", "linuxmint", "pop")

    @property
    def privilege_label(self) -> str:
        if self.is_root:
            return "ROOT"
        if not self.sudo_available:
            return "NO SUDO"
        return "SUDO CACHED" if self.sudo_cached else "SUDO LOCKED"

    @property
    def can_install(self) -> bool:
        return self.apt_version is not None

    def is_installed(self, pkg: Package) -> bool:
        names = self.installed_apt if pkg.source == "apt" else self.installed_snap
        return pkg.package in names

    def is_available(self, pkg: Package) -> bool:
        if pkg.source == "snap":
            return self.snap_version is not None
        if not self.apt_checked:
            return True
        return pkg.package not in self.apt_unavailable


# ---------------------------------------------------------------------------
# detection


def _read_os_release() -> dict[str, str]:
    data: dict[str, str] = {}
    try:
        text = Path("/etc/os-release").read_text(encoding="utf-8")
    except OSError:
        return data
    for line in text.splitlines():
        if "=" not in line or line.startswith("#"):
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        data[key] = value.replace("\\\"", "\"").replace("\\$", "$")
    return data


def _run(argv: list[str], timeout: float | None = 20) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            timeout=timeout,
            env={**os.environ, "LC_ALL": "C"},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess(argv, 127, "", str(exc))


def _apt_version() -> str | None:
    if not shutil.which("apt-get"):
        return None
    result = _run(["apt-get", "--version"], timeout=5)
    first = result.stdout.splitlines()[0] if result.stdout else ""
    match = re.search(r"apt\s+([^\s]+)", first)
    return match.group(1) if match else (first or "apt")


def _snap_version() -> str | None:
    if not shutil.which("snap"):
        return None
    result = _run(["snap", "--version"], timeout=5)
    first = result.stdout.splitlines()[0] if result.stdout else ""
    match = re.search(r"snap\s+([^\s]+)", first)
    return match.group(1) if match else (first or "snap")


def installed_apt_packages() -> frozenset[str]:
    if not shutil.which("dpkg-query"):
        return frozenset()
    result = _run(["dpkg-query", "-W", "-f=${binary:Package}\t${Status}\n"])
    installed: set[str] = set()
    for line in result.stdout.splitlines():
        if "\t" not in line:
            continue
        name, status = line.split("\t", 1)
        if "installed" in status and "not-installed" not in status:
            installed.add(name)
            installed.add(name.split(":", 1)[0])
    return frozenset(installed)


def installed_snap_packages() -> frozenset[str]:
    if not shutil.which("snap"):
        return frozenset()
    result = _run(["snap", "list"], timeout=8)
    if result.returncode != 0:
        return frozenset()
    names: set[str] = set()
    for line in result.stdout.splitlines()[1:]:
        parts = line.split()
        if parts:
            names.add(parts[0])
    return frozenset(names)


def parse_policy(text: str) -> dict[str, dict[str, str]]:
    blocks: dict[str, dict[str, str]] = {}
    current: str | None = None
    for line in text.splitlines():
        if line and not line[0].isspace() and line.endswith(":"):
            current = line[:-1].strip()
            blocks[current] = {}
            continue
        if current and ":" in line:
            key, value = line.strip().split(":", 1)
            blocks[current][key.strip()] = value.strip()
    return blocks


def apt_policy(packages: Iterable[str]) -> dict[str, dict[str, str]]:
    names = sorted(set(packages))
    if not names or not shutil.which("apt-cache"):
        return {}
    result = _run(["apt-cache", "policy", *names], timeout=30)
    return parse_policy(result.stdout)


def apt_candidates(packages: Iterable[str]) -> dict[str, str | None] | None:
    names = sorted(set(packages))
    if not names:
        return {}
    if not shutil.which("apt-cache"):
        return None
    result = _run(["apt-cache", "policy", *names], timeout=30)
    if result.returncode != 0 and not result.stdout:
        return None
    blocks = parse_policy(result.stdout)
    answer: dict[str, str | None] = {}
    for name in names:
        candidate = blocks.get(name, {}).get("Candidate")
        answer[name] = None if not candidate or candidate == "(none)" else candidate
    return answer


def apt_lists_age_days() -> float | None:
    directory = Path("/var/lib/apt/lists")
    try:
        entries = [entry for entry in directory.iterdir()
                   if entry.is_file() and entry.name not in ("lock", "partial")]
    except OSError:
        return None
    if not entries:
        return None
    newest = max(entry.stat().st_mtime for entry in entries)
    return max(0.0, (time.time() - newest) / 86400)


def _sudo_cached() -> bool:
    if os.geteuid() == 0:
        return True
    if not shutil.which("sudo"):
        return False
    return _run(["sudo", "-n", "true"], timeout=3).returncode == 0


def detect(catalog: Catalog | None = None, *, check_apt: bool = True) -> Snapshot:
    osr = _read_os_release()
    snapshot = Snapshot(
        os_name=osr.get("PRETTY_NAME") or osr.get("NAME") or "Linux",
        os_version=osr.get("VERSION_ID", ""),
        distro_id=osr.get("ID", "").lower(),
        codename=osr.get("VERSION_CODENAME", ""),
        kernel=platform.release(),
        apt_version=_apt_version(),
        snap_version=_snap_version(),
        is_root=os.geteuid() == 0,
        sudo_available=shutil.which("sudo") is not None,
        installed_apt=installed_apt_packages(),
        installed_snap=installed_snap_packages(),
        apt_lists_age_days=apt_lists_age_days(),
    )
    snapshot.sudo_cached = _sudo_cached()
    if check_apt and catalog is not None and snapshot.apt_version:
        candidates = apt_candidates(
            pkg.package for pkg in catalog.packages if pkg.source == "apt"
        )
        if candidates is not None:
            snapshot.apt_checked = True
            snapshot.apt_unavailable = frozenset(
                name for name, candidate in candidates.items() if candidate is None
            )
    return snapshot


# ---------------------------------------------------------------------------
# commands


def _prefix(snapshot: Snapshot) -> list[str]:
    if snapshot.is_root:
        return []
    return ["sudo", "-n"]


def _apt_prefix(snapshot: Snapshot) -> list[str]:
    return [*_prefix(snapshot), "env", *APT_ENV, "apt-get"]


def install_command(pkg: Package, snapshot: Snapshot) -> list[str]:
    if pkg.source == "snap":
        cmd = [*_prefix(snapshot), "snap", "install", pkg.package]
        if pkg.classic:
            cmd.append("--classic")
        return cmd
    return [*_apt_prefix(snapshot), "install", "-y", *APT_OPTS, pkg.package]


def remove_command(pkg: Package, snapshot: Snapshot) -> list[str]:
    if pkg.source == "snap":
        return [*_prefix(snapshot), "snap", "remove", pkg.package]
    return [*_apt_prefix(snapshot), "remove", "-y", pkg.package]


def update_command(snapshot: Snapshot) -> list[str]:
    return [*_apt_prefix(snapshot), "update"]


def display_install(pkg: Package, snapshot: Snapshot) -> str:
    sudo = "" if snapshot.is_root else "sudo "
    if pkg.source == "snap":
        return f"{sudo}snap install {pkg.package}" + (" --classic" if pkg.classic else "")
    return f"{sudo}apt-get install -y {pkg.package}"


def display_remove(pkg: Package, snapshot: Snapshot) -> str:
    sudo = "" if snapshot.is_root else "sudo "
    if pkg.source == "snap":
        return f"{sudo}snap remove {pkg.package}"
    return f"{sudo}apt-get remove -y {pkg.package}"


def auth_sudo(snapshot: Snapshot, *, interactive: bool = True) -> bool:
    """Ensure a sudo ticket is available, prompting only when allowed."""
    if snapshot.is_root:
        return True
    if not shutil.which("sudo"):
        return False
    if _run(["sudo", "-n", "true"], timeout=3).returncode == 0:
        snapshot.sudo_cached = True
        return True
    if not interactive:
        return False
    try:
        result = subprocess.run(["sudo", "-v"], check=False)
    except OSError:
        return False
    snapshot.sudo_cached = result.returncode == 0
    return snapshot.sudo_cached


# ---------------------------------------------------------------------------
# operations


@dataclass
class Operation:
    package: Package | None
    label: str
    command: list[str] | None
    skip: str | None = None


def plan_install(packages: Iterable[Package], snapshot: Snapshot) -> list[Operation]:
    operations: list[Operation] = []
    seen: set[tuple[str, str]] = set()
    for pkg in packages:
        key = (pkg.source, pkg.package)
        if key in seen:
            continue
        seen.add(key)
        if snapshot.is_installed(pkg):
            operations.append(Operation(pkg, pkg.name, None, "already installed"))
        elif not snapshot.is_available(pkg):
            detail = "snap is not installed" if pkg.is_snap else "not in apt sources"
            operations.append(Operation(pkg, pkg.name, None, detail))
        else:
            operations.append(Operation(pkg, pkg.name, install_command(pkg, snapshot)))
    return operations


def plan_remove(packages: Iterable[Package], snapshot: Snapshot) -> list[Operation]:
    operations: list[Operation] = []
    seen: set[tuple[str, str]] = set()
    for pkg in packages:
        key = (pkg.source, pkg.package)
        if key in seen:
            continue
        seen.add(key)
        if not snapshot.is_installed(pkg):
            operations.append(Operation(pkg, pkg.name, None, "not installed"))
        else:
            operations.append(Operation(pkg, pkg.name, remove_command(pkg, snapshot)))
    return operations


def plan_update(snapshot: Snapshot) -> list[Operation]:
    return [Operation(None, "apt package indexes", update_command(snapshot))]


def stream_command(argv: list[str], *,
                  on_line: Callable[[str], None] | None = None,
                  log_file=None) -> int:
    """Run a command and stream sanitised stdout/stderr lines."""
    env = {**os.environ, "NO_COLOR": "1"}
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            bufsize=1,
            env=env,
        )
    except FileNotFoundError:
        if on_line:
            on_line(f"command not found: {argv[0]}")
        return 127
    except OSError as exc:
        if on_line:
            on_line(f"cannot run {argv[0]}: {exc}")
        return 126
    assert proc.stdout is not None
    try:
        try:
            for raw in proc.stdout:
                clean = sanitize_output(raw)
                if log_file is not None:
                    try:
                        log_file.write(clean + "\n")
                        log_file.flush()
                    except OSError:
                        pass
                if on_line and clean:
                    on_line(clean)
            return proc.wait()
        except KeyboardInterrupt:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            raise
    finally:
        proc.stdout.close()


def run_operations(operations: list[Operation],
                   emit: Callable[[dict], None],
                   *, log_path: Path | None = None) -> None:
    """Execute a plan synchronously, emitting progress events.

    Events: ``start``, ``line``, ``result`` (per operation), ``done``.
    """
    if log_path is None:
        try:
            log_path = new_log_path()
        except OSError:
            log_path = None
    log_file = None
    if log_path is not None:
        try:
            log_file = log_path.open("w", encoding="utf-8", errors="replace")
            log_file.write(
                f"# SentinelCLI operation log · {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
            )
        except OSError:
            log_file = None
            log_path = None
    try:
        for index, op in enumerate(operations):
            emit({"type": "start", "index": index, "label": op.label,
                  "package": op.package.id if op.package else None,
                  "command": command_line(op.command) if op.command else None})
            if op.skip:
                if log_file:
                    log_file.write(f"# skipped {op.label}: {op.skip}\n")
                emit({"type": "result", "index": index, "status": "skipped",
                      "detail": op.skip})
                continue
            assert op.command is not None
            cmdline = command_line(op.command)
            if log_file:
                log_file.write(f"\n$ {cmdline}\n")
                log_file.flush()
            emit({"type": "line", "index": index, "text": f"$ {cmdline}"})
            code = stream_command(
                op.command,
                on_line=lambda line, i=index: emit(
                    {"type": "line", "index": i, "text": line}
                ),
                log_file=log_file,
            )
            if code == 0:
                status, detail = "ok", "done"
            else:
                status, detail = "failed", f"exit {code}"
            if log_file:
                log_file.write(f"# exit {code}\n")
                log_file.flush()
            emit({"type": "result", "index": index, "status": status,
                  "detail": detail})
    except Exception as exc:  # keep the TUI alive on unexpected failures
        emit({"type": "fatal", "text": str(exc)})
    finally:
        if log_file:
            log_file.write("\n# end\n")
            try:
                log_file.close()
            except OSError:
                pass
        emit({"type": "done", "log": str(log_path) if log_path else None})
