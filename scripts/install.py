#!/usr/bin/env python3
"""Install, verify and remove the architecture-audit skill.

An installed copy carries `.architecture-audit-manifest.json` at its root:
`{"version": 1, "files": {"<relative path>": "<sha256 hex>"}}`. The installer
replaces or removes only a copy whose files match that manifest exactly, so a
skill directory it did not write, or one edited by hand, is never overwritten.

The provider sets the format. For Claude, each subagent's portable
`model: cheap|mid|frontier` line becomes haiku, sonnet or opus, as the upstream
Somnio CLI does; for Codex the tiers stay as written.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path, PurePosixPath, PureWindowsPath

try:
    import fcntl
except ImportError:  # Windows has no fcntl; the README asks for one install at a time there
    fcntl = None  # type: ignore[assignment]  # optional module, checked before use

SKILL = "architecture-audit"
MANIFEST_NAME = f".{SKILL}-manifest.json"
MANIFEST_VERSION = 1
# Written first into a staging copy and removed before it goes live: it names the
# destination, so only this installer's own leftovers for it are ever deleted.
STAGING_MARKER = f".{SKILL}-staging"
SOURCE = Path(__file__).resolve().parent.parent / "skills" / SKILL
# Kept in this repository and in upstream, but never installed: the skill's
# own test suite and the IDE workflow file other installers handle.
EXCLUDED_TOP_LEVEL = frozenset({"tests", ".agent"})
EXCLUDED_NAMES = frozenset({"__pycache__", ".DS_Store"})
DIGEST = re.compile(r"[0-9a-f]{64}")
MODEL_LINE = re.compile(rb"^([ \t]*model:[ \t]*)(cheap|mid|frontier)([ \t\r]*)$", re.MULTILINE)
MODEL_TIERS: dict[str, dict[bytes, bytes] | None] = {
    "claude": {b"cheap": b"haiku", b"mid": b"sonnet", b"frontier": b"opus"},
    "codex": None,
}
PROVIDER_HOME = {"claude": ".claude", "codex": ".agents"}

EXIT_OUTDATED = 1
EXIT_CONFLICT = 3
EXIT_ERROR = 4

Manifest = dict[str, str]


class ConflictError(Exception):
    """The destination is not an intact copy this installer owns."""


def canonical_files(provider: str, source: Path = SOURCE) -> dict[str, bytes]:
    """The skill files to install for a provider, keyed by POSIX path relative to the skill root."""
    tiers = MODEL_TIERS[provider]
    files: dict[str, bytes] = {}
    for path in sorted(source.rglob("*")):
        relative = path.relative_to(source)
        if relative.parts[0] in EXCLUDED_TOP_LEVEL or EXCLUDED_NAMES & set(relative.parts):
            continue
        if path.suffix == ".pyc":
            continue
        if path.is_symlink():
            raise ConflictError(f"source holds a symlink: {relative.as_posix()}")
        if path.is_file():
            payload = path.read_bytes()
            if tiers is not None and relative.parts[0] == "agents" and path.suffix == ".md":
                payload = MODEL_LINE.sub(lambda m: m[1] + tiers[m[2]] + m[3], payload)
            files[relative.as_posix()] = payload
    if "SKILL.md" not in files:
        raise ConflictError(f"no SKILL.md under {source}")
    return files


def build_manifest(files: dict[str, bytes]) -> Manifest:
    return {path: hashlib.sha256(payload).hexdigest() for path, payload in files.items()}


def manifest_bytes(files: Manifest) -> bytes:
    document = {"version": MANIFEST_VERSION, "files": dict(sorted(files.items()))}
    return (json.dumps(document, indent=2) + "\n").encode()


def validate_path(path: str) -> None:
    pure = PurePosixPath(path)
    if (
        not path
        or pure.is_absolute()
        or str(pure) != path
        or ".." in pure.parts
        or "\\" in path
        or ":" in path
        or PureWindowsPath(path).anchor
        or path == MANIFEST_NAME
    ):
        raise ConflictError(f"manifest lists an invalid path: {path!r}")


def read_manifest(destination: Path) -> Manifest:
    path = destination / MANIFEST_NAME
    if path.is_symlink() or not path.is_file():
        raise ConflictError(f"{destination} has no {MANIFEST_NAME}: not installed by this tool")
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ConflictError(f"{path} is unreadable: {error}") from error
    version = document.get("version") if isinstance(document, dict) else None
    if type(version) is not int or version != MANIFEST_VERSION:
        raise ConflictError(f"{path} has an unsupported version")
    files = document.get("files")
    if not isinstance(files, dict) or not files:
        raise ConflictError(f"{path} lists no files")
    result: Manifest = {}
    for name, digest in files.items():
        if not isinstance(name, str) or not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            raise ConflictError(f"{path} has an invalid entry: {name!r}")
        validate_path(name)
        result[name] = digest
    return result


def raise_error(error: OSError) -> None:
    raise error


def verify_owned(destination: Path) -> Manifest:
    """The manifest of an intact owned copy; ConflictError for anything else."""
    if destination.is_symlink() or not destination.is_dir():
        raise ConflictError(f"{destination} is not a directory")
    manifest = read_manifest(destination)
    allowed_dirs = {PurePosixPath(name).parent for name in manifest}
    allowed_dirs |= {parent for name in allowed_dirs for parent in name.parents}
    try:
        for root, dirs, names in os.walk(destination, onerror=raise_error):
            base = Path(root)
            for name in dirs:
                entry = base / name
                relative = PurePosixPath(entry.relative_to(destination).as_posix())
                if entry.is_symlink() or relative not in allowed_dirs:
                    raise ConflictError(f"{destination} holds an unlisted directory or a link: {relative}")
            for name in names:
                relative_name = (base / name).relative_to(destination).as_posix()
                if relative_name != MANIFEST_NAME and relative_name not in manifest:
                    raise ConflictError(f"{destination} holds an unlisted file: {relative_name}")
        for name, digest in manifest.items():
            entry = destination / name
            if not entry.exists() and not entry.is_symlink():
                raise ConflictError(f"{destination} is missing a file: {name}")
            if entry.is_symlink() or not entry.is_file():
                raise ConflictError(f"{destination} holds a non-regular file: {name}")
            if hashlib.sha256(entry.read_bytes()).hexdigest() != digest:
                raise ConflictError(f"{destination} has a modified file: {name}")
    except OSError as error:
        raise ConflictError(f"{destination} cannot be fully read: {error}") from error
    return manifest


def write_tree(target: Path, files: dict[str, bytes], manifest: Manifest) -> None:
    for name, payload in files.items():
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
    (target / MANIFEST_NAME).write_bytes(manifest_bytes(manifest))


@contextlib.contextmanager
def exclusive_lock(destination: Path) -> Iterator[None]:
    """Hold the per-destination lock, or fail at once if another install holds it."""
    with open(destination.with_name(f".{destination.name}.lock"), "a") as handle:
        if fcntl is not None:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ConflictError(f"another install or uninstall of {destination} is running") from error
        yield


def clear_staging_leftovers(destination: Path) -> None:
    """Remove staging copies a killed install of this destination left; they hold a SKILL.md an agent may load."""
    for leftover in destination.parent.glob(f".{destination.name}.staging-*"):
        marker = leftover / STAGING_MARKER
        if leftover.is_symlink() or not leftover.is_dir() or marker.is_symlink() or not marker.is_file():
            continue
        if marker.read_text(encoding="utf-8") == str(destination):
            shutil.rmtree(leftover)


def install(destination: Path, provider: str, dry_run: bool = False) -> str:
    files = canonical_files(provider)
    desired = build_manifest(files)
    if dry_run:
        return plan_install(destination, desired, len(files)) or f"up to date: {destination}"
    destination.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_lock(destination):
        plan = plan_install(destination, desired, len(files))
        if plan is None:
            return f"up to date: {destination}"
        exists = plan.startswith("would update")
        clear_staging_leftovers(destination)
        staging = Path(tempfile.mkdtemp(prefix=f".{destination.name}.staging-", dir=destination.parent))
        try:
            umask = os.umask(0)
            os.umask(umask)
            os.chmod(staging, 0o777 & ~umask)
            (staging / STAGING_MARKER).write_text(str(destination), encoding="utf-8")
            write_tree(staging, files, desired)
            (staging / STAGING_MARKER).unlink()
            if exists:
                verify_owned(destination)
                destination.rename(backup_of(destination))
                try:
                    staging.rename(destination)
                except OSError:
                    backup_of(destination).rename(destination)
                    raise
                shutil.rmtree(backup_of(destination))
            else:
                staging.rename(destination)
        finally:
            if staging.exists():
                shutil.rmtree(staging)
    return f"{'updated' if exists else 'installed'}: {destination} ({len(files)} files)"


def backup_of(destination: Path) -> Path:
    return destination.with_name(destination.name + ".previous")


def plan_install(destination: Path, desired: Manifest, count: int) -> str | None:
    """What an install would do, or None when the destination is already current."""
    backup = backup_of(destination)
    if backup.exists() or backup.is_symlink():
        raise ConflictError(f"{backup} is left from an interrupted install; inspect and remove it")
    exists = destination.exists() or destination.is_symlink()
    if exists and verify_owned(destination) == desired:
        return None
    return f"would {'update' if exists else 'install'}: {destination} ({count} files)"


def verify(destination: Path, provider: str) -> tuple[int, str]:
    if verify_owned(destination) != build_manifest(canonical_files(provider)):
        return EXIT_OUTDATED, f"intact but differs from this checkout: {destination}"
    return 0, f"intact and current: {destination}"


def uninstall(destination: Path, dry_run: bool = False) -> str:
    if dry_run:
        if not (destination.exists() or destination.is_symlink()):
            return f"not installed: {destination}"
        verify_owned(destination)
        return f"would remove: {destination}"
    if not destination.parent.is_dir():
        return f"not installed: {destination}"
    with exclusive_lock(destination):
        if not (destination.exists() or destination.is_symlink()):
            return f"not installed: {destination}"
        verify_owned(destination)
        shutil.rmtree(destination)
    return f"removed: {destination}"


def resolve_destination(args: argparse.Namespace) -> Path:
    if args.dest is not None:
        return Path(args.dest).expanduser().absolute()
    base = Path(args.project_dir).absolute() if args.project_dir else Path.home()
    return base / PROVIDER_HOME[args.provider] / "skills" / SKILL


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = root.add_subparsers(dest="command", required=True)
    for name, text in (
        ("install", "install or update an owned copy"),
        ("verify", "check an installed copy against its manifest and this checkout"),
        ("uninstall", "remove an intact owned copy"),
    ):
        command = commands.add_parser(name, help=text)
        command.add_argument(
            "--provider", required=True, choices=sorted(MODEL_TIERS), help="format, and ~/.claude or ~/.agents"
        )
        target = command.add_mutually_exclusive_group()
        target.add_argument("--dest", help="explicit skill directory instead of the provider's")
        target.add_argument("--project-dir", help="install into this project instead of the home directory")
        if name != "verify":
            command.add_argument("--dry-run", action="store_true", help="report the change without making it")
    manifest = commands.add_parser("manifest", help="print the manifest this checkout installs")
    manifest.add_argument("--provider", required=True, choices=sorted(MODEL_TIERS))
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "manifest":
            sys.stdout.buffer.write(manifest_bytes(build_manifest(canonical_files(args.provider))))
            return 0
        destination = resolve_destination(args)
        if args.command == "install":
            print(install(destination, args.provider, args.dry_run))
            return 0
        if args.command == "uninstall":
            print(uninstall(destination, args.dry_run))
            return 0
        code, message = verify(destination, args.provider)
        print(message)
        return code
    except ConflictError as error:
        print(f"conflict: {error}", file=sys.stderr)
        return EXIT_CONFLICT
    except OSError as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
