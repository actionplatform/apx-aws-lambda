"""The strategy operations drive `aws lambda` and `aws cloudwatch`; here the alias is a small stateful fake."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from action_platform.core.context import Context
from action_platform.core.rollout.operations import OperationContext
from action_platform.core.rollout.support import support
from action_platform.runtime.logging import capture
from action_platform.testing.operations import contract_problems

from apx_aws_lambda import health, shell
from apx_aws_lambda.checks import AliasCheck, RuntimeCheck
from apx_aws_lambda.lambda_ import LambdaTarget

SAMCONFIG = """version = 0.1
[default.deploy.parameters]
stack_name = "shop-dev"
region = "us-east-1"
"""


TEMPLATE = """Resources:
  ApiFunction:
    Type: AWS::Serverless::Function
    Properties:
      AutoPublishAlias: live
"""
OLD_TEMPLATE = """Resources:
  ApiFunction:
    Type: AWS::Serverless::Function
    Properties:
      Handler: run.sh
"""


class OperationsTest(unittest.TestCase):
    def setUp(self):
        for patcher in (
            mock.patch.object(health, "get", lambda url: 200),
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
        (self.root / "template.yaml").write_text(TEMPLATE)
        self.calls: list[list[str]] = []
        self.versions = ["1", "2", "3"]
        self.alias: dict | None = {"version": "1", "weights": {}}
        self.published = "2"
        self.metrics = {"Errors": 0, "Throttles": 0, "Invocations": 40}

    def fake_run(self, args, cwd=None, env=None):
        self.calls.append([Path(args[0]).name, *args[1:]])
        key = " ".join(args[1:3])

        if args[0].endswith("sam") and args[1] == "deploy":
            self.alias = {"version": self.published, "weights": {}}

        if key == "lambda get-alias":
            if self.alias is None:
                raise shell.DeployError("ResourceNotFoundException")

            row = {"FunctionVersion": self.alias["version"]}

            if self.alias["weights"]:
                row["RoutingConfig"] = {
                    "AdditionalVersionWeights": self.alias["weights"]
                }

            return json.dumps(row)

        if key == "lambda update-alias":
            version = args[args.index("--function-version") + 1]
            routing = json.loads(args[args.index("--routing-config") + 1])

            if version in routing["AdditionalVersionWeights"]:
                raise shell.DeployError(
                    "/usr/local/bin/aws lambda failed: An error occurred "
                    "(InvalidParameterValueException) when calling the UpdateAlias "
                    f"operation: Invalid function version {version}. Function version "
                    f"{version} is already included in routing configuration."
                )
            self.alias = {
                "version": version,
                "weights": routing["AdditionalVersionWeights"],
            }

            return "{}"

        if key == "lambda list-versions-by-function":
            return json.dumps(
                {
                    "Versions": [
                        {"Version": "$LATEST"},
                        *({"Version": v} for v in self.versions),
                    ]
                }
            )

        if key == "lambda delete-function":
            self.versions.remove(args[args.index("--qualifier") + 1])

            return "{}"

        if key == "cloudwatch get-metric-statistics":
            name = args[args.index("--metric-name") + 1]

            return json.dumps({"Datapoints": [{"Sum": self.metrics[name]}]})

        if key == "cloudformation describe-stacks":
            return json.dumps(
                {
                    "Stacks": [
                        {
                            "StackStatus": "UPDATE_COMPLETE",
                            "Outputs": [
                                {"OutputKey": "ApiUrl", "OutputValue": "https://x"}
                            ],
                        }
                    ]
                }
            )

        return "{}"

    def ops(self, **options):
        return LambdaTarget(**options).operations()

    def ctx(self, **fields):
        return OperationContext(
            app="acme/shop/orders",
            tag="v1.2.0",
            version="1.2.0",
            scope="dev",
            strategy="canary",
            deploy=Context(repo_root=self.root, stage="dev", next_version="1.2.0"),
            **fields,
        )

    def test_it_follows_the_operations_contract(self):
        self.assertEqual(contract_problems(self.ops(), self.ctx()), [])

    def test_every_strategy_but_shadow_is_supported(self):
        target = LambdaTarget()
        found = {
            s: support(target, s).supported
            for s in ("recreate", "rolling", "blue_green", "canary", "shadow")
        }

        self.assertEqual(
            found,
            {
                "recreate": True,
                "rolling": True,
                "blue_green": True,
                "canary": True,
                "shadow": False,
            },
        )
        self.assertIn("mirror", support(target, "shadow").reason)
        self.assertIn("unsupported", self.ops().mirror(self.ctx()).detail)

    def test_deploy_new_at_zero_publishes_a_version_and_keeps_the_old_one_serving(self):
        result = self.ops().deploy_new(self.ctx(params={"weight": 0}))

        self.assertTrue(result.ok)
        self.assertEqual(self.alias, {"version": "1", "weights": {"2": 0.0}})
        self.assertEqual(result.external_ref, "2")
        self.assertEqual(result.data["previous_version"], "1")
        self.assertIn(["sam", "deploy"], [c[:2] for c in self.calls])

    def test_deploy_new_at_full_weight_leaves_the_alias_on_the_new_version(self):
        result = self.ops().deploy_new(self.ctx(params={"weight": 100}))

        self.assertTrue(result.ok)
        self.assertEqual(self.alias, {"version": "2", "weights": {}})

    def test_a_failed_deploy_puts_the_old_version_back(self):
        with (
            mock.patch.object(health, "get", lambda url: 500),
            mock.patch.object(health, "ATTEMPTS", 1),
        ):
            result = self.ops().deploy_new(self.ctx(params={"weight": 0}))

        self.assertFalse(result.ok)
        self.assertEqual(self.alias["version"], "1")

    def test_shift_sets_the_routing_weight_of_the_new_version(self):
        self.alias = {"version": "1", "weights": {"2": 0.0}}
        result = self.ops().shift(self.ctx(params={"weight": 25}))

        self.assertTrue(result.ok)
        self.assertEqual(self.alias, {"version": "1", "weights": {"2": 0.25}})

    def test_shift_to_one_hundred_points_the_alias_at_the_new_version(self):
        self.alias = {"version": "1", "weights": {"2": 0.5}}
        self.ops().shift(self.ctx(params={"weight": 100}))

        self.assertEqual(self.alias, {"version": "2", "weights": {}})

    def test_replace_moves_the_share_up_to_the_batch(self):
        self.alias = {"version": "1", "weights": {"2": 0.0}}
        self.ops().replace(self.ctx(params={"batch_percent": 40, "upto": 40}))

        self.assertEqual(self.alias["weights"], {"2": 0.4})

    def test_retire_old_clears_the_routing_and_keeps_every_version_by_default(self):
        self.alias = {"version": "2", "weights": {"3": 0.1}}
        self.ops().retire_old(self.ctx(data={"new_version": "2"}))

        self.assertEqual(self.alias, {"version": "2", "weights": {}})
        self.assertEqual(self.versions, ["1", "2", "3"])

    def test_retire_old_deletes_the_oldest_versions_past_the_retention(self):
        self.versions = ["1", "2", "3", "4"]
        self.alias = {"version": "4", "weights": {}}
        result = self.ops(retain_versions=2).retire_old(self.ctx())

        self.assertTrue(result.ok)
        self.assertEqual(self.versions, ["3", "4"])
        self.assertEqual(result.data["deleted_versions"], ["1", "2"])

    def test_rollback_points_the_alias_back_to_the_serving_version(self):
        self.alias = {"version": "1", "weights": {"2": 0.5}}
        result = self.ops().rollback(self.ctx())

        self.assertTrue(result.ok)
        self.assertEqual(self.alias, {"version": "1", "weights": {}})

    def test_rollback_after_a_full_shift_goes_to_the_previous_version(self):
        self.alias = {"version": "3", "weights": {}}
        self.ops().rollback(self.ctx())

        self.assertEqual(self.alias, {"version": "2", "weights": {}})

    def test_rollback_with_nothing_earlier_says_so(self):
        self.versions = ["1"]
        self.alias = {"version": "1", "weights": {}}

        self.assertFalse(self.ops().rollback(self.ctx()).ok)

    def blue_green(self, **options):
        ops = self.ops(**options)
        data: dict = {}
        results = []

        for name, params in (
            ("deploy_new", {"weight": 0}),
            ("health", {}),
            ("shift", {"weight": 10}),
            ("shift", {"weight": 100}),
            ("retire_old", {}),
        ):
            result = getattr(ops, name)(self.ctx(params=params, data=dict(data)))
            results.append(result)
            data.update(result.data)

        return results, data

    def test_a_first_deploy_finishes_blue_green_on_its_only_version(self):
        self.alias = None
        self.published = "1"
        self.versions = ["1"]
        results, data = self.blue_green()

        self.assertEqual(
            [r.ok for r in results], [True] * 5, [r.detail for r in results]
        )
        self.assertTrue(data["unchanged"])
        self.assertTrue(results[0].data["first_deploy"])
        self.assertEqual(
            results[0].data["traffic"],
            {
                "current_version": None,
                "new_version": "1",
                "current_percent": 0,
                "new_percent": 100,
            },
        )
        self.assertIn("nothing to shift", results[2].detail)
        self.assertEqual(self.alias, {"version": "1", "weights": {}})

    def test_a_redeploy_of_the_same_code_shifts_nothing(self):
        self.published = "1"
        results, data = self.blue_green()

        self.assertEqual(
            [r.ok for r in results], [True] * 5, [r.detail for r in results]
        )
        self.assertNotIn("previous_version", data)
        self.assertNotIn("first_deploy", data)
        self.assertEqual(self.alias, {"version": "1", "weights": {}})
        routed = [c for c in self.calls if c[1:3] == ["lambda", "update-alias"]]
        self.assertTrue(
            all('"1"' not in c[c.index("--routing-config") + 1] for c in routed)
        )

    def test_a_new_version_goes_blue_green_to_full_traffic(self):
        results, data = self.blue_green()

        self.assertEqual([r.ok for r in results], [True] * 5)
        self.assertEqual(data["previous_version"], "1")
        self.assertNotIn("first_deploy", data)
        self.assertEqual(self.alias, {"version": "2", "weights": {}})

    def test_shift_never_routes_the_alias_to_its_own_version(self):
        result = self.ops().shift(
            self.ctx(
                params={"weight": 10},
                data={"new_version": "1", "previous_version": "1"},
            )
        )

        self.assertTrue(result.ok, result.detail)
        self.assertEqual(self.alias, {"version": "1", "weights": {}})

    def test_the_alias_drops_a_weight_on_its_primary_version(self):
        self.ops().deploy_new(self.ctx(params={"weight": 100}))
        target = LambdaTarget()
        spec = target.spec(self.ctx().deploy)
        parts = target.parts(
            spec, target.credentials(self.ctx().deploy, spec).access(spec)
        )
        parts.alias.point("2", {"2": 0.1})

        self.assertEqual(self.alias, {"version": "2", "weights": {}})

    def test_rolling_back_a_deploy_that_changed_nothing_keeps_the_live_version(self):
        self.alias = {"version": "2", "weights": {}}
        result = self.ops().rollback(
            self.ctx(data={"new_version": "2", "unchanged": True})
        )

        self.assertTrue(result.ok)
        self.assertEqual(self.alias, {"version": "2", "weights": {}})
        self.assertIn("stays live", result.detail)

    def test_a_shift_reports_the_split_the_alias_serves(self):
        self.alias = {"version": "1", "weights": {"2": 0.0}}
        result = self.ops().shift(
            self.ctx(params={"weight": 10}, data={"new_version": "2"})
        )

        self.assertEqual(
            result.data["traffic"],
            {
                "current_version": "1",
                "new_version": "2",
                "current_percent": 90,
                "new_percent": 10,
            },
        )

    def test_the_last_shift_reports_the_new_version_at_full_traffic(self):
        self.alias = {"version": "1", "weights": {"2": 0.5}}
        result = self.ops().shift(
            self.ctx(
                params={"weight": 100},
                data={"new_version": "2", "previous_version": "1"},
            )
        )

        self.assertEqual(
            result.data["traffic"],
            {
                "current_version": "1",
                "new_version": "2",
                "current_percent": 0,
                "new_percent": 100,
            },
        )

    def test_a_rollback_reports_the_traffic_back_on_the_old_version(self):
        self.alias = {"version": "1", "weights": {"2": 0.5}}
        result = self.ops().rollback(self.ctx(data={"new_version": "2"}))

        self.assertEqual(
            result.data["traffic"],
            {
                "current_version": "1",
                "new_version": "2",
                "current_percent": 100,
                "new_percent": 0,
            },
        )

    def test_a_deploy_new_at_zero_reports_the_old_version_serving_all(self):
        result = self.ops().deploy_new(self.ctx(params={"weight": 0}))

        self.assertEqual(
            (
                result.data["traffic"]["current_percent"],
                result.data["traffic"]["new_percent"],
            ),
            (100, 0),
        )

    def test_health_reports_no_split(self):
        self.alias = {"version": "1", "weights": {"2": 0.1}}

        self.assertNotIn("traffic", self.ops().health(self.ctx()).data)

    def test_health_passes_a_version_without_errors_or_throttles(self):
        self.alias = {"version": "1", "weights": {"2": 0.1}}
        result = self.ops().health(self.ctx())

        self.assertTrue(result.ok)
        self.assertEqual(result.data["version"], "2")
        metric = next(
            c for c in self.calls if c[1:3] == ["cloudwatch", "get-metric-statistics"]
        )
        self.assertIn("Name=Resource,Value=shop-dev-api:2", metric)

    def test_health_fails_on_errors_past_the_threshold(self):
        self.alias = {"version": "1", "weights": {"2": 0.1}}
        self.metrics["Errors"] = 3
        result = self.ops(max_errors=2).health(self.ctx())

        self.assertFalse(result.ok)
        self.assertIn("3 errors (max 2)", result.detail)

    def test_health_fails_on_throttles(self):
        self.alias = {"version": "1", "weights": {"2": 0.1}}
        self.metrics["Throttles"] = 1

        self.assertIn("1 throttles", self.ops().health(self.ctx()).detail)

    def test_health_fails_when_the_health_url_does_not_answer(self):
        self.alias = {"version": "2", "weights": {}}

        with (
            mock.patch.object(health, "get", lambda url: 503),
            mock.patch.object(health, "ATTEMPTS", 1),
        ):
            result = self.ops().health(self.ctx())

        self.assertFalse(result.ok)
        self.assertIn("https://x/health", result.detail)

    def test_status_reports_the_alias_version_and_weights(self):
        self.alias = {"version": "1", "weights": {"2": 0.25}}
        result = self.ops().status(self.ctx())

        self.assertTrue(result.ok)
        self.assertEqual(
            result.data,
            {
                "version": "1",
                "weights": {"2": 0.25},
                "traffic": {
                    "current_version": "1",
                    "new_version": "2",
                    "current_percent": 75,
                    "new_percent": 25,
                },
            },
        )
        self.assertIn("2 25%", result.detail)

    def test_a_function_without_the_live_alias_yet_says_the_deploy_creates_it(self):
        self.alias = None
        result = self.ops().status(self.ctx())

        self.assertFalse(result.ok)
        self.assertIn("SAM creates it on the first deploy", result.detail)

    def rolling(self, batch=25):
        ops = self.ops()
        data: dict = {}
        results = []
        upto = 0

        while upto < 100:
            upto = min(100, upto + batch)
            result = ops.replace(
                self.ctx(
                    params={"batch_percent": batch, "upto": upto},
                    data=dict(data),
                    external_ref=data.get("new_version"),
                )
            )
            results.append(result)
            data.update(result.data)

        return results

    def test_rolling_publishes_the_release_on_its_first_batch(self):
        results = self.rolling()

        self.assertEqual(
            [r.ok for r in results], [True] * 4, [r.detail for r in results]
        )
        self.assertIn("2 published at 25% beside 1", results[0].detail)
        self.assertEqual(
            [["sam", "deploy"]],
            [c[:2] for c in self.calls if c[:2] == ["sam", "deploy"]],
        )
        self.assertEqual(self.alias, {"version": "2", "weights": {}})

    def test_rolling_moves_the_weight_batch_by_batch(self):
        ops = self.ops()
        first = ops.replace(self.ctx(params={"batch_percent": 25, "upto": 25}))
        self.assertEqual(self.alias, {"version": "1", "weights": {"2": 0.25}})

        ops.replace(self.ctx(params={"batch_percent": 25, "upto": 50}, data=first.data))
        self.assertEqual(self.alias, {"version": "1", "weights": {"2": 0.5}})

    def test_a_template_without_the_alias_says_which_line_is_missing(self):
        (self.root / "template.yaml").write_text(OLD_TEMPLATE)
        self.alias = None

        for result in (
            self.ops().replace(self.ctx(params={"batch_percent": 25, "upto": 25})),
            self.ops().deploy_new(self.ctx(params={"weight": 0})),
            self.ops().shift(self.ctx(params={"weight": 10})),
        ):
            self.assertFalse(result.ok)
            self.assertIn(
                "`AutoPublishAlias: live` under its Properties", result.detail
            )
            self.assertIn("update the aws/lambda overlay", result.detail)

        self.assertNotIn(["sam", "deploy"], [c[:2] for c in self.calls])

    def test_a_template_without_the_alias_still_deploys_at_full_weight(self):
        (self.root / "template.yaml").write_text(OLD_TEMPLATE)
        self.alias = None
        result = self.ops().deploy_new(self.ctx(params={"weight": 100}))

        self.assertTrue(result.ok, result.detail)
        self.assertIn("$LATEST serves", result.detail)

    def test_readiness_warns_when_the_template_has_no_alias(self):
        (self.root / "template.yaml").write_text(OLD_TEMPLATE)
        target = LambdaTarget()
        found = AliasCheck().run(target.spec(self.ctx().deploy))

        self.assertFalse(found.ok)
        self.assertEqual(found.severity, "warning")
        self.assertFalse(found.blocking)
        self.assertIn("AutoPublishAlias: live", found.fix)

    def test_recreate_on_a_template_without_the_alias_retires_nothing(self):
        (self.root / "template.yaml").write_text(OLD_TEMPLATE)
        self.alias = None
        ops = self.ops()

        self.assertTrue(ops.deploy_new(self.ctx(params={"weight": 100})).ok)
        self.assertTrue(ops.retire_old(self.ctx()).ok)

    def test_the_step_log_masks_a_web_identity_token(self):
        lines: list[str] = []

        with capture(lines.append):
            shell.aws(
                "sts",
                "assume-role-with-web-identity",
                "--web-identity-token",
                "eyJsecret",
                "--role-arn",
                "arn:aws:iam::1:role/x",
            )

        self.assertNotIn("eyJsecret", "\n".join(lines))
        self.assertIn(
            "--web-identity-token *** --role-arn arn:aws:iam::1:role/x", lines[0]
        )

    def test_readiness_passes_a_template_with_the_alias(self):
        target = LambdaTarget()

        self.assertTrue(AliasCheck().run(target.spec(self.ctx().deploy)).ok)

    def test_the_step_log_carries_the_commands_and_the_alias_moves(self):
        lines: list[str] = []
        self.alias = {"version": "1", "weights": {"2": 0.0}}

        with capture(lines.append):
            self.ops().shift(self.ctx(params={"weight": 25}))

        text = "\n".join(lines)
        self.assertIn("$ aws lambda get-alias", text)
        self.assertIn("$ aws lambda update-alias", text)
        self.assertIn("live → version 1, 2 at 25%", text)
        self.assertIn("ok: 2 serves 25%, 1 75%", text)

    def test_the_overlay_publishes_the_live_alias(self):
        template = next(
            Path(__file__).parent.parent.glob(
                "apx_aws_lambda/overlays/cloud/aws/lambda/*/template.yaml"
            )
        )

        self.assertIn("AutoPublishAlias: live", template.read_text())

    def test_the_connect_stack_may_read_function_metrics(self):
        template = Path(__file__).parent.parent / "apx_aws_lambda/connect/template.yaml"

        self.assertIn("cloudwatch:GetMetricStatistics", template.read_text())

    def runtime_check(self, runtime: str, files: dict[str, str]):
        (self.root / "template.yaml").write_text(
            f"{TEMPLATE}      Runtime: {runtime}\n"
        )

        for name, text in files.items():
            (self.root / name).write_text(text)

        return RuntimeCheck().run(LambdaTarget().spec(self.ctx().deploy))

    def test_readiness_refuses_a_ruby_newer_than_the_runtime(self):
        found = self.runtime_check(
            "ruby3.3", {"Gemfile": 'source "x"\nruby ">= 4.0"\n'}
        )

        self.assertFalse(found.ok)
        self.assertTrue(found.blocking)
        self.assertEqual(found.id, "runtime.ruby")
        self.assertIn("needs Ruby 4.0", found.detail)
        self.assertIn("ruby3.3", found.detail)
        self.assertIn("docker", found.fix)

    def test_with_a_runtime_setting_the_template_must_run_it(self):
        drift = self.runtime_check(
            "python3.14", {"platform.toml": '[project]\nruntime = "python3.12"\n'}
        )
        same = self.runtime_check(
            "python3.12", {"platform.toml": '[project]\nruntime = "python3.12"\n'}
        )

        self.assertEqual(drift.id, "runtime.template")
        self.assertTrue(drift.blocking)
        self.assertIn("python3.14", drift.detail)
        self.assertIn("Settings › Runtime", drift.fix)
        self.assertTrue(same.ok)

    def test_readiness_refuses_a_ruby_version_file_newer_than_the_runtime(self):
        self.assertFalse(self.runtime_check("ruby3.3", {".ruby-version": "3.4.1\n"}).ok)

    def test_readiness_passes_a_ruby_the_runtime_covers(self):
        self.assertTrue(
            self.runtime_check("ruby3.3", {"Gemfile": 'ruby ">= 3.3"\n'}).ok
        )
        self.assertTrue(
            self.runtime_check(
                "ruby3.4", {"Gemfile": 'ruby ">= 3.3"\n', ".ruby-version": "3.3\n"}
            ).ok
        )

    def test_readiness_refuses_a_python_newer_than_the_runtime(self):
        found = self.runtime_check("python3.12", {".python-version": "3.14\n"})

        self.assertFalse(found.ok)
        self.assertEqual(found.id, "runtime.python")
        self.assertIn("needs Python 3.14", found.detail)
        self.assertIn("python3.12", found.detail)
        self.assertIn("to 3.12", found.fix)

    def test_readiness_reads_python_from_pyproject(self):
        poetry = '[tool.poetry.dependencies]\npython = "^3.15"\n'
        pep621 = '[project]\nrequires-python = ">=3.13,<4"\n'

        self.assertFalse(
            self.runtime_check("python3.14", {"pyproject.toml": poetry}).ok
        )
        self.assertTrue(self.runtime_check("python3.14", {"pyproject.toml": pep621}).ok)

    def test_readiness_compares_node_by_major(self):
        self.assertTrue(self.runtime_check("nodejs26.x", {".nvmrc": "v26.3.1\n"}).ok)

        (self.root / ".nvmrc").unlink()
        engines = json.dumps({"engines": {"node": ">=27"}})
        found = self.runtime_check("nodejs26.x", {"package.json": engines})

        self.assertFalse(found.ok)
        self.assertEqual(found.id, "runtime.node")
        self.assertIn("needs Node 27", found.detail)

    def test_readiness_reads_the_java_toolchain(self):
        pom = "<project><properties><java.version>25</java.version></properties></project>"
        gradle = "java { toolchain { languageVersion = JavaLanguageVersion.of(21) } }"

        self.assertFalse(self.runtime_check("java21", {"pom.xml": pom}).ok)
        self.assertTrue(self.runtime_check("java25", {"build.gradle.kts": gradle}).ok)

    def test_readiness_checks_dotnet_against_the_sdk(self):
        toml = '[project]\nlanguage = "csharp"\n'
        newer = json.dumps({"sdk": {"version": "11.0.100"}})
        props = "<Project><PropertyGroup><TargetFramework>net10.0</TargetFramework></PropertyGroup></Project>"

        found = self.runtime_check(
            "provided.al2023", {"platform.toml": toml, "global.json": newer}
        )
        self.assertFalse(found.ok)
        self.assertEqual(found.id, "runtime.dotnet")
        self.assertIn("needs .NET 11.0", found.detail)

        (self.root / "global.json").unlink()
        self.assertTrue(
            self.runtime_check("provided.al2023", {"Directory.Build.props": props}).ok
        )

    def test_readiness_passes_an_app_that_declares_no_version(self):
        self.assertTrue(self.runtime_check("python3.14", {}).ok)

    def test_the_runtime_check_skips_apps_no_runtime_covers(self):
        self.assertIsNone(
            self.runtime_check("provided.al2023", {"go.mod": "go 1.27\n"})
        )
