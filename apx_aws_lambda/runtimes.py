"""The Lambda runtimes aws/lambda runs, with the day AWS deprecates each, and the rewrite of template.yaml's `Runtime:` when `[project] runtime` changes."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

from action_platform.core.language_runtime import RuntimeVersion

from apx_aws_lambda.spec import TEMPLATE


def _rows(language: str, *rows: tuple[str, str, date]) -> list[RuntimeVersion]:
    return [RuntimeVersion(id, language, label, day) for id, label, day in rows]


PROVIDED = ("provided.al2023", "OS-only (Amazon Linux 2023)", date(2029, 6, 30))
JAVA = _rows(
    "java",
    ("java8.al2023", "Java 8 (Amazon Linux 2023)", date(2029, 6, 30)),
    ("java11.al2023", "Java 11 (Amazon Linux 2023)", date(2029, 6, 30)),
    ("java17.al2023", "Java 17 (Amazon Linux 2023)", date(2029, 6, 30)),
    ("java21", "Java 21", date(2029, 6, 30)),
    ("java25", "Java 25", date(2029, 6, 30)),
)
LAMBDA_RUNTIMES: dict[str, list[RuntimeVersion]] = {
    "python": _rows(
        "python",
        ("python3.11", "Python 3.11", date(2027, 6, 30)),
        ("python3.12", "Python 3.12", date(2028, 10, 31)),
        ("python3.13", "Python 3.13", date(2029, 6, 30)),
        ("python3.14", "Python 3.14", date(2029, 6, 30)),
        ("python3.15", "Python 3.15", date(2029, 6, 30)),
    ),
    "node": _rows(
        "node",
        ("nodejs22.x", "Node.js 22", date(2027, 5, 30)),
        ("nodejs24.x", "Node.js 24", date(2028, 4, 30)),
        ("nodejs26.x", "Node.js 26", date(2029, 4, 30)),
    ),
    "java": JAVA,
    "kotlin": JAVA,
    "ruby": _rows(
        "ruby",
        ("ruby3.3", "Ruby 3.3", date(2027, 3, 31)),
        ("ruby3.4", "Ruby 3.4", date(2028, 3, 31)),
        ("ruby4.0", "Ruby 4.0", date(2029, 3, 31)),
    ),
    **{
        language: _rows(language, PROVIDED)
        for language in ("go", "php", "rust", "csharp")
    },
}
RUNTIME_LINE = re.compile(r"^(\s*Runtime:\s*)(\S+)(\s*)$", re.MULTILINE)


def runtimes_of(language: str) -> list[RuntimeVersion]:
    """The runtimes an app in `language` runs on; empty for a language the overlay does not deploy."""
    return list(LAMBDA_RUNTIMES.get(language, []))


def pin(root: Path, runtime: str) -> list[str]:
    """template.yaml's `Runtime:` set to `runtime`; the paths changed, none when it already runs it or there is no template."""
    template = root / TEMPLATE

    if not template.is_file():
        return []

    text = template.read_text(encoding="utf-8")
    changed = RUNTIME_LINE.sub(rf"\g<1>{runtime}\g<3>", text, count=1)

    if changed == text:
        return []

    template.write_text(changed, encoding="utf-8")

    return [TEMPLATE]
