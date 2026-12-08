"""The observer reads the stack's logs, alarms and traces through `aws`; here `aws` is faked and nothing reaches AWS."""

import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from action_platform.core.context import Context
from action_platform.core.exception import DeployError
from action_platform.core.observe import ObserveQuery

from apx_aws_lambda import shell
from apx_aws_lambda.abc import Access
from apx_aws_lambda.lambda_ import LambdaTarget
from apx_aws_lambda.observe import CloudWatchObserver, epoch_ms, started_of

SAMCONFIG = """version = 0.1
[default.deploy.parameters]
stack_name = "shop-dev"
region = "us-east-1"
"""

RESOURCES = {
    "StackResourceSummaries": [
        {"ResourceType": "AWS::Lambda::Function", "PhysicalResourceId": "shop-dev-api"},
        {"ResourceType": "AWS::Logs::LogGroup", "PhysicalResourceId": "/shop/jobs"},
        {
            "ResourceType": "AWS::CloudWatch::Alarm",
            "PhysicalResourceId": "shop-dev-5xx",
        },
        {"ResourceType": "AWS::IAM::Role", "PhysicalResourceId": "shop-dev-role"},
    ]
}


class ObserverTest(unittest.TestCase):
    def setUp(self):
        for patcher in (
            mock.patch.object(
                shell, "require", lambda tool, hint: [f"/usr/bin/{tool}"]
            ),
            mock.patch.object(shell, "run", self.fake_run),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "samconfig.toml").write_text(SAMCONFIG)
        self.calls: list[list[str]] = []
        self.answers: dict[str, dict] = {
            "cloudformation list-stack-resources": RESOURCES
        }
        self.refused: set[str] = set()

    def fake_run(self, args, cwd=None, env=None):
        self.calls.append(args[1:])

        if self.refused & set(args):
            raise shell.DeployError("aws failed: (AccessDeniedException)")

        return json.dumps(self.answers.get(" ".join(args[1:3]), {}))

    def observer(self) -> CloudWatchObserver:
        driver = LambdaTarget().observer(Context(repo_root=self.root))
        assert isinstance(driver, CloudWatchObserver)

        return driver

    def call(self, key: str) -> list[list[str]]:
        return [c for c in self.calls if " ".join(c[:2]) == key]

    def test_the_target_reads_logs_traces_and_alerts(self):
        self.assertEqual(
            self.observer().signals, frozenset({"logs", "traces", "alerts"})
        )

    def test_no_stack_name_means_no_observer(self):
        (self.root / "samconfig.toml").write_text("version = 0.1\n")

        self.assertIsNone(LambdaTarget().observer(Context(repo_root=self.root)))

    def test_no_identity_means_no_observer(self):
        with mock.patch(
            "apx_aws_lambda.lambda_.credentials_for",
            side_effect=DeployError("no AWS identity for this app"),
        ):
            self.assertIsNone(LambdaTarget().observer(Context(repo_root=self.root)))

    def test_logs_merge_the_functions_and_the_stacks_log_groups_oldest_first(self):
        self.answers["logs filter-log-events"] = {
            "events": [
                {"timestamp": 20, "message": "b\n", "logStreamName": "s1"},
                {"timestamp": 10, "message": "a", "logStreamName": "s1"},
            ]
        }

        lines = self.observer().logs(ObserveQuery.bounded(limit=3, filter="ERROR"))
        groups = [
            c[c.index("--log-group-name") + 1]
            for c in self.call("logs filter-log-events")
        ]

        self.assertEqual(groups, ["/aws/lambda/shop-dev-api", "/shop/jobs"])
        self.assertEqual([line.timestamp for line in lines], [10, 10, 20])
        self.assertEqual(lines[-1].message, "b")
        self.assertEqual(lines[-1].stream, "s1")

        for c in self.call("logs filter-log-events"):
            self.assertEqual(c[c.index("--filter-pattern") + 1], "ERROR")
            self.assertEqual(c[c.index("--max-items") + 1], "3")

    def test_a_tail_starts_after_the_newest_line_it_has(self):
        after = int(time.time() * 1000) - 1000
        self.observer().logs(ObserveQuery.bounded(after=after))

        for c in self.call("logs filter-log-events"):
            self.assertEqual(c[c.index("--start-time") + 1], str(after + 1))

    def test_alerts_are_the_stacks_alarms(self):
        self.answers["cloudwatch describe-alarms"] = {
            "MetricAlarms": [
                {
                    "AlarmName": "shop-dev-5xx",
                    "StateValue": "ALARM",
                    "StateReason": "Threshold Crossed",
                    "StateUpdatedTimestamp": "2026-12-08T10:00:00+00:00",
                }
            ]
        }

        alerts = self.observer().alerts(ObserveQuery.bounded())
        call = self.call("cloudwatch describe-alarms")[0]

        self.assertEqual(call[call.index("--alarm-names") + 1], "shop-dev-5xx")
        self.assertEqual(alerts[0].name, "shop-dev-5xx")
        self.assertEqual(alerts[0].state, "ALARM")
        self.assertEqual(alerts[0].reason, "Threshold Crossed")
        self.assertEqual(alerts[0].updated_at, 1796724000000)

    def test_a_log_group_the_role_cannot_read_is_skipped(self):
        self.refused = {"/shop/jobs"}
        self.answers["logs filter-log-events"] = {
            "events": [{"timestamp": 10, "message": "a"}]
        }

        lines = self.observer().logs(ObserveQuery.bounded())

        self.assertEqual([line.message for line in lines], ["a"])

    def test_a_refused_alarm_is_left_out_and_the_others_read(self):
        resources = RESOURCES["StackResourceSummaries"] + [
            {"ResourceType": "AWS::CloudWatch::Alarm", "PhysicalResourceId": "mine"}
        ]
        self.answers["cloudformation list-stack-resources"] = {
            "StackResourceSummaries": resources
        }
        self.answers["cloudwatch describe-alarms"] = {
            "MetricAlarms": [{"AlarmName": "mine", "StateValue": "OK"}]
        }
        self.refused = {"shop-dev-5xx"}

        alerts = self.observer().alerts(ObserveQuery.bounded())

        self.assertEqual([a.name for a in alerts], ["mine"])
        self.assertEqual(len(self.call("cloudwatch describe-alarms")), 3)

    def test_a_stack_without_alarms_asks_nothing(self):
        self.answers["cloudformation list-stack-resources"] = {
            "StackResourceSummaries": RESOURCES["StackResourceSummaries"][:1]
        }

        self.assertEqual(self.observer().alerts(ObserveQuery.bounded()), [])
        self.assertEqual(self.call("cloudwatch describe-alarms"), [])

    def test_traces_are_the_functions_within_six_hours(self):
        self.answers["xray get-trace-summaries"] = {
            "TraceSummaries": [
                {
                    "Id": "1-67890abc-0123456789abcdef01234567",
                    "Duration": 0.25,
                    "HasFault": True,
                    "Http": {"HttpMethod": "GET", "HttpURL": "https://x/health"},
                    "ServiceIds": [{"Name": "shop-dev-api"}],
                },
                {
                    "Id": "1-67890abd-0123456789abcdef01234567",
                    "ServiceIds": [{"Name": "another-app-api"}],
                },
            ]
        }

        traces = self.observer().traces(
            ObserveQuery.bounded(since_minutes=1440, filter="responsetime > 1")
        )
        call = self.call("xray get-trace-summaries")[0]
        start = int(call[call.index("--start-time") + 1])
        end = int(call[call.index("--end-time") + 1])

        self.assertEqual(end - start, 6 * 60 * 60)
        self.assertEqual(
            call[call.index("--filter-expression") + 1],
            '(service("shop-dev-api")) AND (responsetime > 1)',
        )
        self.assertEqual(len(traces), 1)
        self.assertEqual(traces[0].name, "GET https://x/health")
        self.assertEqual(traces[0].status, "fault")
        self.assertEqual(traces[0].duration_ms, 250)
        self.assertEqual(traces[0].started_at, 0x67890ABC * 1000)

    def test_a_stack_without_functions_has_no_traces(self):
        self.answers["cloudformation list-stack-resources"] = {}
        driver = CloudWatchObserver(mock.Mock(region="us-east-1"), Access(None))
        driver.spec.stack = "shop-dev"

        self.assertEqual(driver.traces(ObserveQuery.bounded()), [])
        self.assertEqual(self.call("xray get-trace-summaries"), [])


class TimestampTest(unittest.TestCase):
    def test_epoch_seconds_and_iso_become_milliseconds(self):
        self.assertEqual(epoch_ms(1.5), 1500)
        self.assertEqual(epoch_ms("1970-01-01T00:00:02+00:00"), 2000)
        self.assertIsNone(epoch_ms("not a time"))
        self.assertIsNone(epoch_ms(None))

    def test_start_time_wins_over_the_trace_id(self):
        self.assertEqual(started_of({"StartTime": 3, "Id": "1-00000001-x"}), 3000)
        self.assertEqual(started_of({"Id": "broken"}), 0)


if __name__ == "__main__":
    unittest.main()
