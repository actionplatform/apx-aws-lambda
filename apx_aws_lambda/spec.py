"""What one call is about, resolved once from the target's options, the context and `samconfig.toml`: the scope, the stack, the region, its tags and — for a connected account — the app's prefix, deploy role and boundary. Nothing here talks to AWS.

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
from action_platform.plugins import machine_env

from apx_aws_lambda import architecture
from apx_aws_lambda.labels import PREFIX_TAG, Labels, repository_of
from apx_aws_lambda.naming import (
    FUNCTION_SUFFIX,
    AppRef,
    Prefix,
    prefix_for,
    stack_name,
)
from apx_aws_lambda.session import tagged_prefix

__all__ = ["PREFIX_TAG", "Connected", "Disk", "Files", "Options", "Spec"]

BOUNDARY = "policy/action-platform/ActionPlatformAppBoundary"
TEMPLATE = "template.yaml"
ALIAS_LINE = re.compile(r"^\s*AutoPublishAlias:\s*['\"]?live['\"]?\s*$", re.M)
DEFAULT_SCOPE = "dev"
PARAMETERS = (
    "ActionPlatformOrganization",
    "ActionPlatformProject",
    "ActionPlatformApp",
    "ActionPlatformRelease",
    "ActionPlatformRepository",
    "ActionPlatformPrefix",
)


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
    scopes: dict[str, dict[str, str]] = field(default_factory=dict)
    main_scope: str | None = None
    shared_scopes: tuple[str, ...] = ()

    def scope_option(self, scope: str, key: str) -> str | None:
        value = (self.scopes.get(scope) or {}).get(key)

        return str(value) if value else None

    def __post_init__(self) -> None:
        if not self.shared_scopes:
            return

        if not self.main_scope:
            raise DeployError(
                "shared_scopes needs main_scope: the scope whose deploy updates the shared stack"
            )

        if self.main_scope in self.shared_scopes:
            raise DeployError(
                f"main_scope {self.main_scope!r} cannot also be in shared_scopes"
            )


@dataclass(frozen=True)
class Connected:
    """The organization's connected account: the deploy role its connect stack made, and the app's prefix every resource is scoped by — the old `ap-<org>-<project>-<app>` for a stack made before, which keeps its name."""

    role: str
    naming: Prefix

    @property
    def prefix(self) -> str:
        return self.naming.value

    @property
    def legacy(self) -> bool:
        return self.naming.legacy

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
    ref: AppRef | None = None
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
            ref=ref_in(ctx, options.app),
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
    def owner(self) -> str:
        """The scope whose stack this one runs on: `main_scope` for a scope in `shared_scopes`, else itself."""
        return self.options.main_scope if self.shares else self.scope

    @property
    def shares(self) -> bool:
        return self.scope in self.options.shared_scopes

    @property
    def covers(self) -> list[str]:
        """The scopes one deploy of this one also ships to: the shared ones when it is the main scope."""
        if self.options.main_scope and self.scope == self.options.main_scope:
            return list(self.options.shared_scopes)

        return []

    def deployable(self) -> None:
        """Refuses a scope that shares another's stack: only the main scope's deploy changes it."""
        if self.shares:
            raise DeployError(
                f"scope {self.scope!r} shares the stack of {self.owner!r}: deploy {self.owner!r}, which updates every scope on it"
            )

    @property
    def config_env(self) -> str:
        return self.options.scope_option(self.owner, "config_env") or (
            "prod" if self.owner == "prod" else "default"
        )

    @property
    def stage(self) -> str:
        return self.options.scope_option(self.scope, "stage") or self.scope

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
        """`ap-<org>--<app>--<scope>` for a connected account, whole, or the name a stack made before keeps — the repository's samconfig.toml never has to know the organization — else samconfig.toml's `stack_name`."""
        if self.connected:
            return stack_name(self.connected.naming, self.owner or DEFAULT_SCOPE)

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
        """`--parameter-overrides`: the stage's own from samconfig.toml, then Stage set to the scope's `stage` (its name unless `[deploy.scopes]` says otherwise), the boundary of a connected account and a Node app's Architecture — the CLI flag replaces the file's, so they all go together."""
        own = [
            item
            for item in str(self.params.get("parameter_overrides") or "").split()
            if item.split("=", 1)[0]
            not in ("Stage", "PermissionsBoundaryArn", "RolePath")
        ]
        own.append(f"Stage={self.stage}")

        if self.connected:
            own.append(f"PermissionsBoundaryArn={self.connected.boundary}")
            own.append(f"RolePath={self.connected.role_path}")

        if self.architecture:
            own = [i for i in own if i.split("=", 1)[0] != "Architecture"]
            own.append(f"Architecture={self.architecture}")

        if self.takes_labels:
            own = [i for i in own if i.split("=", 1)[0] not in PARAMETERS]
            own += [f"{k}={v}" for k, v in self.parameters.items()]

        return ["--parameter-overrides", " ".join(own)]

    @property
    def parameters(self) -> dict[str, str]:
        """What the overlay's template turns into the HTTP API's tags and the function's description, which stack tags do not reach."""
        labels = self.labels
        ref = labels.ref

        return dict(
            zip(
                PARAMETERS,
                (
                    ref.organization if ref else "",
                    ref.project if ref else "",
                    ref.app if ref else "",
                    labels.release,
                    labels.repository,
                    labels.prefix,
                ),
                strict=True,
            )
        )

    @property
    def labels(self) -> Labels:
        """Who every resource belongs to, the release on it, and the prefix a connected account scopes it by."""
        return Labels(
            ref=self.ref,
            name=self.stack,
            scope=self.scope or DEFAULT_SCOPE,
            release=self.version,
            repository=repository_in(self.context),
            prefix=self.connected.prefix if self.connected else "",
        )

    @property
    def tags(self) -> list[str]:
        """`--tags` for a deploy the platform names: the stage's own from samconfig.toml plus the labels, which CloudFormation hands to every resource that takes stack tags — the prefix among them, the tag the boundary scopes the execution role by."""
        if not self.ref and not self.connected:
            return []

        labels = self.labels.tags

        own = [
            item
            for item in str(self.params.get("tags") or "").split()
            if item.split("=", 1)[0] not in labels
        ]
        own += [f"{k}={v}" for k, v in labels.items()]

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
    def takes_labels(self) -> bool:
        text = self.template_text

        return all(p in text for p in PARAMETERS)

    @property
    def language(self) -> str:
        """`[project] language` in platform.toml, empty when it names none."""
        try:
            found = tomllib.loads(self.files.read_text("platform.toml") or "")
        except tomllib.TOMLDecodeError:
            return ""

        project = found.get("project")

        return str(project.get("language") or "") if isinstance(project, dict) else ""

    @property
    def architecture(self) -> str | None:
        """The build host's arch for a Node app whose template takes the `Architecture` parameter, else None: the template's default stands."""
        if architecture.native(self.language) and architecture.declared(
            self.template_text
        ):
            return architecture.host()

        return None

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

    role = ctx.env.get("AP_AWS_LAMBDA_ROLE_ARN") or machine_env().get(
        "AP_AWS_LAMBDA_ROLE_ARN"
    )

    if not role:
        return None

    return connected_account(ctx, role, options.app)


