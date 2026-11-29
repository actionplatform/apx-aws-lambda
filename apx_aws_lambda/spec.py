"""What one call is about, resolved once from the target's options, the context and `samconfig.toml`: the scope, the stack, the region, and — for a connected account — the app's prefix, deploy role and boundary. Nothing here talks to AWS.

The repository is read through `ctx.files` when the context has it: on the platform that reads the release through the code host, and only a build puts the files on disk."""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from action_platform.core.context import Context
from action_platform.core.exception import DeployError
from action_platform.core.naming import aws_prefix, fit

BOUNDARY = "policy/action-platform/ActionPlatformAppBoundary"
TEMPLATE = "template.yaml"
ALIAS_LINE = re.compile(r"^\s*AutoPublishAlias:\s*['\"]?live['\"]?\s*$", re.M)
PREFIX_TAG = "action-platform:prefix"
FUNCTION_MAX = 64
FUNCTION_SUFFIX = "-api"
STACK_MAX = FUNCTION_MAX - len(FUNCTION_SUFFIX)


@dataclass(frozen=True)
class Options:
    """What `[deploy]` in platform.toml passes to the target."""

    region: str | None = None
    config: str = "samconfig.toml"
    role_arn: str | None = None
    session_name: str = "action-platform"
    app: str | None = None
    health: str = "/health"
    retain_versions: int | None = None
    max_errors: int = 0
    max_throttles: int = 0
    health_window: int = 300


@dataclass(frozen=True)
class Connected:
    """The organization's connected account: the deploy role its connect stack made, and the app's prefix every resource is scoped by."""

    role: str
    prefix: str

    @property
    def account(self) -> str:
        return self.role.split(":")[4] if self.role.count(":") >= 5 else ""

    @property
    def boundary(self) -> str:
        return f"arn:aws:iam::{self.account}:{BOUNDARY}"

    @property
    def role_path(self) -> str:
        return role_path(self.prefix)


class Files(Protocol):
    def exists(self, path: str) -> bool: ...

    def read_text(self, path: str) -> str | None: ...


class Disk:
    """The files under a directory, for a context from before `ctx.files`."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def exists(self, path: str) -> bool:
        return (self.root / path).exists()

    def read_text(self, path: str) -> str | None:
        file = self.root / path

        return (
            file.read_text(encoding="utf-8", errors="replace")
            if file.is_file()
            else None
        )


@dataclass(frozen=True)
class Spec:
    context: Context
    files: Files
    scope: str
    version: str
    options: Options
    connected: Connected | None
    samconfig: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def of(cls, ctx: Context, options: Options) -> Spec:
        files = getattr(ctx, "files", None) or Disk(ctx.repo_root)
        text = files.read_text(options.config)

        return cls(
            context=ctx,
            files=files,
            scope=ctx.stage or "",
            version=ctx.next_version,
            options=options,
            connected=_connected(ctx, options),
            samconfig=tomllib.loads(text) if text is not None else {},
        )

    @property
    def root(self) -> Path:
        """The repository on disk: on the platform, touching it is what downloads the release."""
        return self.context.repo_root

    @property
    def local(self) -> Path | None:
        """The repository's directory when its files already are on disk, without fetching anything."""
        if isinstance(self.files, Disk):
            return self.files.root

        found = getattr(self.files, "root", None)

        return found if isinstance(found, Path) else None

    @property
    def config_env(self) -> str:
        return "prod" if self.scope == "prod" else "default"

    @property
    def params(self) -> dict[str, Any]:
        if not self.files.exists(self.options.config):
            raise DeployError(
                f"{self.options.config} not found: apply the aws/lambda overlay first"
            )

        return (
            self.samconfig.get(self.config_env, {})
            .get("deploy", {})
            .get("parameters", {})
        )

    @property
    def stack(self) -> str:
        """`<prefix>-<scope>` for a connected account, fitted so the template's `<stack>-api` function stays within Lambda's 64 — the repository's samconfig.toml never has to know the organization — else samconfig.toml's `stack_name`."""
        if self.connected:
            return fit(self.connected.prefix, f"-{self.scope or 'dev'}", STACK_MAX)

        stack = self.params.get("stack_name")

        if not stack:
            raise DeployError(
                f"{self.options.config} has no stack_name for {self.config_env}"
            )

        return stack

    @property
    def region(self) -> str | None:
        return self.options.region or self.params.get("region")

    @property
    def overrides(self) -> list[str]:
        """`--parameter-overrides`: the stage's own from samconfig.toml, then Stage set to the scope's name and the boundary of a connected account — the CLI flag replaces the file's, so they all go together."""
        own = [
            item
            for item in str(self.params.get("parameter_overrides") or "").split()
            if not item.startswith(("Stage=", "PermissionsBoundaryArn=", "RolePath="))
        ]
        own.append(f"Stage={self.scope}")

        if self.connected:
            own.append(f"PermissionsBoundaryArn={self.connected.boundary}")
            own.append(f"RolePath={self.connected.role_path}")

        return ["--parameter-overrides", " ".join(own)]

    @property
    def tags(self) -> list[str]:
        """`--tags` for a connected account: the stage's own from samconfig.toml plus the app's prefix, which the stack hands to the execution role it creates — the tag the boundary scopes that role by."""
        if not self.connected:
            return []

        own = [
            item
            for item in str(self.params.get("tags") or "").split()
            if not item.startswith(f"{PREFIX_TAG}=")
        ]
        own.append(f"{PREFIX_TAG}={self.connected.prefix}")

        return ["--tags", " ".join(own)]

    @property
    def function(self) -> str:
        return f"{self.stack}{FUNCTION_SUFFIX}"

    @property
    def template(self) -> Path:
        return self.root / TEMPLATE

    @property
    def has_template(self) -> bool:
        return self.files.exists(TEMPLATE)

    @property
    def template_text(self) -> str:
        return self.files.read_text(TEMPLATE) or ""

    @property
    def takes_alias(self) -> bool:
        return bool(ALIAS_LINE.search(self.template_text))

    @property
    def takes_boundary(self) -> bool:
        text = self.template_text

        return "PermissionsBoundaryArn" in text and "RolePath" in text


def role_path(prefix: str) -> str:
    """Where a connected account keeps an app's execution roles: CloudFormation cuts a generated role name to 64 characters, which can drop the prefix from it, so the app's roles are told apart by their IAM path instead."""
    return f"/action-platform/{prefix}/"


def _connected(ctx: Context, options: Options) -> Connected | None:
    """The organization's connected account (`AP_AWS_LAMBDA_ROLE_ARN`: an account ID or the role's ARN) and the app's prefix from `AP_APP` — unless `[deploy]` names a role of its own."""
    if options.role_arn:
        return None

    role = ctx.env.get("AP_AWS_LAMBDA_ROLE_ARN") or os.environ.get(
        "AP_AWS_LAMBDA_ROLE_ARN"
    )

    if not role:
        return None

    if re.fullmatch(r"\d{12}", role.strip()):
        role = f"arn:aws:iam::{role.strip()}:role/action-platform/ActionPlatformDeploy"

    app = options.app or ctx.env.get("AP_APP") or os.environ.get("AP_APP", "")
    parts = app.strip("/").split("/")

    if len(parts) != 3 or not all(parts):
        raise DeployError(
            f"the organization's AWS account is connected, but the app is not known as <org>/<project>/<app> (got {app!r}): deploy from the platform"
        )

    return Connected(role=role, prefix=aws_prefix(*parts))
