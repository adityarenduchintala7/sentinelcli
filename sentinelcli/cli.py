"""Command-line interface for SentinelCLI."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, replace
from pathlib import Path

from . import __version__
from .catalog import PACKAGE_RE, Catalog, CatalogError, Package
from .system import (
    Snapshot,
    apt_candidates,
    apt_policy,
    auth_sudo,
    detect,
    display_install,
    display_remove,
    plan_install,
    plan_remove,
    plan_update,
    stream_command,
    update_command,
)
from .theme import ASCII_GLYPHS, Glyphs, get_palette, unicode_ok
from .tui import render_preview
from .util import ANSI_RE, age_days, command_line, new_log_path, shorten, state_dir

__all__ = ["main"]

EXAMPLES = """\
examples:
  sentinelcli                          open the cyber console
  sentinelcli list -c cyber            browse the cyber catalog
  sentinelcli search nmap              search 400 curated packages
  sentinelcli info nmap                details and availability
  sentinelcli install nmap wireshark   review, then install with apt
  sentinelcli install -n code          dry-run a snap install
  sentinelcli update                   refresh apt indexes
  sentinelcli doctor                   check this machine
"""


class CliError(RuntimeError):
    def __init__(self, message: str, code: int = 2):
        super().__init__(message)
        self.code = code


class Paint:
    """Minimal CLI colour helper; honours NO_COLOR and non-TTY output."""

    def __init__(self, enabled: bool, theme: str = "sentinel"):
        self.enabled = enabled
        self.palette = get_palette("mono" if theme == "mono" else "sentinel")
        if self.palette.mono:
            self.enabled = False

    def __call__(self, text: object, role: str = "text", *,
                 bold: bool = False, dim: bool = False) -> str:
        text = str(text)
        if not self.enabled:
            return text
        style = self.palette.style(fg=role, bold=bold, dim=dim)
        seq = self.palette.ansi(style)
        return f"{seq}{text}\x1b[0m" if seq else text


def _unicode_glyphs(ascii_mode: bool) -> Glyphs:
    return ASCII_GLYPHS if ascii_mode or not unicode_ok() else Glyphs()


@dataclass
class Options:
    no_color: bool = False
    theme: str = "sentinel"
    ascii: bool = False


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() not in ("", "0", "false", "no", "off")


def _extract_globals(argv: list[str]) -> tuple[list[str], Options]:
    options = Options(
        no_color=bool(os.environ.get("NO_COLOR")),
        theme=os.environ.get("SENTINELCLI_THEME", "sentinel"),
        ascii=_env_flag("SENTINELCLI_ASCII"),
    )
    cleaned: list[str] = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--no-color":
            options.no_color = True
        elif arg == "--ascii":
            options.ascii = True
        elif arg == "--theme":
            if i + 1 >= len(argv):
                raise CliError("--theme needs a value (sentinel or mono)")
            options.theme = argv[i + 1]
            i += 1
        elif arg.startswith("--theme="):
            options.theme = arg.split("=", 1)[1]
        else:
            cleaned.append(arg)
        i += 1
    if options.theme not in ("sentinel", "mono"):
        raise CliError("--theme must be 'sentinel' or 'mono'")
    if options.no_color:
        options.theme = "mono"
    return cleaned, options


def _paint(options: Options) -> Paint:
    enabled = sys.stdout.isatty() and not options.no_color
    return Paint(enabled, options.theme)


def _width(default: int = 110) -> int:
    try:
        if sys.stdout.isatty():
            return max(64, min(shutil.get_terminal_size((default, 30)).columns, 160))
    except OSError:
        pass
    return default


def _fail(paint: Paint, message: str) -> int:
    print(paint("sentinelcli:", "red", bold=True) + " " + paint(message, "red"),
          file=sys.stderr)
    return 2


def _banner(paint: Paint, subtitle: str, glyphs: Glyphs) -> None:
    print()
    print(f"  {paint(glyphs.brand, 'magenta', bold=True)} "
          f"{paint('SENTINEL', 'cyan', bold=True)}"
          f"{paint('CLI', 'magenta', bold=True)}  "
          f"{paint('//  ' + subtitle.upper(), 'muted')}")


def _heading(paint: Paint, glyphs: Glyphs, title: str, detail: str = "") -> None:
    line = f"  {paint(glyphs.arrow, 'magenta', bold=True)} {paint(title.upper(), 'cyan', bold=True)}"
    if detail:
        line += "  " + paint(detail, "dim")
    print()
    print(line)


def _load_catalog() -> Catalog:
    return Catalog()


def _state(catalog: Catalog, check_apt: bool = True) -> Snapshot:
    return detect(catalog, check_apt=check_apt)


def _package_row(pkg: Package, snapshot: Snapshot, paint: Paint,
                 glyphs: Glyphs, width: int, *, show_category: bool = False) -> str:
    installed = snapshot.is_installed(pkg)
    available = snapshot.is_available(pkg)
    if installed:
        marker = paint(glyphs.ok, "lime", bold=True)
    elif not available:
        marker = paint("!", "red", bold=True)
    else:
        marker = paint(glyphs.dot, "dim")
    name_w = max(14, min(27, width // 4))
    name = shorten(pkg.name, name_w).ljust(name_w)
    source = paint(f"{'SNAP' if pkg.is_snap else 'APT':<4}",
                   "snap" if pkg.is_snap else "cyan")
    extra = ""
    if show_category:
        extra = "  " + paint(pkg.category.upper(), "dim")
    room = max(10, width - name_w - 18 - len(extra))
    desc = shorten(pkg.description, room)
    line = f"  {marker} {paint(name, 'text', bold=installed)}  {source}  " \
           f"{paint(desc, 'muted')}{extra}"
    if installed:
        line += "  " + paint("installed", "lime")
    elif not available:
        line += "  " + paint("unavailable", "red")
    return line


# ---------------------------------------------------------------------------
# commands


def cmd_list(args, catalog: Catalog, options: Options) -> int:
    snapshot = _state(catalog, check_apt=True)
    paint = _paint(options)
    glyphs = _unicode_glyphs(options.ascii)
    if args.category:
        try:
            catalog.category(args.category)
        except CatalogError:
            return _fail(paint, f"unknown category: {args.category}")
        category_ids = [args.category]
    else:
        category_ids = [c.id for c in catalog.categories]

    selected: list[Package] = []
    for cid in category_ids:
        for pkg in catalog.packages_in(cid):
            if args.installed and not snapshot.is_installed(pkg):
                continue
            if args.available and not snapshot.is_available(pkg):
                continue
            selected.append(pkg)

    if args.json:
        payload = {
            "catalog": catalog.name,
            "count": len(selected),
            "categories": [
                {"id": c.id, "name": c.name, "tagline": c.tagline,
                 "count": catalog.count(c.id)}
                for c in catalog.categories if c.id in category_ids
            ],
            "packages": [
                {**pkg.to_dict(),
                 "category_name": catalog.category(pkg.category).name,
                 "installed": snapshot.is_installed(pkg),
                 "available": snapshot.is_available(pkg)}
                for pkg in selected
            ],
        }
        print(json.dumps(payload, indent=2))
        return 0

    _banner(paint, "catalog // apt + snap", glyphs)
    showing = "installed " if args.installed else ("available " if args.available else "")
    print(f"  {paint(showing + 'packages', 'muted')}: "
          f"{paint(str(len(selected)), 'lime', bold=True)} of {len(catalog)}"
          f"  {paint('·', 'dim')}  {snapshot.os_name}")
    if not selected:
        print()
        print(paint("  nothing matched that filter.", "dim"))
        return 0
    width = _width()
    for cid in category_ids:
        packages = [p for p in selected if p.category == cid]
        if not packages:
            continue
        cat = catalog.category(cid)
        print()
        print(f"  {paint(glyphs.arrow, 'magenta', bold=True)} "
              f"{paint(cat.name.upper(), 'cyan', bold=True)}  "
              f"{paint(str(len(packages)), 'dim')}  "
              f"{paint(cat.tagline, 'dim')}")
        for pkg in packages:
            print(_package_row(pkg, snapshot, paint, glyphs, width))
    print()
    print(paint(f"  install with: sentinelcli install <name>   ·   details: sentinelcli info <name>", "dim"))
    return 0


def _apt_search(query: str, limit: int,
                exclude: set[str] | None = None) -> list[tuple[str, str]]:
    if not shutil.which("apt-cache"):
        return []
    exclude = exclude or set()
    try:
        result = subprocess.run(
            ["apt-cache", "search", "--", query],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, errors="replace",
            timeout=20, env={**os.environ, "LC_ALL": "C"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    rows: list[tuple[str, str]] = []
    for line in result.stdout.splitlines():
        if " - " not in line:
            continue
        name, desc = line.split(" - ", 1)
        name = name.strip()
        if name in exclude:
            continue
        if name.startswith("lib") and query.casefold() not in name.casefold():
            continue
        rows.append((name, desc.strip()))
        if len(rows) >= limit:
            break
    return rows


def cmd_search(args, catalog: Catalog, options: Options) -> int:
    query = " ".join(args.query).strip()
    if not query:
        return _fail(_paint(options), "search needs a query")
    paint = _paint(options)
    glyphs = _unicode_glyphs(options.ascii)
    hits = catalog.search(query)
    apt_hits: list[tuple[str, str]] = []
    if args.apt:
        curated = {p.package for p in catalog.packages if p.source == "apt"}
        apt_hits = _apt_search(query, args.limit, exclude=curated)

    if args.json:
        payload = {
            "query": query,
            "catalog": [
                {**pkg.to_dict(),
                 "category_name": catalog.category(pkg.category).name}
                for pkg in hits
            ],
            "apt": [{"package": name, "description": desc} for name, desc in apt_hits],
        }
        print(json.dumps(payload, indent=2))
        return 0

    snapshot = _state(catalog, check_apt=False)
    _banner(paint, "search // catalog" + (" + apt" if args.apt else ""), glyphs)
    print(f"  query {paint(json.dumps(query), 'text', bold=True)}  ·  "
          f"{paint(str(len(hits)), 'lime', bold=True)} catalog "
          f"{'hit' if len(hits) == 1 else 'hits'}")
    if hits:
        print()
        width = _width()
        for pkg in hits[: args.limit]:
            print(_package_row(pkg, snapshot, paint, glyphs, width,
                               show_category=True))
    else:
        print(paint("  no catalog entries matched.", "dim"))
    if apt_hits:
        print()
        print(f"  {paint(glyphs.arrow, 'magenta', bold=True)} "
              f"{paint('APT INDEX', 'cyan', bold=True)}  "
              f"{paint('packages outside the curated list', 'dim')}")
        for name, desc in apt_hits:
            print(f"    {paint(name.ljust(28), 'text')}  "
                  f"{paint(shorten(desc, max(20, _width() - 36)), 'muted')}")
    if not hits and not apt_hits:
        print(paint("  try a broader term, or sentinelcli list", "dim"))
    print()
    return 0


def cmd_info(args, catalog: Catalog, options: Options) -> int:
    paint = _paint(options)
    snapshot = _state(catalog, check_apt=True)
    records = []
    for term in args.terms:
        matches = catalog.resolve(term)
        if len(matches) > 1:
            names = ", ".join(f"{m.name} ({m.id})" for m in matches[:8])
            raise CliError(f"'{term}' is ambiguous: {names}")
        if matches:
            pkg = matches[0]
            raw = False
        else:
            _require_safe_package(term)
            candidates = apt_candidates([term])
            if not candidates or not candidates.get(term):
                suggestions = catalog.search(term)[:5]
                hint = ""
                if suggestions:
                    hint = " · did you mean " + ", ".join(p.name for p in suggestions) + "?"
                raise CliError(f"no catalog entry or apt package named '{term}'{hint}")
            pkg = _raw_package(term)
            raw = True
        policy = apt_policy([pkg.package]).get(pkg.package, {}) if pkg.source == "apt" else {}
        records.append((pkg, raw, policy))

    if args.json:
        out = []
        for pkg, raw, policy in records:
            out.append({
                **pkg.to_dict(),
                "raw": raw,
                "category_name": (catalog.category(pkg.category).name
                                  if not raw else None),
                "installed": snapshot.is_installed(pkg),
                "available": _info_available(pkg, raw, policy, snapshot),
                "apt_installed": policy.get("Installed"),
                "apt_candidate": policy.get("Candidate"),
            })
        print(json.dumps(out if len(out) > 1 else out[0], indent=2))
        return 0

    _banner(paint, "package file", _unicode_glyphs(options.ascii))
    for pkg, raw, policy in records:
        installed = snapshot.is_installed(pkg)
        available = _info_available(pkg, raw, policy, snapshot)
        print()
        print(f"  {paint(pkg.name, 'text', bold=True)}  "
              f"{paint('// ' + pkg.id, 'dim')}")
        print(f"  {paint('source', 'muted')}      {paint('SNAP' if pkg.is_snap else 'APT', 'snap' if pkg.is_snap else 'cyan', bold=True)}")
        if not raw:
            print(f"  {paint('category', 'muted')}    {paint(catalog.category(pkg.category).name, 'text')}")
        print(f"  {paint('package', 'muted')}     {paint(pkg.package, 'text')}")
        state = ("installed" if installed else
                 "unavailable" if not available else "not installed")
        state_role = "lime" if installed else "red" if not available else "muted"
        print(f"  {paint('state', 'muted')}       {paint(state, state_role, bold=installed)}")
        if policy:
            if policy.get("Candidate"):
                print(f"  {paint('candidate', 'muted')}   {paint(policy['Candidate'], 'text')}")
        if pkg.aliases:
            print(f"  {paint('aliases', 'muted')}     {paint(', '.join(pkg.aliases), 'dim')}")
        print(f"  {paint('install', 'muted')}     {paint(display_install(pkg, snapshot), 'cyan')}")
        print(f"  {paint('remove', 'muted')}      {paint(display_remove(pkg, snapshot), 'dim')}")
        if pkg.note:
            print(f"  {paint('note', 'muted')}        {paint(pkg.note, 'amber')}")
        print()
        print(f"  {paint(pkg.description, 'text')}")
    print()
    return 0


def _info_available(pkg: Package, raw: bool, policy: dict[str, str],
                    snapshot: Snapshot) -> bool:
    if raw:
        candidate = policy.get("Candidate")
        return bool(candidate and candidate != "(none)")
    return snapshot.is_available(pkg)


def _require_safe_package(name: str) -> None:
    if not PACKAGE_RE.fullmatch(name):
        raise CliError(f"invalid package name: {name!r}")


def _raw_package(name: str) -> Package:
    _require_safe_package(name)
    return Package(
        id=f"raw:{name}",
        name=name,
        source="apt",
        package=name,
        category="raw",
        description="Uncatalogued apt package",
    )


def _flatten_terms(terms: list[str]) -> list[str]:
    flat: list[str] = []
    for term in terms:
        for part in term.split(","):
            part = part.strip()
            if part:
                flat.append(part)
    return flat


def _resolve_targets(catalog: Catalog, terms: list[str]) -> list[Package]:
    resolved: list[Package] = []
    seen: set[tuple[str, str]] = set()
    for term in _flatten_terms(terms):
        matches = catalog.resolve(term)
        if len(matches) > 1:
            names = ", ".join(f"{m.name} ({m.id})" for m in matches[:8])
            raise CliError(f"'{term}' is ambiguous: {names}")
        pkg = matches[0] if matches else _raw_package(term)
        key = (pkg.source, pkg.package)
        if key not in seen:
            seen.add(key)
            resolved.append(pkg)
    return resolved


def _check_targets(catalog: Catalog, targets: list[Package], snapshot: Snapshot, *,
                   allow_warnings: bool) -> tuple[list[str], list[str]]:
    snap_names = [pkg.package for pkg in targets
                  if pkg.is_snap and not snapshot.is_installed(pkg)]
    if snap_names and not snapshot.snap_version:
        raise CliError("snap is not installed; install snapd or pick apt packages only")
    apt_names = [pkg.package for pkg in targets
                 if pkg.source == "apt" and not snapshot.is_installed(pkg)]
    if not apt_names:
        return [], []
    if not snapshot.apt_version:
        raise CliError("apt-get is not available on this system")
    candidates = apt_candidates(apt_names)
    if candidates is None:
        return ([], ["apt-cache is unavailable; package existence cannot be pre-checked"])
    missing = [name for name in apt_names if not candidates.get(name)]
    if not missing:
        return [], []
    if allow_warnings:
        return [], [f"not currently in apt indexes (a refresh may find them): {', '.join(missing)}"]
    raise CliError(
        "not found in apt sources: " + ", ".join(missing) +
        "\nrun 'sentinelcli update' first, or pass --update to refresh and install"
    )


def _print_plan(paint: Paint, glyphs: Glyphs, targets: list[Package],
                snapshot: Snapshot, ops, *, update: bool, dry_run: bool,
                allow_warnings: list[str]) -> None:
    _banner(paint, "install plan", glyphs)
    print(f"  {paint('targets', 'muted')}: {len(targets)}  "
          f"{paint('·', 'dim')}  "
          f"{paint(str(sum(1 for p in targets if p.source == 'apt')), 'cyan')} apt  "
          f"{paint(str(sum(1 for p in targets if p.source == 'snap')), 'snap')} snap")
    age = age_days(snapshot.apt_lists_age_days * 86400
                   if snapshot.apt_lists_age_days is not None else None)
    print(f"  {paint('indexes', 'muted')}: {age or 'unknown'}  "
          f"{paint('·', 'dim')}  "
          f"{paint('access', 'muted')}: {snapshot.privilege_label.lower()}")
    print()
    if update:
        sudo = "" if snapshot.is_root else "sudo "
        print(f"  {paint(glyphs.arrow, 'magenta', bold=True)} "
              f"{paint('refresh apt indexes', 'text', bold=True)}")
        print(f"    {paint(sudo + 'apt-get update', 'cyan')}")
    for op in ops:
        if op.skip:
            print(f"  {paint(glyphs.dot, 'amber', bold=True)} "
                  f"{paint(op.label, 'muted')}  "
                  f"{paint('— ' + op.skip, 'amber')}")
        else:
            print(f"  {paint(glyphs.arrow, 'magenta', bold=True)} "
                  f"{paint(op.label, 'text', bold=True)}")
            if op.package:
                print(f"    {paint(display_install(op.package, snapshot), 'cyan')}")
    for warning in allow_warnings:
        print()
        print(f"  {paint('!', 'amber', bold=True)} {paint(warning, 'amber')}")
    print()
    print(f"  {paint('nothing outside apt/snap is changed; sudo is used only for this job.', 'dim')}")
    if dry_run:
        print(f"  {paint('DRY RUN // no commands were executed.', 'amber', bold=True)}")


def _confirm(paint: Paint, prompt: str) -> bool:
    try:
        answer = input(f"  {paint('?', 'magenta', bold=True)} {prompt} "
                       f"{paint('[y/N]', 'dim')} ")
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    return answer.strip().casefold() in ("y", "yes")


def _open_log(prefix: str) -> tuple[Path | None, object | None]:
    try:
        path = new_log_path(prefix)
        handle = path.open("w", encoding="utf-8", errors="replace")
        handle.write(f"# SentinelCLI log · {path.name}\n")
        handle.flush()
        return path, handle
    except OSError:
        return None, None


def _execute(ops, paint: Paint, glyphs: Glyphs, *, title: str) -> int:
    log_path, log = _open_log("install")
    if log_path:
        print()
        print(f"  {paint('log', 'muted')}  {paint(str(log_path), 'dim')}")
    failed = 0
    ok = 0
    skipped = 0
    try:
        for op in ops:
            if op.skip:
                skipped += 1
                print(f"  {paint(glyphs.dot, 'amber', bold=True)} "
                      f"{paint(op.label, 'muted')}  {paint('— ' + op.skip, 'amber')}")
                continue
            assert op.command is not None
            print()
            print(f"  {paint(glyphs.arrow, 'magenta', bold=True)} "
                  f"{paint(op.label, 'text', bold=True)}")
            cmdline = command_line(op.command)
            print(f"    {paint(cmdline, 'dim')}")
            if log:
                log.write(f"\n$ {cmdline}\n")
                log.flush()
            prefix = "  " + glyphs.v + " "
            try:
                code = stream_command(
                    op.command,
                    on_line=lambda line: print(paint(prefix, "dim") + line),
                    log_file=log,
                )
            except KeyboardInterrupt:
                print()
                print(f"  {paint(glyphs.fail, 'red', bold=True)} "
                      f"{paint('interrupted', 'red')}")
                return 130
            if code == 0:
                ok += 1
                print(f"  {paint(glyphs.ok, 'lime', bold=True)} "
                      f"{paint(op.label, 'text', bold=True)}  {paint('done', 'lime')}")
            else:
                failed += 1
                print(f"  {paint(glyphs.fail, 'red', bold=True)} "
                      f"{paint(op.label, 'text', bold=True)}  "
                      f"{paint(f'failed (exit {code})', 'red')}")
        print()
        print(f"  {paint(title.upper(), 'cyan', bold=True)}  "
              f"{paint(str(ok), 'lime', bold=True)} ok  "
              f"{paint(str(failed), 'red' if failed else 'dim')} failed  "
              f"{paint(str(skipped), 'amber' if skipped else 'dim')} skipped")
        if log_path:
            print(f"  {paint('full log', 'dim')}  {paint(str(log_path), 'dim')}")
        if failed:
            print(f"  {paint('some operations failed; inspect the log above.', 'red')}")
        return 1 if failed else 0
    finally:
        if log:
            try:
                log.write("\n# end\n")
                log.close()
            except OSError:
                pass


def cmd_install(args, catalog: Catalog, options: Options) -> int:
    paint = _paint(options)
    glyphs = _unicode_glyphs(options.ascii)
    snapshot = _state(catalog, check_apt=True)
    targets = _resolve_targets(catalog, args.terms)
    warnings, hard_warnings = _check_targets(
        catalog, targets, snapshot, allow_warnings=bool(args.update))
    planning_snapshot = (replace(snapshot, apt_checked=False,
                                 apt_unavailable=frozenset())
                         if args.update else snapshot)
    ops = plan_install(targets, planning_snapshot)
    runnable = [op for op in ops if op.command]
    _print_plan(paint, glyphs, targets, snapshot, ops, update=args.update,
                dry_run=args.dry_run, allow_warnings=warnings + hard_warnings)
    if args.dry_run:
        return 0
    if not runnable:
        print(f"  {paint('nothing to do · all targets are already installed.', 'lime')}")
        print()
        return 0
    if not args.yes:
        if not sys.stdin.isatty():
            return _fail(paint, "refusing to change the system without --yes "
                                "when stdin is not a terminal")
        if not _confirm(paint, f"install {len(runnable)} package"
                               f"{'s' if len(runnable) != 1 else ''}?"):
            print(f"  {paint('aborted · nothing changed', 'dim')}")
            return 1
    if not snapshot.is_root:
        print()
        print(f"  {paint('sudo access is required for apt/snap operations.', 'muted')}")
    if not auth_sudo(snapshot, interactive=sys.stdin.isatty()):
        return _fail(paint, "sudo authentication failed or is unavailable")
    if args.update:
        print()
        print(f"  {paint('SYNC', 'cyan', bold=True)}  refreshing apt indexes")
        log_path, log = _open_log("update")
        try:
            update_ops = plan_update(snapshot)
            assert update_ops[0].command
            if log:
                log.write(f"\n$ {command_line(update_ops[0].command)}\n")
            print(f"    {paint(display_command(update_command(snapshot)), 'dim')}")
            prefix = "  " + glyphs.v + " "
            rc = stream_command(update_ops[0].command,
                                on_line=lambda line: print(paint(prefix, "dim") + line),
                                log_file=log)
        finally:
            if log:
                log.close()
        if rc != 0:
            return _fail(paint, f"apt index refresh failed (exit {rc})")
        snapshot.apt_lists_age_days = 0.0
    return _execute(ops, paint, glyphs, title="install complete")


def cmd_remove(args, catalog: Catalog, options: Options) -> int:
    paint = _paint(options)
    glyphs = _unicode_glyphs(options.ascii)
    snapshot = _state(catalog, check_apt=False)
    targets = _resolve_targets(catalog, args.terms)
    if any(pkg.source == "apt" for pkg in targets) and not snapshot.apt_version:
        return _fail(paint, "apt-get is not available on this system")
    if any(pkg.is_snap for pkg in targets) and not snapshot.snap_version:
        return _fail(paint, "snap is not installed on this system")
    ops = plan_remove(targets, snapshot)
    runnable = [op for op in ops if op.command]
    _banner(paint, "remove plan", glyphs)
    print()
    for op in ops:
        if op.skip:
            print(f"  {paint(glyphs.dot, 'dim', bold=True)} {paint(op.label, 'muted')}  "
                  f"{paint('— ' + op.skip, 'dim')}")
        else:
            print(f"  {paint(glyphs.fail, 'red', bold=True)} {paint(op.label, 'text', bold=True)}")
            if op.package:
                print(f"    {paint(display_remove(op.package, snapshot), 'red')}")
    if args.dry_run:
        print()
        print(f"  {paint('DRY RUN // nothing was removed.', 'amber', bold=True)}")
        return 0
    if not runnable:
        print(f"  {paint('nothing to remove · no selected package is installed.', 'dim')}")
        return 0
    if not args.yes:
        if not sys.stdin.isatty():
            return _fail(paint, "refusing to change the system without --yes "
                                "when stdin is not a terminal")
        if not _confirm(paint, f"remove {len(runnable)} package"
                               f"{'s' if len(runnable) != 1 else ''}?"):
            print(f"  {paint('aborted · nothing changed', 'dim')}")
            return 1
    if not auth_sudo(snapshot, interactive=sys.stdin.isatty()):
        return _fail(paint, "sudo authentication failed or is unavailable")
    return _execute(ops, paint, glyphs, title="remove complete")


def cmd_update(args, catalog: Catalog, options: Options) -> int:
    paint = _paint(options)
    snapshot = _state(catalog, check_apt=False)
    if not snapshot.apt_version:
        return _fail(paint, "apt is not available on this system")
    command = update_command(snapshot)
    display = display_command(command)
    if args.dry_run:
        _banner(paint, "index sync", _unicode_glyphs(options.ascii))
        print()
        print(f"  {paint(display, 'cyan')}")
        print(f"  {paint('DRY RUN // nothing was refreshed.', 'amber', bold=True)}")
        return 0
    if not auth_sudo(snapshot, interactive=sys.stdin.isatty()):
        return _fail(paint, "sudo authentication failed or is unavailable")
    log_path, log = _open_log("update")
    glyphs = _unicode_glyphs(options.ascii)
    _banner(paint, "index sync", glyphs)
    print()
    print(f"  {paint(display, 'dim')}")
    if log_path:
        print(f"  {paint('log', 'muted')}  {paint(str(log_path), 'dim')}")
    prefix = "  " + glyphs.v + " "
    try:
        rc = stream_command(command,
                            on_line=lambda line: print(paint(prefix, "dim") + line),
                            log_file=log)
    finally:
        if log:
            log.close()
    print()
    if rc == 0:
        print(f"  {paint('indexes refreshed', 'lime', bold=True)}")
    else:
        print(f"  {paint(f'apt-get update failed (exit {rc})', 'red', bold=True)}")
    return 0 if rc == 0 else 1


def cmd_doctor(args, catalog: Catalog, options: Options) -> int:
    paint = _paint(options)
    snapshot = _state(catalog, check_apt=True)
    checks: list[dict] = []

    def add(label: str, status: str, detail: str) -> None:
        checks.append({"check": label, "status": status, "detail": detail})

    add("distribution", "ok" if snapshot.supported_distro else "warn",
        f"{snapshot.os_name} ({snapshot.codename or 'unknown'})")
    add("kernel", "ok", snapshot.kernel)
    add("python", "ok" if sys.version_info >= (3, 10) else "fail",
        sys.version.split()[0])
    add("apt", "ok" if snapshot.apt_version else "fail",
        snapshot.apt_version or "apt-get not found")
    add("dpkg", "ok" if shutil.which("dpkg-query") else "fail",
        "dpkg-query found" if shutil.which("dpkg-query") else "missing")
    snap_detail = snapshot.snap_version or "snap not installed (optional)"
    add("snap", "ok" if snapshot.snap_version else "warn", snap_detail)
    if snapshot.is_root:
        sudo_detail = "running as root"
        sudo_status = "ok"
    elif not snapshot.sudo_available:
        sudo_detail = "sudo not installed"
        sudo_status = "fail"
    elif snapshot.sudo_cached:
        sudo_detail = "sudo ticket cached"
        sudo_status = "ok"
    else:
        sudo_detail = "sudo will prompt when needed"
        sudo_status = "ok"
    add("sudo", sudo_status, sudo_detail)
    age = age_days((snapshot.apt_lists_age_days or 0) * 86400)
    if snapshot.apt_lists_age_days is None:
        add("apt indexes", "warn", "not found; run sentinelcli update")
    elif snapshot.apt_lists_age_days > 14:
        add("apt indexes", "warn", f"{age}; consider sentinelcli update")
    else:
        add("apt indexes", "ok", age or "unknown")
    add("catalog", "ok", f"{len(catalog)} packages in {len(catalog.categories)} categories")
    available = len([p for p in catalog.packages
                     if p.source == "apt" and snapshot.is_available(p)])
    apt_total = len([p for p in catalog.packages if p.source == "apt"])
    if snapshot.apt_checked:
        add("catalog apt availability", "ok" if available == apt_total else "warn",
            f"{available}/{apt_total} apt packages resolvable")
    else:
        add("catalog apt availability", "warn", "could not query apt-cache")
    state = state_dir()
    try:
        writable = os.access(state, os.W_OK)
    except OSError:
        writable = False
    add("state directory", "ok" if writable else "warn",
        f"{state} ({'writable' if writable else 'read-only'})")
    add("terminal", "ok" if sys.stdout.isatty() else "warn",
        "interactive" if sys.stdout.isatty() else "not a TTY (CLI mode)")
    if paint.palette.mono:
        colour_mode = "monochrome"
    else:
        colour_mode = "truecolour" if paint.palette.truecolor else "256-colour"
    add("colour", "ok", colour_mode)

    failures = sum(1 for c in checks if c["status"] == "fail")

    if args.json:
        print(json.dumps({
            "ok": failures == 0,
            "checks": checks,
            "snapshot": {
                "os": snapshot.os_name,
                "version": snapshot.os_version,
                "codename": snapshot.codename,
                "kernel": snapshot.kernel,
                "apt": snapshot.apt_version,
                "snap": snapshot.snap_version,
                "root": snapshot.is_root,
                "sudo_cached": snapshot.sudo_cached,
                "installed_apt": len(snapshot.installed_apt),
                "installed_snap": len(snapshot.installed_snap),
                "catalog": len(catalog),
                "apt_unavailable": sorted(snapshot.apt_unavailable),
                "apt_lists_age_days": snapshot.apt_lists_age_days,
            },
        }, indent=2))
        return 0 if failures == 0 else 1

    glyphs = _unicode_glyphs(options.ascii)
    _banner(paint, "diagnostics", glyphs)
    print()
    glyph_map = {"ok": (paint(glyphs.ok, "lime", bold=True), "lime"),
                 "warn": (paint("!", "amber", bold=True), "amber"),
                 "fail": (paint(glyphs.fail, "red", bold=True), "red")}
    for check in checks:
        icon, role = glyph_map[check["status"]]
        print(f"  {icon} {paint(check['check'].ljust(24), 'text', bold=check['status'] != 'ok')} "
              f"{paint(check['detail'], role if check['status'] != 'ok' else 'muted')}")
    print()
    if failures:
        print(f"  {paint(f'{failures} critical issue(s) found.', 'red', bold=True)}")
    else:
        print(f"  {paint('all critical checks passed.', 'lime', bold=True)}")
    apt_label = snapshot.apt_version or "n/a"
    summary = f"{len(catalog)} packages · apt {apt_label} · {snapshot.os_name}"
    print(f"  {paint(summary, 'dim')}")
    print()
    return 0 if failures == 0 else 1


def cmd_preview(args, catalog: Catalog, options: Options) -> int:
    try:
        catalog.category(args.category)
    except CatalogError:
        return _fail(_paint(options), f"unknown category: {args.category}")
    snapshot = _state(catalog, check_apt=False)
    frame = render_preview(
        catalog, snapshot, width=args.width, height=args.height,
        category=args.category, theme=options.theme,
        ascii=options.ascii, query=args.query, demo=args.demo,
    )
    if args.plain:
        frame = ANSI_RE.sub("", frame)
    print(frame, end="")
    return 0


def _run_tui(args, catalog: Catalog, options: Options) -> int:
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        return _fail(_paint(options), "sentinelcli needs an interactive terminal; "
                                      "try 'sentinelcli list' or 'sentinelcli install <pkg>'")
    try:
        catalog.category(args.category)
    except CatalogError:
        return _fail(_paint(options), f"unknown category: {args.category}")
    snapshot = _state(catalog, check_apt=True)
    from .tui import App

    app = App(catalog, snapshot, palette=get_palette(options.theme),
              glyphs=_unicode_glyphs(options.ascii), category=args.category)
    if not snapshot.apt_version:
        app.toast("apt-get was not found · browsing only", "error")
    elif not snapshot.supported_distro:
        app.toast(f"untested distribution: {snapshot.os_name}", "warn")
    try:
        app.run()
    except RuntimeError as exc:
        return _fail(_paint(options), str(exc))
    return 0


# ---------------------------------------------------------------------------
# parser


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sentinelcli",
        description="SentinelCLI · a terminal UI for Ubuntu apt and snap packages.",
        epilog=EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version",
                        version=f"sentinelcli {__version__}")
    parser.add_argument("--no-color", action="store_true",
                        help="disable ANSI colour")
    parser.add_argument("--theme", choices=("sentinel", "mono"), default="sentinel",
                        help="colour theme (default: sentinel)")
    parser.add_argument("--ascii", action="store_true",
                        help="force ASCII glyphs")
    sub = parser.add_subparsers(dest="command", metavar="command")

    tui = sub.add_parser("tui", help="open the interactive UI")
    tui.add_argument("-c", "--category", default="cyber",
                     help="category to open (default: cyber)")
    tui.set_defaults(func=_run_tui)

    listing = sub.add_parser("list", aliases=["ls"],
                             help="list catalog packages")
    listing.add_argument("-c", "--category")
    listing.add_argument("--installed", action="store_true",
                         help="only show installed packages")
    listing.add_argument("--available", action="store_true",
                         help="only show packages available from apt")
    listing.add_argument("--json", action="store_true")
    listing.set_defaults(func=cmd_list)

    search = sub.add_parser("search", aliases=["find"],
                            help="search the curated catalog")
    search.add_argument("query", nargs="+")
    search.add_argument("--apt", action="store_true",
                        help="also search the apt index")
    search.add_argument("--limit", type=int, default=30)
    search.add_argument("--json", action="store_true")
    search.set_defaults(func=cmd_search)

    info = sub.add_parser("info", help="show details for a package")
    info.add_argument("terms", nargs="+")
    info.add_argument("--json", action="store_true")
    info.set_defaults(func=cmd_info)

    install = sub.add_parser("install", aliases=["add", "i"],
                             help="install one or more packages")
    install.add_argument("terms", nargs="+")
    install.add_argument("-y", "--yes", action="store_true",
                         help="do not ask for confirmation")
    install.add_argument("-n", "--dry-run", action="store_true",
                         help="show commands without executing them")
    install.add_argument("--update", action="store_true",
                         help="refresh apt indexes before installing")
    install.set_defaults(func=cmd_install)

    remove = sub.add_parser("remove", aliases=["rm"],
                            help="remove one or more installed packages")
    remove.add_argument("terms", nargs="+")
    remove.add_argument("-y", "--yes", action="store_true")
    remove.add_argument("-n", "--dry-run", action="store_true")
    remove.set_defaults(func=cmd_remove)

    update = sub.add_parser("update", help="refresh apt package indexes")
    update.add_argument("-n", "--dry-run", action="store_true")
    update.set_defaults(func=cmd_update)

    doctor = sub.add_parser("doctor", help="diagnose this machine")
    doctor.add_argument("--json", action="store_true")
    doctor.set_defaults(func=cmd_doctor)

    preview = sub.add_parser("preview", help="render the TUI without a TTY")
    preview.add_argument("--width", type=int, default=100)
    preview.add_argument("--height", type=int, default=30)
    preview.add_argument("-c", "--category", default="cyber")
    preview.add_argument("--query", default="")
    preview.add_argument("--demo", action="store_true",
                         help="mark a few packages for the screenshot")
    preview.add_argument("--plain", action="store_true",
                         help="strip ANSI colour")
    preview.set_defaults(func=cmd_preview)

    return parser


def display_command(argv: list[str]) -> str:
    """A user-facing, simplified version of an internal argv command."""
    parts = list(argv)
    cleaned: list[str] = []
    skip_env = False
    for part in parts:
        if part == "env":
            skip_env = True
            continue
        if skip_env and ("=" in part and not part.startswith("=")):
            continue
        skip_env = False
        if part in ("-n", "-y", "-o", "Dpkg::Options::=--force-confdef",
                    "Dpkg::Options::=--force-confold"):
            continue
        if part.startswith("Dpkg::Options::="):
            continue
        cleaned.append(part)
    if cleaned and cleaned[0] == "sudo":
        cleaned = ["sudo"] + cleaned[1:]
    return " ".join(cleaned)


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    try:
        cleaned, options = _extract_globals(raw)
    except CliError as exc:
        print(f"sentinelcli: error: {exc}", file=sys.stderr)
        return exc.code
    parser = build_parser()
    args = parser.parse_args(cleaned)
    if getattr(args, "command", None) is None:
        args.command = "tui"
        args.func = _run_tui
        args.category = "cyber"
    try:
        catalog = _load_catalog()
        return int(args.func(args, catalog, options) or 0)
    except CatalogError as exc:
        print(f"sentinelcli: catalog error: {exc}", file=sys.stderr)
        return 2
    except CliError as exc:
        print(f"sentinelcli: error: {exc}", file=sys.stderr)
        return exc.code
    except BrokenPipeError:
        return 0
    except KeyboardInterrupt:
        print(file=sys.stderr)
        return 130
