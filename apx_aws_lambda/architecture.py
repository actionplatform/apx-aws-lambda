"""The function's instruction set. Ruby gems and Node addons with native code compile for the machine that installs them, so those apps run on the build host's arch; every other language cross-builds for arm64."""

from __future__ import annotations

import platform
import re

NATIVE = {"ruby": "Ruby's native gems", "node": "Node's native addons"}
DEFAULT = "x86_64"
PARAMETER = re.compile(r"^\s+Architecture:\s*$", re.MULTILINE)
FIXED = re.compile(
    r"^\s*Architectures:\s*\[\s*['\"]?(arm64|x86_64)['\"]?\s*\]", re.MULTILINE
)


def host() -> str:
    return {"aarch64": "arm64", "arm64": "arm64"}.get(platform.machine(), "x86_64")


def native(language: str) -> bool:
    return language in NATIVE


def declared(template: str) -> bool:
    """Whether template.yaml takes the `Architecture` parameter."""
    return bool(PARAMETER.search(template))


def fixed(template: str) -> str:
    """The arch template.yaml fixes in `Architectures`, Lambda's x86_64 when it names none."""
    found = FIXED.search(template)

    return found.group(1) if found else DEFAULT
