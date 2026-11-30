"""Names in a connected account: `ap-<org>--<app>--<scope>` with every slug whole, refused when a resource would pass its AWS limit; a resource made before keeps the name it has, which the platform's session tag says.

No organization or app slug holds `--`, so the one after the app ends it: one app's names never start another app's. The one after the organization keeps them apart from names made before, `ap-<org>-<project>-…`, which have the project's first character where these have a hyphen."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from action_platform.core.exception import DeployError
from action_platform.core.naming import aws_prefix, fit

FUNCTION_SUFFIX = "-api"
LEGACY_STACK_MAX = 64 - len(FUNCTION_SUFFIX)


@dataclass(frozen=True)
class AppRef:
    """The app a deploy is for, as the platform names it: `<org>/<project>/<app>`."""

    organization: str
    project: str
    app: str

    @classmethod
    def parse(cls, value: str) -> AppRef | None:
        parts = value.strip("/").split("/")

        if len(parts) != 3 or not all(parts):
            return None

        return cls(*parts)

    @property
    def prefix(self) -> str:
        """`ap-<org>--<app>-`: the session tag of the app's deploys; every one of its names is `<prefix>-<scope>`, so it starts `ap-<org>--<app>--`."""
        return f"ap-{self.organization}--{self.app}-"

    @property
    def legacy_prefix(self) -> str:
        """`ap-<org>-<project>-<app>`, fitted: what names made before carry."""
        return aws_prefix(self.organization, self.project, self.app)


@dataclass(frozen=True)
class Limit:
    resource: str
    max: int
    pattern: str = "{name}"

    def of(self, name: str) -> str:
        return self.pattern.format(name=name)


LAMBDA_LIMITS = (
    Limit("Lambda function name", 64, "{name}" + FUNCTION_SUFFIX),
    Limit("CloudFormation stack name", 128),
    Limit("HTTP API name", 128),
    Limit("CloudWatch log group name", 512, "/aws/lambda/{name}" + FUNCTION_SUFFIX),
)


@dataclass(frozen=True)
class Prefix:
    """The prefix a deploy's names start with, and whether it is the one of names made before."""

    value: str
    legacy: bool = False


def prefix_for(ref: AppRef, tagged: str) -> Prefix:
    """The prefix the platform's token carries: the old one for an app's resources made before, `ap-<org>--<app>-` otherwise or when no token says."""
    if not tagged or tagged == ref.prefix:
        return Prefix(whole(ref))

    if tagged == ref.legacy_prefix:
        return Prefix(tagged, legacy=True)

    raise DeployError(
        f"the platform's token scopes this deploy to {tagged}, which is neither {ref.prefix} nor {ref.legacy_prefix}: update the platform or the plugin"
    )


def whole(ref: AppRef) -> str:
    """The app's prefix, refused when the organization or the app holds `--` or starts or ends with a hyphen: its names could then start another app's."""
    for kind, slug in (("organization", ref.organization), ("app", ref.app)):
        if "--" in slug or slug.startswith("-") or slug.endswith("-"):
            raise DeployError(
                f"the {kind} {slug!r} holds a double hyphen or starts or ends with one, "
                "so its AWS names could start another app's: rename it"
            )

    return ref.prefix


def within(name: str, limits: Iterable[Limit]) -> str:
    """`name` when every resource it names fits; DeployError naming the first limit passed."""
    for limit in limits:
        resource = limit.of(name)

        if len(resource) > limit.max:
            raise DeployError(
                f"{resource} is {len(resource)} characters, over the {limit.resource} limit of {limit.max}: "
                "the organization, app and scope are never cut, so shorten one of their slugs"
            )

    return name


def scoped(prefix: Prefix, scope: str, limits: Iterable[Limit]) -> str:
    """`<prefix>-<scope>`, whole, within `limits`."""
    return within(f"{prefix.value}-{scope}", limits)


def stack_name(prefix: Prefix, scope: str) -> str:
    """`<prefix>-<scope>` within every Lambda overlay limit, `ap-<org>--<app>--<scope>` for a new one; a stack made before keeps its fitted name."""
    if prefix.legacy:
        return fit(prefix.value, f"-{scope}", LEGACY_STACK_MAX)

    return scoped(prefix, scope, LAMBDA_LIMITS)