def connected_account(ctx: Context, role: str, app: str | None) -> Connected:
    """The deploy role, and the prefix the platform's token carries for the app: the old one for its resources made before, `ap-<org>--<app>-` otherwise."""
    named = app_in(ctx, app)
    ref = AppRef.parse(named)

    if ref is None:
        raise DeployError(
            f"the organization's AWS account is connected, but the app is not known as <org>/<project>/<app> (got {named!r}): deploy from the platform"
        )

    return Connected(
        role=deploy_role_of(role), naming=prefix_for(ref, tagged_prefix(ctx))
    )


def deploy_role_of(value: str) -> str:
    """The deploy role the connect stack made, from the account ID or the role's ARN."""
    account = value.strip()

    if re.fullmatch(r"\d{12}", account):
        return f"arn:aws:iam::{account}:role/action-platform/ActionPlatformDeploy"

    return account


def app_in(ctx: Context, app: str | None) -> str:
    return app or ctx.env.get("AP_APP") or os.environ.get("AP_APP", "")


def ref_in(ctx: Context, app: str | None) -> AppRef | None:
    return AppRef.parse(app_in(ctx, app))


def repository_in(ctx: Context) -> str:
    return repository_of(
        ctx.env.get("AP_REPOSITORY") or os.environ.get("AP_REPOSITORY", "")
    )
