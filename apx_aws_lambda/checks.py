"""Readiness, one class per check, run in the order the target lists them: tooling, the overlay, the stack name, the credentials, the boundary, the stack's state, the deploy role's permissions, the template."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from action_platform.core.context import Check
from action_platform.core.exception import DeployError
from action_platform.core.language_runtime import (
    LANGUAGES,
    configured,
    parsed,
    version,
)

from apx_aws_lambda import architecture, native, shell
from apx_aws_lambda.abc import Access, Readiness, Sam, Stack
from apx_aws_lambda.spec import PREFIX_TAG, Spec
from apx_aws_lambda.stack import FAILED_CREATION


class ToolCheck(Readiness):
    def __init__(self, tool: str, hint: str) -> None:
        self.tool = tool
        self.hint = hint
        self.id = f"tool.{tool}"

    def run(self, spec: Spec) -> Check:
        try:
            shell.require(self.tool, self.hint)
        except DeployError as e:
            return Check(self.id, False, str(e), fix=self.hint)

        return Check(self.id, True, "installed")


INDEX = Path(__file__).parent / "overlays" / "index.json"


def project_of(spec: Spec) -> dict[str, Any]:
    """The `[project]` table of the app's platform.toml, empty when there is none."""
    project = parsed(spec.files, "platform.toml").get("project")

    return project if isinstance(project, dict) else {}


UNSUPPORTED = {
    "ruby": "aws/lambda does not run Ruby apps: native gems built on the platform's Debian worker need a newer glibc than Lambda's Amazon Linux 2023 provides",
}


def excluded(spec: Spec) -> str | None:
    """Why this app cannot run on aws/lambda, from its language, a Node lockfile's native addons or the overlay's `excludes`, or None."""
    project = project_of(spec)
    language = str(project.get("language") or "")

    if language in UNSUPPORTED:
        return UNSUPPORTED[language]

    if language == "node":
        packages = native.in_lockfile(spec.files)

        if packages:
            return native.reason(packages)

    parts = [str(project.get(key) or "") for key in ("type", "stack", "template")]

    if not all(parts):
        return None

    rows = json.loads(INDEX.read_text(encoding="utf-8"))["clouds"][0]["excludes"]

    return next((r["reason"] for r in rows if r["template"] == "/".join(parts)), None)


class SupportedCheck(Readiness):
    id = "template.supported"

    def run(self, spec: Spec) -> Check:
        reason = excluded(spec)

        if reason is None:
            return Check(self.id, True, "the template runs on aws/lambda")

        return Check(self.id, False, reason, fix=native.FIX)


class TemplateCheck(Readiness):
    id = "template.present"

    def run(self, spec: Spec) -> Check:
        if spec.has_template:
            return Check(self.id, True, "template.yaml is there")

        return Check(
            self.id,
            False,
            "template.yaml not found",
            fix="apply the aws/lambda overlay: action-platform cloud set aws/lambda",
        )


class SharedStackCheck(Readiness):
    id = "stack.shared"

    def run(self, spec: Spec) -> Check:
        try:
            spec.deployable()
        except DeployError as e:
            return Check(
                self.id, False, str(e), fix=f"deploy the {spec.owner!r} scope instead"
            )

        return Check(self.id, True, "deployed on its own stack")


class StackNameCheck(Readiness):
    id = "stack.name"

    def run(self, spec: Spec) -> Check:
        try:
            return Check(self.id, True, spec.stack)
        except DeployError as e:
            return Check(self.id, False, str(e), fix="fill samconfig.toml")


class CredentialsCheck(Readiness):
    """Who the deploy acts as; `identity` keeps the answer for the permissions check."""

    id = "aws.credentials"

    def __init__(self, access: Access) -> None:
        self.access = access
        self.identity: dict = {}

    def run(self, spec: Spec) -> Check:
        try:
            self.identity = shell.aws(
                "sts", "get-caller-identity", region=spec.region, env=self.access.env
            )
        except DeployError as e:
            return Check(
                self.id,
                False,
                str(e),
                fix="connect the AWS account in the AWS Lambda plugin",
            )

        return Check(self.id, True, self.identity.get("Arn", "credentials work"))


class BoundaryCheck(Readiness):
    id = "template.boundary"

    def run(self, spec: Spec) -> Check:
        if spec.takes_boundary:
            return Check(self.id, True, "the execution role takes the boundary")

        return Check(
            self.id,
            False,
            "template.yaml lacks the PermissionsBoundaryArn or RolePath parameter: a connected account creates the execution role only within its boundary, under the app's path",
            fix="apply the aws/lambda overlay again: action-platform cloud set aws/lambda",
        )


