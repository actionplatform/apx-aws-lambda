"""Readiness, one class per check, run in the order the target lists them: tooling, the overlay, the stack name, the credentials, the boundary, the stack's state, the deploy role's permissions, the template."""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from action_platform.core.context import Check
from action_platform.core.exception import DeployError

from apx_aws_lambda import architecture, shell
from apx_aws_lambda.abc import Access, Readiness, Sam, Stack
from apx_aws_lambda.spec import PREFIX_TAG, Files, Spec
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


def excluded(spec: Spec) -> str | None:
    """Why this app's template cannot run on aws/lambda, from the overlay's `excludes`, or None."""
    project = project_of(spec)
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

        return Check(self.id, False, reason, fix="deploy this app with docker")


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


Version = tuple[int, ...]
LOWEST = re.compile(r"^\s*(?:>=|>|~>|~=|\^|~|==|=)?\s*v?(\d+(?:\.\d+)?)")
NUMBER = re.compile(r"(\d+)(?:\.(\d+))?")
GEMFILE_RUBY = re.compile(r"^\s*ruby\s+[\"']([^\"']+)[\"']", re.MULTILINE)
POM_JAVA = re.compile(
    r"<(?:maven\.compiler\.release|java\.version|maven\.compiler\.target)>\s*([\d.]+)\s*<"
)
GRADLE_JAVA = re.compile(r"(?:JavaLanguageVersion\.of|jvmToolchain)\(\s*(\d+)\s*\)")
TARGET_FRAMEWORK = re.compile(r"<TargetFramework>\s*net(\d+\.\d+)")


def lowest(text: str | None) -> str | None:
    """The lowest version a constraint like `>= 3.14`, `^3.14`, `v26` or `3.14.1` allows, or None for one with no floor."""
    found = LOWEST.match(text or "")

    return found.group(1) if found else None


def version(text: str, parts: int) -> Version | None:
    found = NUMBER.search(text)

    if found is None:
        return None

    numbers = (int(found.group(1)), int(found.group(2) or 0))

    return numbers[:parts]


def first_line(files: Files, path: str) -> str | None:
    """The version on the first line of a version file such as `.nvmrc` or `.ruby-version`."""
    lines = (files.read_text(path) or "").strip().splitlines()
    found = NUMBER.search(lines[0]) if lines else None

    return found.group(0) if found else None


def parsed(files: Files, path: str) -> dict[str, Any]:
    text = files.read_text(path)

    if text is None:
        return {}

    try:
        found = json.loads(text) if path.endswith(".json") else tomllib.loads(text)
    except (json.JSONDecodeError, tomllib.TOMLDecodeError):
        return {}

    return found if isinstance(found, dict) else {}


def dig(data: dict[str, Any], *keys: str) -> str | None:
    value: Any = data

    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None

    return value if isinstance(value, str) else None


def searched(files: Files, pattern: re.Pattern[str], *paths: str) -> str | None:
    for path in paths:
        found = pattern.search(files.read_text(path) or "")

        if found:
            return found.group(1)

    return None


def python_version(files: Files) -> str | None:
    pyproject = parsed(files, "pyproject.toml")

    return (
        first_line(files, ".python-version")
        or lowest(dig(pyproject, "project", "requires-python"))
        or lowest(dig(pyproject, "tool", "poetry", "dependencies", "python"))
    )


def node_version(files: Files) -> str | None:
    return first_line(files, ".nvmrc") or lowest(
        dig(parsed(files, "package.json"), "engines", "node")
    )


def java_version(files: Files) -> str | None:
    return (
        first_line(files, ".java-version")
        or searched(files, POM_JAVA, "pom.xml")
        or searched(files, GRADLE_JAVA, "build.gradle.kts", "build.gradle")
    )


def dotnet_version(files: Files) -> str | None:
    return lowest(dig(parsed(files, "global.json"), "sdk", "version")) or searched(
        files, TARGET_FRAMEWORK, "Directory.Build.props"
    )


def ruby_version(files: Files) -> str | None:
    gemfile = searched(files, GEMFILE_RUBY, "Gemfile")

    return lowest(gemfile) if gemfile else first_line(files, ".ruby-version")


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
    language: str
    label: str
    parts: int
    runtime: Callable[[Spec], str | None]
    declared: Callable[[Files], str | None]
    files: str


RUNTIMES = (
    Runtime(
        "python",
        "Python",
        2,
        managed(r"python\d+\.\d+"),
        python_version,
        ".python-version and requires-python",
    ),
    Runtime(
        "node",
        "Node",
        1,
        managed(r"nodejs\d+\.x"),
        node_version,
        ".nvmrc and engines.node",
    ),
    Runtime(
        "java",
        "Java",
        1,
        managed(r"java\d+(?:\.al2023)?"),
        java_version,
        ".java-version and the pom or Gradle toolchain",
    ),
    Runtime(
        "dotnet",
        ".NET",
        2,
        self_contained("csharp", "dotnet10"),
        dotnet_version,
        "global.json and TargetFramework",
    ),
    Runtime(
        "ruby",
        "Ruby",
        2,
        managed(r"ruby\d+\.\d+"),
        ruby_version,
        "the Gemfile's `ruby` line and .ruby-version",
    ),
)


class RuntimeCheck(Readiness):
    """Whether the aws/lambda runtime runs the language version the app declares: `runtime.<language>`, None for an app none of `RUNTIMES` covers."""

    id = "runtime"

    def run(self, spec: Spec) -> Check | None:
        for row in RUNTIMES:
            runtime = row.runtime(spec)

            if runtime is not None:
                return self.compare(spec, row, runtime)

        return None

    def compare(self, spec: Spec, row: Runtime, runtime: str) -> Check:
        check = f"{self.id}.{row.language}"
        have = version(runtime, row.parts)
        declared = row.declared(spec.files)
        wanted = version(declared, row.parts) if declared else None

        if have is None or wanted is None or wanted <= have:
            return Check(check, True, f"{runtime} runs the app's {row.label}")

        need = ".".join(map(str, wanted))
        ceiling = ".".join(map(str, have))

        return Check(
            check,
            False,
            f"the app needs {row.label} {need}, but aws/lambda builds and runs it on {runtime}",
            fix=f"lower {row.files} to {ceiling}, or deploy this app with docker",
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
    """Whether a Ruby or Node app's function runs on the arch its native dependencies are built for: this host's. None for every other language."""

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
