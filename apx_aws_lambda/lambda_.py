"""`aws/lambda`: a SAM stack per stage. Deploy = `sam build` + `sam deploy --config-env <stage>`; rollback = CloudFormation rollback to the previous stack state; diagnose = stack status and the HTTP API url.

Credentials, in order: `role_arn` under `[deploy]` — the target assumes that role with a platform token (`sts assume-role-with-web-identity`); the organization's connected account (`AP_AWS_LAMBDA_ROLE_ARN` with `AP_APP`) — the deploy role the connect stack made, scoped to the app by the token's session tag; neither — the AWS CLI's own chain (profile, SSO, instance role). No access key anywhere."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from action_platform.abc import DeployTarget, ObserveDriver, TargetOperations
from action_platform.core.context import Check, Context, DeployResult, Diagnosis
from action_platform.core.exception import DeployError
from action_platform.core.language_runtime import RuntimeVersion
from action_platform.plugins import machine_env
from action_platform.runtime.logging import emit

from apx_aws_lambda import native, shell
from apx_aws_lambda.abc import (
    Access,
    Alias,
    Credentials,
    Health,
    Labelling,
    Sam,
    Stack,
)
from apx_aws_lambda.alias import LambdaAlias
from apx_aws_lambda.checks import (
    AliasCheck,
    ArchitectureCheck,
    BoundaryCheck,
    CredentialsCheck,
    PermissionsCheck,
    RuntimeCheck,
    SharedStackCheck,
    StackNameCheck,
    StackStateCheck,
    SupportedCheck,
    TemplateCheck,
    TemplateValidCheck,
    ToolCheck,
    excluded,
)
from apx_aws_lambda.credentials import credentials_for
from apx_aws_lambda.health import HttpHealth
from apx_aws_lambda.labelling import StackLabelling
from apx_aws_lambda.observe import CloudWatchObserver
from apx_aws_lambda.operations import LambdaOperations
from apx_aws_lambda.runtimes import pin, runtimes_of
from apx_aws_lambda.sam import HINT, SamCli
from apx_aws_lambda.spec import Options, Spec
from apx_aws_lambda.stack import CloudFormationStack, outputs_of, url_of


@dataclass(frozen=True)
class Parts:
    """Every responsibility wired to one identity."""

    access: Access
    stack: Stack
    sam: Sam
    alias: Alias
    labelling: Labelling


class LambdaTarget(DeployTarget):
    name = "aws/lambda"
    health: Health = HttpHealth()

    def __init__(
        self,
        region: str | None = None,
        config: str = "samconfig.toml",
        role_arn: str | None = None,
        session_name: str = "action-platform",
        app: str | None = None,
        health: str = "/health",
        retain_versions: int | None = None,
        max_errors: int = 0,
        max_throttles: int = 0,
        health_window: int = 300,
        scopes: dict[str, dict[str, str]] | None = None,
        main_scope: str | None = None,
        shared_scopes: list[str] | tuple[str, ...] = (),
        **_: object,
    ) -> None:
        self.options = Options(
            region=region
            or os.environ.get("AWS_REGION")
            or os.environ.get("AWS_DEFAULT_REGION"),
            config=config,
            role_arn=role_arn or machine_env().get("AWS_ROLE_ARN"),
            session_name=session_name,
            app=app,
            health=health,
            retain_versions=retain_versions,
            max_errors=max_errors,
            max_throttles=max_throttles,
            health_window=health_window,
            scopes=dict(scopes or {}),
            main_scope=main_scope,
            shared_scopes=tuple(shared_scopes),
        )

    @classmethod
    def runtimes(cls, language: str) -> list[RuntimeVersion]:
        return runtimes_of(language)

    @classmethod
    def pin_runtime(cls, root: Path, runtime: str) -> list[str]:
        return pin(root, runtime)

    def spec(self, ctx: Context) -> Spec:
        return Spec.of(ctx, self.options)

    def covers(self, ctx: Context) -> list[str]:
        return self.spec(ctx).covers

    def credentials(self, ctx: Context, spec: Spec) -> Credentials:
        return credentials_for(ctx, spec)

    def parts(self, spec: Spec, access: Access) -> Parts:
        """The implementation of every responsibility for one identity; override to swap one."""
        return Parts(
            access=access,
            stack=CloudFormationStack(spec, access),
            sam=SamCli(spec, access),
            alias=LambdaAlias(spec, access),
            labelling=StackLabelling(spec, access),
        )

    def operations(self) -> TargetOperations:
        return LambdaOperations(self)

    def env(self, ctx: Context) -> dict[str, str] | None:
        """The environment `aws` and `sam` run with: temporary credentials from `role_arn` or the connected account's deploy role, else the caller's own."""
        spec = self.spec(ctx)

        return self.credentials(ctx, spec).access(spec).env

    def preflight(self, ctx: Context) -> None:
        shell.require("sam", HINT)
        shell.require("aws", "https://aws.amazon.com/cli/")
        spec = self.spec(ctx)
        spec.deployable()
        reason = excluded(spec)

        if reason is not None:
            raise DeployError(reason)

        if not spec.has_template:
            raise DeployError(
                "template.yaml not found: apply the aws/lambda overlay first"
            )

        spec.stack
        parts = self.parts(spec, self.credentials(ctx, spec).access(spec))
        shell.aws(
            "sts", "get-caller-identity", region=spec.region, env=parts.access.env
        )
        parts.sam.validate()

    def readiness(self, ctx: Context) -> list[Check]:
        spec = self.spec(ctx)
        checks = [
            ToolCheck("sam", HINT).run(spec),
            ToolCheck("aws", "https://aws.amazon.com/cli/").run(spec),
        ]

        for gate in (
            SupportedCheck(),
            SharedStackCheck(),
            TemplateCheck(),
            StackNameCheck(),
        ):
            checks.append(gate.run(spec))

            if not checks[-1].ok:
                return checks

        checks.append(AliasCheck().run(spec))
        native = ArchitectureCheck().run(spec)

        if native is not None:
            checks.append(native)

            if not native.ok:
                return checks

        runtime = RuntimeCheck().run(spec)

        if runtime is not None:
            checks.append(runtime)

            if not runtime.ok:
                return checks

        if ctx.observed:
            return checks + self._observed(ctx, spec)

        try:
            access = self.credentials(ctx, spec).access(spec)
        except DeployError as e:
            checks.append(
                Check(
                    CredentialsCheck.id,
                    False,
                    str(e),
                    fix="connect the AWS account in the AWS Lambda plugin",
                )
            )

            return checks

        credentials = CredentialsCheck(access)
        checks.append(credentials.run(spec))

        if not checks[-1].ok:
            return checks

        parts = self.parts(spec, access)

        if spec.connected:
            checks.append(BoundaryCheck().run(spec))

        checks.append(StackStateCheck(parts.stack).run(spec))
        permissions = PermissionsCheck(access, credentials).run(spec)

        if permissions is not None:
            checks.append(permissions)

        checks.append(TemplateValidCheck(parts.sam).run(spec))

        return checks

    def _observed(self, ctx: Context, spec: Spec) -> list[Check]:
        """A stack its own pipeline deploys, with its own identity: the platform's credentials and permissions say nothing about that deploy, so only the stack's state is read, and only when an identity can read it."""
        try:
            access = self.credentials(ctx, spec).access(spec)
        except DeployError:
            access = None

        if access is None or not CredentialsCheck(access).run(spec).ok:
            return [TemplateValidCheck(self.parts(spec, Access(None)).sam).run(spec)]

        parts = self.parts(spec, access)

        return [
            StackStateCheck(parts.stack).run(spec),
            TemplateValidCheck(parts.sam).run(spec),
        ]

    def deploy(self, ctx: Context) -> DeployResult:
        shell.require("sam", HINT)
        spec = self.spec(ctx)
        spec.deployable()
        stack = spec.stack
        parts = self.parts(spec, self.credentials(ctx, spec).access(spec))

        if spec.connected and not spec.takes_boundary:
            raise DeployError(
                "template.yaml lacks the PermissionsBoundaryArn or RolePath parameter, so the execution role "
                "would land outside what a connected account may create: apply the aws/lambda overlay again "
                "(Configuration → Deploy target, or action-platform cloud set aws/lambda)"
            )

        parts.sam.build()
        addons = native.in_build(spec.root)

        if addons:
            raise DeployError(f"{native.reason(addons)}. To fix: {native.FIX}")

        parts.stack.clear_failed_creation()

        try:
            parts.sam.deploy()
        except DeployError as e:
            reason = parts.stack.failure()

            if reason:
                emit(f"aws/lambda: {stack} failed:\n{reason}")

            return DeployResult(
                ok=False,
                target=self.name,
                version=spec.version,
                error=reason.splitlines()[0] if reason else str(e)[-500:],
            )

        parts.labelling.apply()
        url = url_of(outputs_of(parts.stack.describe()))

        if url and spec.options.health:
            unhealthy = self.health.answers(url.rstrip("/") + spec.options.health)

            if unhealthy:
                emit(f"aws/lambda: {unhealthy}")

                return DeployResult(
                    ok=False,
                    target=self.name,
                    version=spec.version,
                    url=url,
                    error=unhealthy,
                )

        return DeployResult(ok=True, target=self.name, version=spec.version, url=url)

    def rollback(self, ctx: Context, to_version: str | None = None) -> None:
        if to_version:
            raise DeployError(
                "aws/lambda rolls back to the previous stack state only; "
                "to reach a version, check it out and deploy"
            )

        spec = self.spec(ctx)
        spec.deployable()
        self.parts(spec, self.credentials(ctx, spec).access(spec)).stack.rollback()

    def diagnose(self, ctx: Context) -> Diagnosis:
        spec = self.spec(ctx)
        stack = spec.stack
        parts = self.parts(spec, self.credentials(ctx, spec).access(spec))
        row = parts.stack.describe()

        if row is None:
            return Diagnosis(
                ok=False, target=self.name, status="missing", details={"stack": stack}
            )

        status = row.get("StackStatus", "")
        outputs = outputs_of(row)

        return Diagnosis(
            ok=status.endswith("_COMPLETE") and not status.startswith("ROLLBACK"),
            target=self.name,
            status=status,
            url=url_of(outputs),
            details={
                "stack": stack,
                **{k: str(v) for k, v in outputs.items()},
                "domains": ",".join(parts.stack.domains()),
                "resources": ",".join(parts.stack.resource_types()),
            },
        )

    def observer(self, ctx: Context) -> ObserveDriver | None:
        """The scope's stack read with the identity its deploy acts as; None when there is none here."""
        try:
            spec = self.spec(ctx)
            access = self.credentials(ctx, spec).access(spec)
            spec.stack
        except DeployError:
            return None

        return CloudWatchObserver(spec, access)

    def delete(self, ctx: Context) -> None:
        """The stage's stack goes, and with it the execution role SAM created."""
        spec = self.spec(ctx)
        spec.deployable()
        parts = self.parts(spec, self.credentials(ctx, spec).access(spec))

        if parts.stack.describe() is None:
            return

        parts.sam.delete()
