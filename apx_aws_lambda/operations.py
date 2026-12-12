"""The steps a deployment strategy asks of `aws/lambda`, over Lambda versions and the weighted `live` alias the HTTP API invokes. Shadow needs `mirror`, which Lambda cannot do: an alias splits invocations between versions but cannot copy them."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from action_platform.abc import TargetOperations
from action_platform.core.exception import DeployError
from action_platform.core.rollout.operations import OperationContext, OperationResult
from action_platform.runtime.logging import emit

from apx_aws_lambda.checks import ALIAS_FIX, NO_ALIAS
from apx_aws_lambda.stack import outputs_of, url_of

if TYPE_CHECKING:
    from apx_aws_lambda.lambda_ import LambdaTarget


class LambdaOperations(TargetOperations):
    name = "aws/lambda"

    def __init__(self, target: LambdaTarget) -> None:
        self.target = target

    def supports(self) -> set[str]:
        return {
            "deploy_new",
            "shift",
            "replace",
            "retire_old",
            "rollback",
            "health",
            "status",
        }

    def mirror(self, ctx: OperationContext) -> OperationResult:
        return OperationResult(
            False,
            "aws/lambda cannot mirror: a Lambda alias splits invocations between versions but cannot copy them, so shadow is unsupported",
        )

    def deploy_new(self, ctx: OperationContext) -> OperationResult:
        return self._run(ctx, self._deploy_new)

    def shift(self, ctx: OperationContext) -> OperationResult:
        return self._run(ctx, self._shift)

    def replace(self, ctx: OperationContext) -> OperationResult:
        return self._run(ctx, self._replace)

    def retire_old(self, ctx: OperationContext) -> OperationResult:
        return self._run(ctx, self._retire_old)

    def rollback(self, ctx: OperationContext) -> OperationResult:
        return self._run(ctx, self._rollback)

    def health(self, ctx: OperationContext) -> OperationResult:
        return self._run(ctx, self._health)

    def status(self, ctx: OperationContext) -> OperationResult:
        return self._run(ctx, self._status)

    def _run(self, ctx: OperationContext, step) -> OperationResult:
        emit(
            f"aws/lambda {ctx.operation or step.__name__.strip('_')} {ctx.params or ''}"
        )

        try:
            spec = self.target.spec(ctx.deploy)

            if step.__name__ in WRITES:
                spec.deployable()

            access = self.target.credentials(ctx.deploy, spec).access(spec)
            emit(f"function {spec.function} in {spec.region or 'the default region'}")
            parts = self.target.parts(spec, access)
            result = step(ctx, spec, parts)

            if result.ok and step.__name__ in MOVES and spec.takes_alias:
                self._observe(ctx, parts, result)
        except DeployError as e:
            result = OperationResult(False, str(e)[-500:])

        emit(("ok: " if result.ok else "failed: ") + result.detail)

        return result

    def _observe(self, ctx: OperationContext, parts, result: OperationResult) -> None:
        try:
            now = parts.alias.read()
        except DeployError:
            return

        new = str(
            result.data.get("rolled_back_from")
            or result.data.get("new_version")
            or ctx.data.get("new_version")
            or ctx.external_ref
            or self._new(ctx, now)
        )
        previous = result.data.get("previous_version") or ctx.data.get(
            "previous_version"
        )
        result.data["traffic"] = split(now, new, previous)
        emit(
            f"traffic: {result.data['traffic']['new_percent']}% on {new}, "
            f"{result.data['traffic']['current_percent']}% on "
            f"{result.data['traffic']['current_version'] or 'nothing else'}"
        )

    def _weighted(self, spec) -> None:
        if not spec.takes_alias:
            raise DeployError(f"{NO_ALIAS}. To fix: {ALIAS_FIX}")

    def _replace(self, ctx, spec, parts) -> OperationResult:
        if ctx.data.get("new_version") or ctx.external_ref:
            return self._shift(ctx, spec, parts)

        upto = int(ctx.params.get("upto", ctx.params.get("weight", 100)))

        return self._deploy_new(
            replace(ctx, params={"weight": upto}),
            spec,
            parts,
        )

    def _deploy_new(self, ctx, spec, parts) -> OperationResult:
        weight = int(ctx.params.get("weight", 100))

        if not spec.takes_alias:
            if weight < 100:
                self._weighted(spec)

            result = self.target.deploy(ctx.deploy)

            if not result.ok:
                return OperationResult(False, result.error or "deploy failed")

            return OperationResult(
                True, "deployed; the function has no live alias, so $LATEST serves"
            )

        previous = self._current(parts)
        emit(f"live serves {previous}" if previous else "no live alias yet")
        result = self.target.deploy(ctx.deploy)
        new = parts.alias.read()["version"]

        if previous is not None and new != previous and weight < 100:
            parts.alias.point(previous, {new: weight / 100})

        unchanged = previous is None or new == previous
        data = (
            {"new_version": new, "unchanged": True}
            if unchanged
            else {"new_version": new, "previous_version": previous}
        )

        if previous is None:
            data["first_deploy"] = True

        if not result.ok:
            return OperationResult(False, result.error or "deploy failed", new, data)

        if previous is None:
            return OperationResult(
                True,
                f"version {new} is the first behind the live alias and serves 100%",
                new,
                data,
            )

        if unchanged:
            return OperationResult(
                True, f"version {new} is live; nothing changed", new, data
            )

        return OperationResult(
            True, f"version {new} published at {weight}% beside {previous}", new, data
        )

    def _shift(self, ctx, spec, parts) -> OperationResult:
        self._weighted(spec)
        weight = int(ctx.params.get("weight", ctx.params.get("upto", 100)))
        now = parts.alias.read()
        new = self._new(ctx, now)
        primary = self._previous(ctx, now, new)

        if weight >= 100:
            parts.alias.point(new)

            return OperationResult(
                True, f"{new} serves 100%", new, {"new_version": new}
            )

        if primary is None:
            if now["version"] != new or now["weights"]:
                parts.alias.point(new)

            return OperationResult(
                True,
                f"{new} already serves 100%; nothing to shift",
                new,
                {"new_version": new},
            )

        parts.alias.point(primary, {new: weight / 100})

        return OperationResult(
            True,
            f"{new} serves {weight}%, {primary} {100 - weight}%",
            new,
            {"new_version": new, "previous_version": primary},
        )

    def _retire_old(self, ctx, spec, parts) -> OperationResult:
        if not spec.takes_alias:
            return OperationResult(
                True, "no live alias: $LATEST serves, nothing to retire"
            )

        now = parts.alias.read()
        new = self._new(ctx, now)
        parts.alias.point(new)
        keep = spec.options.retain_versions
        removed: list[str] = []

        if keep is not None:
            published = parts.alias.versions()
            stale = [v for v in published if v != new][: max(0, len(published) - keep)]

            for version in stale:
                parts.alias.delete_version(version)
                removed.append(version)

        detail = f"{new} serves 100%"

        if removed:
            detail += f"; deleted versions {', '.join(removed)}"

        return OperationResult(
            True, detail, new, {"new_version": new, "deleted_versions": removed}
        )

    def _rollback(self, ctx, spec, parts) -> OperationResult:
        self._weighted(spec)
        now = parts.alias.read()
        new = self._new(ctx, now)

        if ctx.data.get("unchanged"):
            if now["weights"]:
                parts.alias.point(now["version"])

            return OperationResult(
                True,
                f"this deploy published no new version; {now['version']} stays live",
                now["version"],
                {"previous_version": now["version"]},
            )

        previous = self._previous(ctx, now, new)

        if previous is None:
            earlier = [v for v in parts.alias.versions() if int(v) < int(new)]

            if not earlier:
                return OperationResult(False, "there is no earlier version")

            previous = earlier[-1]

        parts.alias.point(previous)

        return OperationResult(
            True,
            f"{previous} serves 100%",
            previous,
            {"previous_version": previous, "rolled_back_from": new},
        )

    def _health(self, ctx, spec, parts) -> OperationResult:
        self._weighted(spec)
        new = self._new(ctx, parts.alias.read())
        options = spec.options
        found = parts.alias.errors(new, options.health_window)
        data = {"version": new, **found}
        problems = []

        if found["Errors"] > options.max_errors:
            problems.append(f"{int(found['Errors'])} errors (max {options.max_errors})")

        if found["Throttles"] > options.max_throttles:
            problems.append(
                f"{int(found['Throttles'])} throttles (max {options.max_throttles})"
            )

        url = url_of(outputs_of(parts.stack.describe()))

        if url and options.health:
            unhealthy = self.target.health.answers(url.rstrip("/") + options.health)

            if unhealthy:
                problems.append(unhealthy)

        if problems:
            return OperationResult(
                False, f"version {new}: " + "; ".join(problems), new, data
            )

        return OperationResult(
            True,
            f"version {new}: {int(found['Invocations'])} invocations, no errors or throttles in {options.health_window}s",
            new,
            data,
        )

    def _status(self, ctx, spec, parts) -> OperationResult:
        self._weighted(spec)
        now = parts.alias.read()
        shares = ", ".join(f"{v} {round(w * 100)}%" for v, w in now["weights"].items())
        detail = f"live serves {now['version']}" + (
            f", {shares}" if shares else " at 100%"
        )

        return OperationResult(True, detail, now["version"], dict(now))

    def _current(self, parts) -> str | None:
        try:
            return parts.alias.read()["version"]
        except DeployError:
            return None

    def _new(self, ctx: OperationContext, now: dict) -> str:
        known = ctx.data.get("new_version") or ctx.external_ref

        if known:
            return str(known)

        return next(iter(now["weights"]), now["version"])

    def _previous(self, ctx: OperationContext, now: dict, new: str) -> str | None:
        known = ctx.data.get("previous_version")

        if known and str(known) != new:
            return str(known)

        return now["version"] if now["version"] != new else None


WRITES = ("_deploy_new", "_shift", "_replace", "_retire_old", "_rollback")
MOVES = ("_deploy_new", "_shift", "_replace", "_retire_old", "_rollback", "_status")


def split(now: dict, new: str, previous: str | None = None) -> dict:
    """What the `live` alias serves, as the share of `new` and of the version beside it."""
    primary, weights = (
        str(now["version"]),
        {str(k): float(v) for k, v in (now.get("weights") or {}).items()},
    )

    if new == primary:
        beside = next(iter(weights), None)
        share = round(100 - sum(weights.values()) * 100)
        current = beside or (str(previous) if previous and previous != new else None)
    else:
        share = round(weights.get(new, 0) * 100)
        current = primary

    share = max(0, min(100, share))

    return {
        "current_version": current,
        "new_version": new,
        "current_percent": 100 - share if current else 0,
        "new_percent": share,
    }
