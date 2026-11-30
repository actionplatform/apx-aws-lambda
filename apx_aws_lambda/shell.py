"""Running `aws` and `sam` — the two CLIs the targets drive — and reading their JSON."""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from action_platform.core.exception import DeployError
from action_platform.core.process import stream
from action_platform.plugins import base_env, machine_env
from action_platform.runtime.logging import emit

MODULES = {"aws": "awscli", "sam": "samcli"}
STREAMED = ("sam", "ap-build")


def require(tool: str, hint: str) -> list[str]:
    """How to run `tool`: the binary on PATH, else the Python module the plugin depends on (`python -m awscli` / `python -m samcli`) — what makes the hosted platform work without the CLIs in its image."""
    path = shutil.which(tool)

    if path:
        return [path]

    module = MODULES.get(tool)

    if module and importlib.util.find_spec(module) is not None:
        return [sys.executable, "-m", module]

    raise DeployError(f"{tool} is not installed: {hint}")


def tool_env(granted: dict[str, str] | None = None) -> dict[str, str]:
    """The environment `aws` and `sam` run with, `granted` on top: the user's own on a machine, only the base one on the hosted platform, never the worker's secrets."""
    return {**base_env(), **machine_env(), **(granted or {})}


def module_env(env: dict[str, str] | None) -> dict[str, str]:
    """The child's environment: the caller's, or `tool_env()`, with SAM's telemetry off."""
    if env is None:
        return {**tool_env(), "SAM_CLI_TELEMETRY": "0"}

    return {"SAM_CLI_TELEMETRY": "0", **env}


def run(
    args: list[str], cwd: Path | None = None, env: dict[str, str] | None = None
) -> str:
    """`sam` and `ap-build` stream: every line goes to whoever follows the job as it appears. `aws` answers JSON and is read whole."""
    if Path(args[0]).stem in STREAMED or (len(args) > 2 and args[2] == "samcli"):
        result = stream(args, cwd=cwd, env=module_env(env))

        if not result.ok:
            raise DeployError(
                f"{' '.join(args[:2])} failed: {result.output.strip()[-2000:]}"
            )

        return result.output

    result = subprocess.run(
        args,
        cwd=cwd,
        env=module_env(env),
        capture_output=True,
        text=True,
        check=False,
    )

    if result.returncode != 0:
        raise DeployError(
            f"{' '.join(args[:2])} failed: {(result.stderr or result.stdout).strip()[-2000:]}"
        )

    return result.stdout


SECRET_FLAGS = ("token", "secret", "password")


def shown(args: tuple[str, ...]) -> list[str]:
    """`args` as the job log may show them: the value after a token, secret or password flag masked."""
    out: list[str] = []

    for i, arg in enumerate(args):
        previous = args[i - 1] if i else ""
        hidden = previous.startswith("--") and any(
            word in previous for word in SECRET_FLAGS
        )
        out.append("***" if hidden else arg)

    return out


def aws(
    *args: str,
    region: str | None = None,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> Any:
    command = [
        *require("aws", "https://aws.amazon.com/cli/"),
        *args,
        "--output",
        "json",
    ]

    if region:
        command += ["--region", region]

    emit("$ aws " + " ".join(shown(args)))
    out = run(command, cwd=cwd, env=env)

    return json.loads(out) if out.strip() else {}
