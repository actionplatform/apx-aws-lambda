"""Node dependencies with native code, which aws/lambda refuses: built on the platform's Debian worker, they need a newer glibc than Lambda's Amazon Linux 2023. Read from the lockfile before a build, and from the built artifact's `*.node` files after it."""

from __future__ import annotations

import json
import re
from pathlib import Path

from apx_aws_lambda.spec import Files

FIX = "deploy this app with docker"
BUILD = Path(".aws-sam") / "build"
MODULES = "node_modules/"
PNPM_ENTRY = re.compile(r"^  (\S.*):\s*$")
PNPM_FIELD = re.compile(r"^    (\w+):\s*(.*?)\s*$")


def reason(packages: list[str]) -> str:
    return (
        f"aws/lambda does not run Node apps with native addons ({', '.join(packages)}): "
        "native code built on the platform's Debian worker needs a newer glibc "
        "than Lambda's Amazon Linux 2023 provides"
    )


def package_of(path: str) -> str:
    """The package a `node_modules/...` path belongs to, scoped or not."""
    tail = path.rsplit(MODULES, 1)[-1].split("/")

    return "/".join(tail[:2]) if tail[0].startswith("@") else tail[0]


def from_package_lock(text: str) -> list[str]:
    """Production packages npm marks `hasInstallScript`: an install script, or a `binding.gyp` npm builds with node-gyp."""
    try:
        packages = json.loads(text).get("packages") or {}
    except (ValueError, AttributeError):
        return []

    return sorted(
        {
            package_of(key)
            for key, row in packages.items()
            if MODULES in key
            and isinstance(row, dict)
            and row.get("hasInstallScript")
            and not row.get("dev")
        }
    )


def from_pnpm_lock(text: str) -> list[str]:
    """Production packages pnpm marks `requiresBuild: true` (lockfile v6 to v8)."""
    found: set[str] = set()
    inside = False
    name = ""
    fields: dict[str, str] = {}

    def keep() -> None:
        if (
            name
            and fields.get("requiresBuild") == "true"
            and fields.get("dev") != "true"
        ):
            found.add(name)

    for line in text.splitlines():
        if line and not line.startswith(" "):
            keep()
            inside = line.rstrip() == "packages:"
            name, fields = "", {}
            continue

        if not inside:
            continue

        entry = PNPM_ENTRY.match(line)

        if entry:
            keep()
            name, fields = pnpm_name(entry.group(1)), {}
            continue

        field = PNPM_FIELD.match(line)

        if field:
            fields[field.group(1)] = field.group(2)

    keep()

    return sorted(found)


def pnpm_name(key: str) -> str:
    key = key.strip("'\"").lstrip("/").split("(", 1)[0]
    at = key.rfind("@")

    return key[:at] if at > 0 else key


def in_lockfile(files: Files) -> list[str]:
    """The packages the app's lockfile says build native code; yarn.lock says nothing about it."""
    lock = files.read_text("package-lock.json")

    if lock is not None:
        return from_package_lock(lock)

    pnpm = files.read_text("pnpm-lock.yaml")

    return from_pnpm_lock(pnpm) if pnpm is not None else []


def in_build(root: Path) -> list[str]:
    """The packages whose `*.node` files the built artifact holds."""
    build = root / BUILD

    if not build.is_dir():
        return []

    return sorted(
        {
            package_of(path.relative_to(build).as_posix())
            if MODULES in path.as_posix()
            else path.relative_to(build).as_posix()
            for path in build.rglob("*.node")
            if path.is_file()
        }
    )
