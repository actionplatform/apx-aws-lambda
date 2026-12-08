"""What the scope's stack says about itself, read with the identity its deploy acts as: the log groups of its functions, its CloudWatch alarms and the X-Ray traces of its functions."""

from __future__ import annotations

import time
from datetime import datetime

from action_platform.abc import ObserveDriver
from action_platform.core.exception import DeployError
from action_platform.core.observe import Alert, LogLine, ObserveQuery, TraceSummary

from apx_aws_lambda import shell
from apx_aws_lambda.abc import Access
from apx_aws_lambda.spec import Spec

FUNCTION = "AWS::Lambda::Function"
LOG_GROUP = "AWS::Logs::LogGroup"
ALARM = "AWS::CloudWatch::Alarm"
COMPOSITE_ALARM = "AWS::CloudWatch::CompositeAlarm"
MAX_TRACE_MINUTES = 6 * 60
ALARM_BATCH = 100
UNREADABLE = ("ResourceNotFoundException", "AccessDenied")


class CloudWatchObserver(ObserveDriver):
    """Logs through `logs:FilterLogEvents`, alerts through `cloudwatch:DescribeAlarms`, traces through `xray:GetTraceSummaries`."""

    signals = frozenset({"logs", "traces", "alerts"})

    def __init__(self, spec: Spec, access: Access) -> None:
        self.spec = spec
        self.env = access.env

    def _aws(self, *args: str) -> dict:
        return shell.aws(*args, region=self.spec.region, env=self.env)

    def _resources(self) -> list[dict]:
        return self._aws(
            "cloudformation",
            "list-stack-resources",
            "--stack-name",
            self.spec.stack,
        ).get("StackResourceSummaries", [])

    def _owned(self, *types: str) -> list[str]:
        return [
            row["PhysicalResourceId"]
            for row in self._resources()
            if row.get("ResourceType") in types and row.get("PhysicalResourceId")
        ]

    def log_groups(self) -> list[str]:
        groups = []

        for row in self._resources():
            kind = row.get("ResourceType")
            name = row.get("PhysicalResourceId")

            if not name:
                continue

            if kind == FUNCTION:
                groups.append(f"/aws/lambda/{name}")

            if kind == LOG_GROUP:
                groups.append(name)

        return sorted(set(groups))

    def logs(self, query: ObserveQuery) -> list[LogLine]:
        start = window_start(query.since_minutes)

        if query.after:
            start = max(start, query.after + 1)

        lines: list[LogLine] = []

        for group in self.log_groups():
            args = [
                "logs",
                "filter-log-events",
                "--log-group-name",
                group,
                "--start-time",
                str(start),
                "--max-items",
                str(query.limit),
            ]

            if query.filter:
                args += ["--filter-pattern", query.filter]

            try:
                events = self._aws(*args).get("events", [])
            except DeployError as e:
                if not unreadable(e):
                    raise

                continue

            for event in events:
                lines.append(
                    LogLine(
                        timestamp=int(event.get("timestamp") or 0),
                        message=(event.get("message") or "").rstrip("\n"),
                        stream=event.get("logStreamName") or "",
                    )
                )

        lines.sort(key=lambda line: line.timestamp)

        return lines[: query.limit]

    def _alarms(self, names: list[str]) -> list[dict]:
        """The alarms of `names`; when one of them is refused, each is asked alone and the refused ones are left out."""
        args = [
            "cloudwatch",
            "describe-alarms",
            "--alarm-types",
            "MetricAlarm",
            "CompositeAlarm",
        ]

        try:
            data = self._aws(*args, "--alarm-names", *names)
        except DeployError as e:
            if not unreadable(e):
                raise

            if len(names) == 1:
                return []

            return [row for name in names for row in self._alarms([name])]

        return data.get("MetricAlarms", []) + data.get("CompositeAlarms", [])

    def alerts(self, query: ObserveQuery) -> list[Alert]:
        names = self._owned(ALARM, COMPOSITE_ALARM)
        found: list[Alert] = []

        for i in range(0, len(names), ALARM_BATCH):
            for row in self._alarms(names[i : i + ALARM_BATCH]):
                found.append(
                    Alert(
                        name=row.get("AlarmName", ""),
                        state=row.get("StateValue", ""),
                        reason=row.get("StateReason", ""),
                        updated_at=epoch_ms(row.get("StateUpdatedTimestamp")),
                    )
                )

        if query.filter:
            needle = query.filter.lower()
            found = [a for a in found if needle in a.name.lower()]

        found.sort(key=lambda a: a.name)

        return found[: query.limit]

    def traces(self, query: ObserveQuery) -> list[TraceSummary]:
        functions = self._owned(FUNCTION)

        if not functions:
            return []

        end = int(time.time())
        start = end - 60 * min(query.since_minutes, MAX_TRACE_MINUTES)

        if query.after:
            start = max(start, query.after // 1000)

        expression = " OR ".join(f'service("{name}")' for name in functions)

        if query.filter:
            expression = f"({expression}) AND ({query.filter})"

        data = self._aws(
            "xray",
            "get-trace-summaries",
            "--start-time",
            str(start),
            "--end-time",
            str(end),
            "--filter-expression",
            expression,
            "--max-items",
            str(query.limit),
        )
        owned = set(functions)
        found = [
            summary_of(row)
            for row in data.get("TraceSummaries", [])
            if owned & {s.get("Name") for s in row.get("ServiceIds") or []}
        ]
        found.sort(key=lambda t: t.started_at)

        return found[-query.limit :]


def unreadable(error: DeployError) -> bool:
    return any(code in str(error) for code in UNREADABLE)


def window_start(since_minutes: int) -> int:
    return int(time.time() * 1000) - since_minutes * 60 * 1000


def epoch_ms(value: object) -> int | None:
    """A timestamp as the CLI prints it, epoch seconds or ISO 8601, in epoch milliseconds."""
    if isinstance(value, (int, float)):
        return int(value * 1000)

    if isinstance(value, str) and value:
        try:
            return int(datetime.fromisoformat(value).timestamp() * 1000)
        except ValueError:
            return None

    return None


def started_of(row: dict) -> int:
    """`StartTime` when X-Ray gives it, else the epoch seconds the trace id carries (`1-<hex seconds>-…`)."""
    started = epoch_ms(row.get("StartTime"))

    if started is not None:
        return started

    try:
        return int(str(row.get("Id", "")).split("-")[1], 16) * 1000
    except (IndexError, ValueError):
        return 0


def summary_of(row: dict) -> TraceSummary:
    http = row.get("Http") or {}
    route = " ".join(p for p in (http.get("HttpMethod"), http.get("HttpURL")) if p)
    name = route or (row.get("EntryPoint") or {}).get("Name") or ""
    duration = row.get("Duration")

    if row.get("HasFault"):
        status = "fault"
    elif row.get("HasError"):
        status = "error"
    elif row.get("HasThrottle"):
        status = "throttle"
    else:
        status = "ok"

    return TraceSummary(
        id=row.get("Id", ""),
        name=name,
        started_at=started_of(row),
        duration_ms=duration * 1000 if isinstance(duration, (int, float)) else None,
        status=status,
    )
