"""The SAM CLI on the repository: build, deploy with the scope's stack, overrides and tags, delete, validate. Its output streams to the job log (`shell.run`). Without `make` (Windows), `ap-build sam-build` stands in for `sam build`: the same `ap-build package` the Makefile runs."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from pathlib import Path

from action_platform.core.language_runtime import configured, parsed

from apx_aws_lambda import shell
from apx_aws_lambda.abc import Access, Sam
from apx_aws_lambda.checks import managed
from apx_aws_lambda.spec import TEMPLATE, Spec

HINT = "pip install aws-sam-cli"
PYTHON = re.compile(r"python\d+\.\d+")
PYTHON_RUNTIME = managed(PYTHON.pattern)


def python_runtime(spec: Spec) -> str | None:
    """The Python runtime the build targets: `[project] runtime` in platform.toml, else template.yaml's."""
    wanted = configured(parsed(spec.files, "platform.toml"))

    if wanted and PYTHON.fullmatch(wanted):
        return wanted

    return PYTHON_RUNTIME(spec)


class SamCli(Sam):
    def __init__(self, spec: Spec, access: Access) -> None:
        self.spec = spec
        self.env = access.env

    def _sam(self) -> list[str]:
        return shell.require("sam", HINT)

    def build(self) -> None:
        builder = shutil.which("ap-build")

        env = self._build_env()

        if (
            builder
            and not shutil.which("make")
            and (self.spec.root / "Makefile").is_file()
        ):
            shell.run([builder, "sam-build"], cwd=self.spec.root, env=env)
            return

        shell.run([*self._sam(), "build"], cwd=self.spec.root, env=env)

    def _build_env(self) -> dict[str, str] | None:
        runtime = python_runtime(self.spec)

        if runtime is None:
            return self.env

        return {**(self.env or os.environ), "AP_PYTHON": runtime.removeprefix("python")}

    def deploy(self) -> None:
        args = [
            *self._sam(),
            "deploy",
            "--no-confirm-changeset",
            "--no-fail-on-empty-changeset",
            "--stack-name",
            self.spec.stack,
        ]

        if self.spec.config_env != "default":
            args += ["--config-env", self.spec.config_env]

        args += self.spec.overrides
        args += self.spec.tags
        shell.run(args, cwd=self.spec.root, env=self.env)

    def delete(self) -> None:
        args = [*self._sam(), "delete", "--no-prompts", "--stack-name", self.spec.stack]

        if self.spec.region:
            args += ["--region", self.spec.region]

        shell.run(args, cwd=self.spec.root, env=self.env)

    def validate(self) -> None:
        """`sam validate --lint` where the repository is when it is on disk, else on template.yaml alone, so a readiness check never downloads the release."""
        args = [*shell.require("sam", ""), "validate", "--lint"]

        if self.spec.local is not None:
            shell.run(args, cwd=self.spec.local, env=self.env)
            return

        with tempfile.TemporaryDirectory(prefix="apx-sam-") as folder:
            (Path(folder) / TEMPLATE).write_text(
                self.spec.template_text, encoding="utf-8"
            )
            shell.run(args, cwd=Path(folder), env=self.env)