NO_ALIAS = (
    "template.yaml: ApiFunction has no `AutoPublishAlias: live` under its Properties, "
    "so the HTTP API invokes the function's $LATEST and no alias can split its traffic; "
    "rolling, blue-green and canary need it, recreate does not"
)
ALIAS_FIX = (
    "update the aws/lambda overlay (Configuration → Deploy target → apply aws/lambda, "
    "or action-platform cloud set aws/lambda), which adds `AutoPublishAlias: live` "
    "under ApiFunction → Properties, then release; or deploy with Recreate"
)


class AliasCheck(Readiness):
    id = "template.alias"

    def run(self, spec: Spec) -> Check:
        if spec.takes_alias:
            return Check(self.id, True, "ApiFunction publishes the live alias")

        return Check(self.id, False, NO_ALIAS, severity="warning", fix=ALIAS_FIX)


def managed(pattern: str) -> Callable[[Spec], str | None]:
    """The template's `Runtime:` identifier when it matches `pattern`."""
    runtime = re.compile(rf"^\s*Runtime:\s*({pattern})\s*$", re.MULTILINE)

    def found(spec: Spec) -> str | None:
        match = runtime.search(spec.template_text)

        return match.group(1) if match else None

    return found


def self_contained(language: str, runtime: str) -> Callable[[Spec], str | None]:
    """`runtime` for an app in `language` the overlay publishes self-contained on `provided.al2023`."""
    provided = managed(r"provided\.al2023")

    def found(spec: Spec) -> str | None:
        if provided(spec) is None or project_of(spec).get("language") != language:
            return None

        return runtime

    return found


@dataclass(frozen=True)
class Runtime:
    check: str
    language: str
    runtime: Callable[[Spec], str | None]


RUNTIMES = (
    Runtime("python", "python", managed(r"python\d+\.\d+")),
    Runtime("node", "node", managed(r"nodejs\d+\.x")),
    Runtime("java", "java", managed(r"java\d+(?:\.al2023)?")),
    Runtime("dotnet", "csharp", self_contained("csharp", "dotnet10")),
)
TEMPLATE_RUNTIME = managed(r"\S+")


class RuntimeCheck(Readiness):
    """With `[project] runtime` set, whether template.yaml runs it (`runtime.template`); without it, whether the template's runtime runs the language version the app declares (`runtime.<language>`), None for an app none of `RUNTIMES` covers."""

    id = "runtime"

    def run(self, spec: Spec) -> Check | None:
        wanted = configured(parsed(spec.files, "platform.toml"))

        if wanted is not None:
            return self.pinned(spec, wanted)

        for row in RUNTIMES:
            runtime = row.runtime(spec)

            if runtime is not None:
                return self.compare(spec, row, runtime)

        return None

    def pinned(self, spec: Spec, wanted: str) -> Check:
        check = f"{self.id}.template"
        have = TEMPLATE_RUNTIME(spec)

        if have == wanted:
            return Check(check, True, f"template.yaml runs {wanted}")

        return Check(
            check,
            False,
            f"template.yaml runs {have or 'no Runtime'}, but platform.toml's [project] runtime is {wanted}",
            fix=f"change the runtime from the app's Settings › Runtime, which rewrites template.yaml, or set `Runtime: {wanted}` in it",
        )

    def compare(self, spec: Spec, row: Runtime, runtime: str) -> Check:
        check = f"{self.id}.{row.check}"
        language = LANGUAGES[row.language]
        have = version(runtime, language.parts)
        declared = language.declared(spec.files)
        wanted = version(declared, language.parts) if declared else None

        if have is None or wanted is None or wanted <= have:
            return Check(check, True, f"{runtime} runs the app's {language.label}")

        need = ".".join(map(str, wanted))
        ceiling = ".".join(map(str, have))

        return Check(
            check,
            False,
            f"the app needs {language.label} {need}, but aws/lambda builds and runs it on {runtime}",
            fix=f"lower {language.files} to {ceiling}, or deploy this app with docker",
        )


class StackStateCheck(Readiness):
    id = "stack.state"

    def __init__(self, stack: Stack) -> None:
        self.stack = stack

    def run(self, spec: Spec) -> Check:
        status = self.stack.status()

        if status is None:
            return Check(self.id, True, "no stack yet; the deploy creates it")

        if status in FAILED_CREATION:
            return Check(
                self.id,
                True,
                f"{status}: the failed first creation is deleted before the deploy",
                severity="warning",
            )

        if status.endswith("_IN_PROGRESS"):
            return Check(
                self.id,
                False,
                f"{status}: another operation is running on the stack",
                fix="wait for it to finish, or cancel it in CloudFormation",
            )

        if status.endswith("_FAILED"):
            return Check(
                self.id,
                False,
                status,
                fix="the stack needs attention in CloudFormation before a deploy can update it",
            )

        return Check(self.id, True, status)


class PermissionsCheck(Readiness):
    """The deploy role simulated against what the template needs — for a connected account with the session tag, the boundary and the service the execution role goes to as context."""

    id = "aws.permissions"

    def __init__(self, access: Access, credentials: CredentialsCheck) -> None:
        self.access = access
        self.credentials = credentials

    def run(self, spec: Spec) -> Check | None:
        identity = self.credentials.identity
        role = self.access.deploy_role or role_of(identity.get("Arn", ""))

        if not role:
            return None

        stack = spec.stack
        account = identity.get("Account", "")
        region = spec.region or "us-east-1"
        wanted: list[tuple[list[str], list[str]]] = [
            (
                ["cloudformation:CreateChangeSet", "cloudformation:DescribeStacks"],
                [f"arn:aws:cloudformation:{region}:{account}:stack/{stack}/*"],
            ),
            (
                ["lambda:CreateFunction", "lambda:UpdateFunctionCode"],
                [f"arn:aws:lambda:{region}:{account}:function:{spec.function}"],
            ),
            (
                ["logs:CreateLogGroup"],
                [
                    f"arn:aws:logs:{region}:{account}:log-group:/aws/lambda/{spec.function}"
                ],
            ),
        ]
        layers = layers_of(spec, region)

        if layers:
            wanted.append((["lambda:GetLayerVersion"], layers))

        context: list[str] = []

        if spec.connected:
            execution = f"arn:aws:iam::{account}:role{spec.connected.role_path}{stack}-ApiFunctionRole"
            wanted.append((["iam:CreateRole", "iam:PassRole"], [execution]))
            context = [
                "--context-entries",
                f"ContextKeyName=aws:PrincipalTag/{PREFIX_TAG},ContextKeyValues={spec.connected.prefix},ContextKeyType=string",
                f"ContextKeyName=iam:PermissionsBoundary,ContextKeyValues={spec.connected.boundary},ContextKeyType=string",
                "ContextKeyName=iam:PassedToService,ContextKeyValues=lambda.amazonaws.com,ContextKeyType=string",
            ]

        denied: list[str] = []

        for actions, resources in wanted:
            try:
                data = shell.aws(
                    "iam",
                    "simulate-principal-policy",
                    "--policy-source-arn",
                    role,
                    "--action-names",
                    *actions,
                    "--resource-arns",
                    *resources,
                    *context,
                    env=self.access.env,
                )
            except DeployError as e:
                return Check(
                    self.id,
                    True,
                    f"not simulated: {str(e)[:200]}",
                    severity="warning",
                )

            for row in data.get("EvaluationResults") or []:
                if row.get("EvalDecision") != "allowed":
                    denied.append(
                        f"{row.get('EvalActionName')} on {row.get('EvalResourceName')}"
                    )

        if denied:
            return Check(
                self.id,
                False,
                f"{role} may not: " + "; ".join(denied),
                fix="widen the deploy role's policy (update the connect stack when it created the role)",
            )

        return Check(self.id, True, f"{role} may deploy {stack}")


class TemplateValidCheck(Readiness):
    id = "template.valid"

    def __init__(self, sam: Sam) -> None:
        self.sam = sam

    def run(self, spec: Spec) -> Check:
        try:
            self.sam.validate()
        except DeployError as e:
            return Check(self.id, False, str(e), fix="fix template.yaml")

        return Check(self.id, True, "sam validate --lint passes")


def role_of(arn: str) -> str | None:
    found = re.match(r"^arn:aws:sts::(\d+):assumed-role/([^/]+)/", arn)

    return f"arn:aws:iam::{found.group(1)}:role/{found.group(2)}" if found else None


def layers_of(spec: Spec, region: str) -> list[str]:
    text = spec.template_text.replace("${AWS::Region}", region)

    return sorted(
        set(re.findall(r"arn:aws:lambda:[\w-]+:\d{12}:layer:[\w-]+:\d+", text))
    )


class ArchitectureCheck(Readiness):
    """Whether a Node app's function runs on the arch its native dependencies are built for: this host's. None for every other language."""

    id = "template.architecture"

    def run(self, spec: Spec) -> Check | None:
        if not architecture.native(spec.language):
            return None

        host = architecture.host()

        runs = spec.architecture or architecture.fixed(spec.template_text)

        if runs == host:
            return Check(self.id, True, f"the function runs on {host}, as it is built")

        return Check(
            self.id,
            False,
            f"template.yaml runs the function on {runs} and has no Architecture parameter, "
            f"but {architecture.NATIVE[spec.language]} are built on this {host} host and cannot load on {runs}",
            fix="apply the aws/lambda overlay again (action-platform cloud set aws/lambda), which adds the Architecture parameter, then release",
        )
