"""The target drives `aws` and `sam`; here both are fakes, so what is asserted is the sequence and the answers."""

import base64
import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from action_platform.core.context import Context
from action_platform.core.exception import DeployError
from action_platform.core.scaffold.catalog import Matrix, with_plugin_clouds
from action_platform.plugins import Loaded, Plugins, PluginState, registry

from apx_aws_lambda import AwsLambdaPlugin, health, shell
from apx_aws_lambda import checks as checks_module
from apx_aws_lambda.lambda_ import LambdaTarget
from apx_aws_lambda.spec import PARAMETERS


def token(prefix: str) -> str:
    body = {
        "https://aws.amazon.com/tags": {
            "principal_tags": {"action-platform:prefix": [prefix]}
        }
    }
    encoded = base64.urlsafe_b64encode(json.dumps(body).encode()).decode().rstrip("=")

    return f"e30.{encoded}.sig"


SAMCONFIG = """version = 0.1
[default.deploy.parameters]
stack_name = "shop-dev"
region = "us-east-1"
[prod.deploy.parameters]
stack_name = "shop-prod"
region = "us-east-1"
"""


class LambdaTargetTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(health, "get", lambda url: 200)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "samconfig.toml").write_text(SAMCONFIG)
        (self.root / "template.yaml").write_text("Resources: {}\n")
        self.calls: list[list[str]] = []
        self.addCleanup(self.tmp.cleanup)

    def fake(self, answers: dict[str, dict] | None = None):
        answers = answers or {}

        def run(args, cwd=None, env=None):
            self.calls.append([Path(args[0]).name, *args[1:]])
            key = " ".join(args[1:3])

            return json.dumps(answers.get(key, {}))

        return mock.patch.multiple(
            shell, run=run, require=lambda tool, hint: [f"/usr/bin/{tool}"]
        )

    def ctx(self, stage="dev"):
        return Context(
            repo_root=self.root, branch="develop", next_version="1.2.0", stage=stage
        )

    def test_preflight_validates_and_deploy_builds_then_deploys_the_stage(self):
        target = LambdaTarget()

        with self.fake(
            {
                "cloudformation describe-stacks": {
                    "Stacks": [
                        {
                            "StackStatus": "UPDATE_COMPLETE",
                            "Outputs": [
                                {"OutputKey": "ApiUrl", "OutputValue": "https://x"}
                            ],
                        }
                    ]
                }
            }
        ):
            target.preflight(self.ctx())
            result = target.deploy(self.ctx("prod"))

        self.assertIn(["sam", "validate", "--lint"], self.calls)
        self.assertIn(["sam", "build"], self.calls)
        self.assertIn(
            [
                "sam",
                "deploy",
                "--no-confirm-changeset",
                "--no-fail-on-empty-changeset",
                "--stack-name",
                "shop-prod",
                "--config-env",
                "prod",
                "--parameter-overrides",
                "Stage=prod",
            ],
            self.calls,
        )
        self.assertTrue(result.ok)
        self.assertEqual(result.url, "https://x")
        self.assertEqual(result.version, "1.2.0")

    def test_a_scope_mapped_under_deploy_scopes_picks_its_environment_and_stage(self):
        target = LambdaTarget(
            scopes={"prod-lambda": {"config_env": "prod", "stage": "prod"}}
        )

        spec = target.spec(self.ctx("prod-lambda"))

        self.assertEqual(spec.config_env, "prod")
        self.assertEqual(spec.stack, "shop-prod")
        self.assertIn("Stage=prod", spec.overrides[1])

    def test_a_scope_without_a_mapping_keeps_the_default_environment_and_stage(self):
        target = LambdaTarget(scopes={"prod-lambda": {"config_env": "prod"}})

        other = target.spec(self.ctx("dev"))
        partial = target.spec(self.ctx("prod-lambda"))

        self.assertEqual(other.config_env, "default")
        self.assertEqual(other.overrides[1], "Stage=dev")
        self.assertEqual(partial.overrides[1], "Stage=prod-lambda")

    def test_a_stack_left_in_rollback_complete_is_deleted_before_the_deploy(self):
        target = LambdaTarget()
        statuses = iter(["ROLLBACK_COMPLETE", "UPDATE_COMPLETE"])

        def run(args, cwd=None, env=None):
            self.calls.append([Path(args[0]).name, *args[1:]])
            key = " ".join(args[1:3])

            if key == "cloudformation describe-stacks":
                return json.dumps(
                    {
                        "Stacks": [
                            {
                                "StackStatus": next(statuses, "UPDATE_COMPLETE"),
                                "Outputs": [
                                    {"OutputKey": "ApiUrl", "OutputValue": "https://x"}
                                ],
                            }
                        ]
                    }
                )

            return "{}"

        with mock.patch.multiple(
            shell, run=run, require=lambda tool, hint: [f"/usr/bin/{tool}"]
        ):
            result = target.deploy(self.ctx("dev"))

        names = [c[:3] for c in self.calls]
        self.assertIn(["aws", "cloudformation", "delete-stack"], names)
        self.assertIn(["aws", "cloudformation", "wait"], names)
        self.assertLess(
            names.index(["aws", "cloudformation", "delete-stack"]),
            names.index(["sam", "deploy", "--no-confirm-changeset"]),
        )
        self.assertTrue(result.ok)

    def test_a_stack_left_in_rollback_failed_is_deleted_before_the_deploy(self):
        target = LambdaTarget()
        statuses = iter(["ROLLBACK_FAILED", "UPDATE_COMPLETE"])

        def run(args, cwd=None, env=None):
            self.calls.append([Path(args[0]).name, *args[1:]])

            if " ".join(args[1:3]) == "cloudformation describe-stacks":
                return json.dumps(
                    {
                        "Stacks": [
                            {
                                "StackStatus": next(statuses, "UPDATE_COMPLETE"),
                                "Outputs": [],
                            }
                        ]
                    }
                )

            return "{}"

        with mock.patch.multiple(
            shell, run=run, require=lambda tool, hint: [f"/usr/bin/{tool}"]
        ):
            target.deploy(self.ctx("dev"))

        self.assertIn(
            ["aws", "cloudformation", "delete-stack"], [c[:3] for c in self.calls]
        )

    def test_a_failed_deploy_names_the_resource_and_its_reason(self):
        events = {
            "StackEvents": [
                {
                    "LogicalResourceId": "shop-dev",
                    "ResourceType": "AWS::CloudFormation::Stack",
                    "ResourceStatus": "ROLLBACK_FAILED",
                    "ResourceStatusReason": "The following resource(s) failed to delete: [ApiFunctionRole].",
                },
                {
                    "LogicalResourceId": "ApiFunctionRole",
                    "ResourceType": "AWS::IAM::Role",
                    "ResourceStatus": "CREATE_FAILED",
                    "ResourceStatusReason": "not authorized to perform: iam:CreateRole",
                },
                {
                    "LogicalResourceId": "shop-dev",
                    "ResourceType": "AWS::CloudFormation::Stack",
                    "ResourceStatus": "CREATE_IN_PROGRESS",
                },
                {
                    "LogicalResourceId": "Old",
                    "ResourceType": "AWS::IAM::Role",
                    "ResourceStatus": "CREATE_FAILED",
                    "ResourceStatusReason": "an earlier operation",
                },
            ]
        }

        def run(args, cwd=None, env=None):
            self.calls.append([Path(args[0]).name, *args[1:]])

            if args[1:3] == ["deploy", "--no-confirm-changeset"]:
                raise DeployError(
                    "sam deploy failed: Waiter StackCreateComplete failed"
                )

            if " ".join(args[1:3]) == "cloudformation describe-stack-events":
                return json.dumps(events)

            return "{}"

        with mock.patch.multiple(
            shell, run=run, require=lambda tool, hint: [f"/usr/bin/{tool}"]
        ):
            result = LambdaTarget().deploy(self.ctx("dev"))

        self.assertFalse(result.ok)
        self.assertEqual(
            result.error,
            "ApiFunctionRole CREATE_FAILED: not authorized to perform: iam:CreateRole",
        )

    def test_a_function_that_never_answers_fails_the_deploy(self):
        stacks = {
            "cloudformation describe-stacks": {
                "Stacks": [
                    {
                        "StackStatus": "UPDATE_COMPLETE",
                        "Outputs": [
                            {"OutputKey": "ApiUrl", "OutputValue": "https://x"}
                        ],
                    }
                ]
            }
        }

        with (
            self.fake(stacks),
            mock.patch.object(health, "get", lambda url: 502),
            mock.patch.object(health, "PAUSE", 0),
        ):
            result = LambdaTarget().deploy(self.ctx("dev"))
            skipped = LambdaTarget(health="").deploy(self.ctx("dev"))

        self.assertFalse(result.ok)
        self.assertIn("https://x/health answered 502", result.error)
        self.assertTrue(skipped.ok)

    def test_a_healthy_stack_is_left_alone(self):
        target = LambdaTarget()

        with self.fake(
            {
                "cloudformation describe-stacks": {
                    "Stacks": [{"StackStatus": "UPDATE_COMPLETE", "Outputs": []}]
                }
            }
        ):
            target.deploy(self.ctx("dev"))

        self.assertNotIn(
            ["aws", "cloudformation", "delete-stack"], [c[:3] for c in self.calls]
        )

    def test_readiness_reports_credentials_state_permissions_and_template(self):
        (self.root / "template.yaml").write_text(
            "Resources:\n  Fn:\n    Properties:\n      Layers:\n"
            "        - !Sub arn:aws:lambda:${AWS::Region}:753240598075:layer:LambdaAdapterLayerArm64:25\n"
        )
        target = LambdaTarget(region="us-east-1")
        simulated: list[list[str]] = []

        def run(args, cwd=None, env=None):
            self.calls.append([Path(args[0]).name, *args[1:]])
            key = " ".join(args[1:3])

            if key == "sts assume-role-with-web-identity":
                return json.dumps(
                    {
                        "Credentials": {
                            "AccessKeyId": "A",
                            "SecretAccessKey": "s",
                            "SessionToken": "t",
                        }
                    }
                )

            if key == "sts get-caller-identity":
                return json.dumps(
                    {"Account": "1", "Arn": "arn:aws:sts::1:assumed-role/ap-deploy-x/p"}
                )

            if key == "cloudformation describe-stacks":
                return json.dumps({"Stacks": [{"StackStatus": "UPDATE_COMPLETE"}]})

            if key == "iam simulate-principal-policy":
                simulated.append(args)
                actions = args[
                    args.index("--action-names") + 1 : args.index("--resource-arns")
                ]
                resources = args[
                    args.index("--resource-arns") + 1 : args.index("--output")
                ]

                return json.dumps(
                    {
                        "EvaluationResults": [
                            {
                                "EvalActionName": a,
                                "EvalResourceName": r,
                                "EvalDecision": "implicitDeny"
                                if a == "lambda:GetLayerVersion"
                                else "allowed",
                            }
                            for a in actions
                            for r in resources
                        ]
                    }
                )

            return "{}"

        with mock.patch.multiple(
            shell, run=run, require=lambda tool, hint: [f"/usr/bin/{tool}"]
        ):
            ctx = self.ctx("prod")
            ctx.env.update(
                {
                    "AP_AWS_LAMBDA_ROLE_ARN": "arn:aws:iam::1:role/action-platform/ActionPlatformDeploy",
                    "AP_APP": "acme/x/y",
                }
            )
            ctx.identity = lambda aud: "jwt"
            checks = {c.id: c for c in target.readiness(ctx)}

        self.assertTrue(checks["aws.credentials"].ok)
        self.assertEqual(checks["stack.name"].detail, "ap-acme--y--prod")
        self.assertTrue(checks["stack.state"].ok)
        self.assertFalse(checks["aws.permissions"].ok)
        self.assertIn("lambda:GetLayerVersion", checks["aws.permissions"].detail)
        self.assertIn("LambdaAdapterLayerArm64:25", checks["aws.permissions"].detail)
        self.assertTrue(checks["template.valid"].ok)
        self.assertNotIn(["sam", "build"], [c[:2] for c in self.calls])

    def test_readiness_flags_a_stack_with_an_operation_in_progress(self):
        target = LambdaTarget(region="us-east-1")

        with self.fake(
            {
                "sts get-caller-identity": {
                    "Account": "1",
                    "Arn": "arn:aws:iam::1:user/me",
                },
                "cloudformation describe-stacks": {
                    "Stacks": [{"StackStatus": "UPDATE_IN_PROGRESS"}]
                },
            }
        ):
            checks = {c.id: c for c in target.readiness(self.ctx("dev"))}

        self.assertFalse(checks["stack.state"].ok)
        self.assertIn("UPDATE_IN_PROGRESS", checks["stack.state"].detail)
        self.assertNotIn("aws.permissions", checks)

    def test_readiness_without_credentials_stops_there(self):
        target = LambdaTarget(region="us-east-1")

        def run(args, cwd=None, env=None):
            if " ".join(args[1:3]) == "sts get-caller-identity":
                raise DeployError("aws sts failed: Unable to locate credentials")

            return "{}"

        with mock.patch.multiple(
            shell, run=run, require=lambda tool, hint: [f"/usr/bin/{tool}"]
        ):
            checks = target.readiness(self.ctx("dev"))

        self.assertEqual(checks[-1].id, "aws.credentials")
        self.assertFalse(checks[-1].ok)

    def test_readiness_of_an_observed_stack_without_credentials_checks_only_the_template(
        self,
    ):
        target = LambdaTarget(region="us-east-1")

        def run(args, cwd=None, env=None):
            self.calls.append([Path(args[0]).name, *args[1:]])

            if " ".join(args[1:3]) == "sts get-caller-identity":
                raise DeployError("aws sts failed: Unable to locate credentials")

            return "{}"

        ctx = self.ctx("dev")
        ctx.observed = True

        with mock.patch.multiple(
            shell, run=run, require=lambda tool, hint: [f"/usr/bin/{tool}"]
        ):
            checks = {c.id: c for c in target.readiness(ctx)}

        self.assertNotIn("aws.credentials", checks)
        self.assertNotIn("aws.permissions", checks)
        self.assertNotIn("stack.state", checks)
        self.assertTrue(checks["template.valid"].ok)
        self.assertNotIn(
            ["aws", "cloudformation", "describe-stacks"], [c[:3] for c in self.calls]
        )

    def test_readiness_of_an_observed_stack_reads_its_state_but_not_permissions(self):
        target = LambdaTarget(region="us-east-1")
        ctx = self.ctx("dev")
        ctx.observed = True

        with self.fake(
            {
                "sts get-caller-identity": {
                    "Account": "1",
                    "Arn": "arn:aws:sts::1:assumed-role/ap-deploy-x/p",
                },
                "cloudformation describe-stacks": {
                    "Stacks": [{"StackStatus": "UPDATE_ROLLBACK_FAILED"}]
                },
            }
        ):
            checks = {c.id: c for c in target.readiness(ctx)}

        self.assertNotIn("aws.credentials", checks)
        self.assertNotIn("aws.permissions", checks)
        self.assertFalse(checks["stack.state"].ok)
        self.assertTrue(checks["template.valid"].ok)
        self.assertNotIn(
            ["aws", "iam", "simulate-principal-policy"], [c[:3] for c in self.calls]
        )

    def test_diagnose_reads_the_stack(self):
        with self.fake(
            {
                "cloudformation describe-stacks": {
                    "Stacks": [{"StackStatus": "ROLLBACK_COMPLETE", "Outputs": []}]
                }
            }
        ):
            d = LambdaTarget().diagnose(self.ctx())

        self.assertFalse(d.ok)
        self.assertEqual(d.status, "ROLLBACK_COMPLETE")
        self.assertEqual(d.details["stack"], "shop-dev")
        self.assertEqual(d.details["domains"], "")
        self.assertEqual(d.details["resources"], "")

    def test_diagnose_names_the_resource_types_deleting_the_stack_removes(self):
        with self.fake(
            {
                "cloudformation describe-stacks": {
                    "Stacks": [{"StackStatus": "UPDATE_COMPLETE", "Outputs": []}]
                },
                "cloudformation describe-stack-resources": {
                    "StackResources": [
                        {"ResourceType": "AWS::Lambda::Function"},
                        {"ResourceType": "AWS::DynamoDB::Table"},
                        {"ResourceType": "AWS::Lambda::Function"},
                        {"ResourceType": "AWS::IAM::Role"},
                    ]
                },
            }
        ):
            d = LambdaTarget().diagnose(self.ctx())

        self.assertEqual(
            d.details["resources"],
            "AWS::DynamoDB::Table,AWS::IAM::Role,AWS::Lambda::Function",
        )

    def test_diagnose_names_the_custom_domains_the_stack_owns(self):
        with self.fake(
            {
                "cloudformation describe-stacks": {
                    "Stacks": [{"StackStatus": "UPDATE_COMPLETE", "Outputs": []}]
                },
                "cloudformation describe-stack-resources": {
                    "StackResources": [
                        {
                            "ResourceType": "AWS::ApiGatewayV2::DomainName",
                            "PhysicalResourceId": "api.example.com",
                        },
                        {
                            "ResourceType": "AWS::ApiGateway::DomainName",
                            "PhysicalResourceId": "rest.example.com",
                        },
                        {
                            "ResourceType": "AWS::ApiGatewayV2::ApiMapping",
                            "PhysicalResourceId": "m1",
                        },
                    ]
                },
            }
        ):
            d = LambdaTarget().diagnose(self.ctx())

        self.assertEqual(d.details["domains"], "api.example.com,rest.example.com")
        self.assertIn(
            [
                "aws",
                "cloudformation",
                "describe-stack-resources",
                "--stack-name",
                "shop-dev",
            ],
            [c[:5] for c in self.calls],
        )

    def test_a_missing_stack_reports_no_domains(self):
        def run(args, cwd=None, env=None):
            raise DeployError("Stack with id shop-dev does not exist")

        with mock.patch.multiple(
            shell, run=run, require=lambda tool, hint: [f"/usr/bin/{tool}"]
        ):
            d = LambdaTarget().diagnose(self.ctx())

        self.assertEqual(d.status, "missing")
        self.assertNotIn("domains", d.details)
        self.assertNotIn("resources", d.details)

    def test_without_the_overlay_it_says_so(self):
        (self.root / "samconfig.toml").unlink()

        with self.fake(), self.assertRaises(DeployError) as caught:
            LambdaTarget().preflight(self.ctx())

        self.assertIn("overlay", str(caught.exception))


class Remote:
    """The release as a code host answers it: nothing on disk."""

    def __init__(self, files: dict[str, str]) -> None:
        self.files = files

    def exists(self, path: str) -> bool:
        return path in self.files

    def read_text(self, path: str) -> str | None:
        return self.files.get(path)


class FilesTest(unittest.TestCase):
    def test_readiness_reads_the_release_through_ctx_files(self):
        ctx = Context(
            repo_root=Path("/nonexistent/release"), next_version="1.2.0", stage="dev"
        )
        ctx.files = Remote(
            {"samconfig.toml": SAMCONFIG, "template.yaml": "Resources: {}\n"}
        )
        validated: list[str] = []

        def run(args, cwd=None, env=None):
            if args[1:3] == ["validate", "--lint"]:
                validated.append((Path(cwd) / "template.yaml").read_text())

            if " ".join(args[1:3]) == "sts get-caller-identity":
                return json.dumps({"Account": "1", "Arn": "arn:aws:iam::1:user/u"})

            return "{}"

        with mock.patch.multiple(
            shell, run=run, require=lambda tool, hint: [f"/usr/bin/{tool}"]
        ):
            checks = {c.id: c for c in LambdaTarget(region="us-east-1").readiness(ctx)}

        self.assertTrue(checks["template.present"].ok)
        self.assertEqual(checks["stack.name"].detail, "shop-dev")
        self.assertTrue(checks["template.valid"].ok)
        self.assertEqual(validated, ["Resources: {}\n"])

    def test_a_release_without_template_yaml_stops_at_the_overlay(self):
        ctx = Context(repo_root=Path("/nonexistent/release"), stage="dev")
        ctx.files = Remote({"samconfig.toml": SAMCONFIG})

        with mock.patch.multiple(
            shell, run=lambda *a, **k: "{}", require=lambda tool, hint: [tool]
        ):
            checks = {c.id: c for c in LambdaTarget().readiness(ctx)}

        self.assertFalse(checks["template.present"].ok)


class UnsupportedTemplateTest(unittest.TestCase):
    REASON = "gRPC needs HTTP/2 on its own port; aws/lambda behind API Gateway HTTP API serves HTTP/1.1 only — use docker"

    def release(self, template: str) -> Context:
        ctx = Context(repo_root=Path("/nonexistent/release"), stage="dev")
        ctx.files = Remote(
            {
                "samconfig.toml": SAMCONFIG,
                "template.yaml": "Resources: {}\n",
                "platform.toml": f'[project]\ntype = "web"\nstack = "go"\ntemplate = "{template}"\n',
            }
        )

        return ctx

    def test_readiness_stops_at_a_template_the_overlay_excludes(self):
        with mock.patch.multiple(
            shell, run=lambda *a, **k: "{}", require=lambda tool, hint: [tool]
        ):
            checks = {c.id: c for c in LambdaTarget().readiness(self.release("grpc"))}

        self.assertFalse(checks["template.supported"].ok)
        self.assertEqual(checks["template.supported"].detail, self.REASON)
        self.assertNotIn("template.present", checks)

    def test_readiness_passes_a_template_the_overlay_does_not_exclude(self):
        with mock.patch.multiple(
            shell, run=lambda *a, **k: "{}", require=lambda tool, hint: [tool]
        ):
            checks = {c.id: c for c in LambdaTarget().readiness(self.release("gin"))}

        self.assertTrue(checks["template.supported"].ok)
        self.assertTrue(checks["template.present"].ok)

    def test_preflight_refuses_with_the_reason(self):
        with (
            mock.patch.multiple(shell, require=lambda tool, hint: [tool]),
            self.assertRaises(DeployError) as caught,
        ):
            LambdaTarget().preflight(self.release("grpc"))

        self.assertEqual(str(caught.exception), self.REASON)

    def ruby(self) -> Context:
        ctx = Context(repo_root=Path("/nonexistent/release"), stage="dev")
        ctx.files = Remote(
            {
                "samconfig.toml": SAMCONFIG,
                "template.yaml": "Resources: {}\n",
                "platform.toml": '[project]\ntype = "web"\nstack = "ruby"\ntemplate = "sinatra"\nlanguage = "ruby"\n',
            }
        )

        return ctx

    def test_readiness_refuses_a_ruby_app(self):
        with mock.patch.multiple(
            shell, run=lambda *a, **k: "{}", require=lambda tool, hint: [tool]
        ):
            checks = {c.id: c for c in LambdaTarget().readiness(self.ruby())}

        supported = checks["template.supported"]
        self.assertFalse(supported.ok)
        self.assertTrue(supported.blocking)
        self.assertIn("does not run Ruby", supported.detail)
        self.assertIn("glibc", supported.detail)
        self.assertEqual(supported.fix, "deploy this app with docker")
        self.assertNotIn("template.present", checks)

    def test_preflight_refuses_a_ruby_app(self):
        with (
            mock.patch.multiple(shell, require=lambda tool, hint: [tool]),
            self.assertRaises(DeployError) as caught,
        ):
            LambdaTarget().preflight(self.ruby())

        self.assertIn("does not run Ruby", str(caught.exception))

    def test_the_index_leaves_ruby_out(self):
        index = json.loads((checks_module.INDEX).read_text(encoding="utf-8"))

        self.assertNotIn("ruby", index["clouds"][0]["languages"])

    def test_the_index_declares_the_exclusion(self):
        index = json.loads((checks_module.INDEX).read_text(encoding="utf-8"))

        self.assertEqual(
            index["clouds"][0]["excludes"],
            [{"template": "web/go/grpc", "reason": self.REASON}],
        )


class PluginTest(unittest.TestCase):
    def test_overlays_and_tools(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        plugins = Plugins(
            [Loaded(AwsLambdaPlugin(), "apx-aws-lambda", "0.1.0")],
            PluginState(file=Path(tmp.name) / "p.json"),
        )
        registry._current = plugins
        self.addCleanup(registry.reset)

        merged = with_plugin_clouds(
            Matrix.from_dict({"clouds": [{"id": "aws/lambda", "description": "old"}]})
        )

        self.assertEqual({c.name for c in merged.clouds}, {"aws/lambda"})
        self.assertEqual(merged.cloud("aws/lambda").source, "aws-lambda")
        self.assertTrue(
            (
                merged.cloud("aws/lambda").root / "cloud/aws/lambda/cookiecutter.json"
            ).exists()
        )

        import asyncio

        from action_platform.mcp import server

        names = {t.name for t in asyncio.run(server.build().list_tools())}

        self.assertLessEqual({"aws_lambda_stacks", "aws_lambda_functions"}, names)


class AssumeRoleTest(unittest.TestCase):
    def test_role_arn_turns_the_platform_token_into_temporary_credentials(self):
        calls: list[list[str]] = []

        def run(args, cwd=None, env=None):
            calls.append([Path(args[0]).name, *args[1:]])
            if args[1:3] == ["sts", "assume-role-with-web-identity"]:
                return json.dumps(
                    {
                        "Credentials": {
                            "AccessKeyId": "AKIA",
                            "SecretAccessKey": "s",
                            "SessionToken": "t",
                        }
                    }
                )
            return json.dumps(
                {"Stacks": [{"StackStatus": "UPDATE_COMPLETE", "Outputs": []}]}
            )

        ctx = Context(repo_root=Path("."), identity=lambda aud: f"jwt-for-{aud}")

        with mock.patch.multiple(
            shell, run=run, require=lambda t, h: [f"/usr/bin/{t}"]
        ):
            env = LambdaTarget(
                role_arn="arn:aws:iam::1:role/deploy", region="us-east-1"
            ).env(ctx)

        self.assertEqual(env["AWS_ACCESS_KEY_ID"], "AKIA")
        self.assertEqual(env["AWS_SESSION_TOKEN"], "t")
        sts = next(
            c for c in calls if c[1:3] == ["sts", "assume-role-with-web-identity"]
        )
        self.assertIn("jwt-for-sts.amazonaws.com", sts)
        self.assertIn("arn:aws:iam::1:role/deploy", sts)

    def test_without_an_issuer_or_a_login_it_says_so(self):
        with (
            mock.patch.object(shell, "require", lambda t, h: "/usr/bin/aws"),
            mock.patch.dict("os.environ", {"AP_HOME": "/nonexistent"}, clear=False),
        ):
            with self.assertRaises(DeployError) as caught:
                LambdaTarget(role_arn="arn:aws:iam::1:role/deploy").env(
                    Context(repo_root=Path("."))
                )

        self.assertIn("log in", str(caught.exception))


class ConnectedAccountTest(unittest.TestCase):
    ROLE = "arn:aws:iam::123456789012:role/action-platform/ActionPlatformDeploy"
    BOUNDARY = (
        "arn:aws:iam::123456789012:policy/action-platform/ActionPlatformAppBoundary"
    )

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "samconfig.toml").write_text(
            SAMCONFIG.replace(
                'stack_name = "shop-dev"',
                'stack_name = "shop-dev"\n'
                'parameter_overrides = "Stage=dev DomainName="\n'
                'tags = "Project=shop Environment=dev"',
            )
        )
        (self.root / "template.yaml").write_text(
            "Parameters:\n  PermissionsBoundaryArn:\n    Type: String\n"
            "  RolePath:\n    Type: String\n"
        )
        self.calls: list[list[str]] = []
        self.addCleanup(self.tmp.cleanup)

    def run_fake(self, args, cwd=None, env=None):
        self.calls.append([Path(args[0]).name, *args[1:]])
        key = " ".join(args[1:3])

        if key == "sts assume-role-with-web-identity":
            return json.dumps(
                {
                    "Credentials": {
                        "AccessKeyId": "AKIA",
                        "SecretAccessKey": "s",
                        "SessionToken": "t",
                    }
                }
            )

        if key == "sts get-caller-identity":
            return json.dumps(
                {
                    "Account": "123456789012",
                    "Arn": "arn:aws:sts::123456789012:assumed-role/ActionPlatformDeploy/action-platform",
                }
            )

        if key == "cloudformation describe-stacks":
            return json.dumps({"Stacks": [{"StackStatus": "UPDATE_COMPLETE"}]})

        if key == "iam simulate-principal-policy":
            return json.dumps({"EvaluationResults": []})

        return "{}"

    def ctx(self, app="acme/shop/orders", tagged=None):
        env = {"AP_AWS_LAMBDA_ROLE_ARN": self.ROLE}

        if app is not None:
            env["AP_APP"] = app

        return Context(
            repo_root=self.root,
            stage="dev",
            next_version="1.4.0",
            env=env,
            identity=(lambda aud: token(tagged))
            if tagged
            else (lambda aud: f"jwt-for-{aud}"),
        )

    def patched(self):
        return mock.patch.multiple(
            shell, run=self.run_fake, require=lambda t, h: [f"/usr/bin/{t}"]
        )

    def test_a_deploy_assumes_the_deploy_role_and_stays_inside_the_app(self):
        with self.patched():
            LambdaTarget().deploy(self.ctx())

        sts = next(
            c for c in self.calls if c[1:3] == ["sts", "assume-role-with-web-identity"]
        )
        self.assertIn(self.ROLE, sts)
        self.assertIn("jwt-for-sts.amazonaws.com", sts)
        deploy = next(c for c in self.calls if c[:2] == ["sam", "deploy"])
        self.assertEqual(
            deploy[deploy.index("--stack-name") + 1], "ap-acme--orders--dev"
        )
        self.assertEqual(
            deploy[deploy.index("--parameter-overrides") + 1],
            f"DomainName= Stage=dev PermissionsBoundaryArn={self.BOUNDARY}"
            " RolePath=/action-platform/ap-acme--orders-/",
        )
        self.assertEqual(
            deploy[deploy.index("--tags") + 1],
            "Project=shop Environment=dev Name=ap-acme--orders--dev"
            " action-platform:managed-by=action-platform action-platform:release=1.4.0"
            " action-platform:scope=dev action-platform:organization=acme"
            " action-platform:project=shop action-platform:app=orders"
            " action-platform:prefix=ap-acme--orders-",
        )

    def test_the_stack_is_named_after_the_scope(self):
        ctx = self.ctx()
        ctx.stage = "production"

        with self.patched():
            LambdaTarget().deploy(ctx)

        deploy = next(c for c in self.calls if c[:2] == ["sam", "deploy"])
        self.assertEqual(
            deploy[deploy.index("--stack-name") + 1],
            "ap-acme--orders--production",
        )

    def test_a_stack_made_before_keeps_its_name_and_its_prefix(self):
        prefix = "ap-actionplatform-playground-playground-web-we-3b2cd3"
        ctx = self.ctx(
            "actionplatform-playground/playground-web/web-python-flask", tagged=prefix
        )
        ctx.stage = "test"

        with self.patched():
            LambdaTarget().deploy(ctx)

        deploy = next(c for c in self.calls if c[:2] == ["sam", "deploy"])
        stack = deploy[deploy.index("--stack-name") + 1]
        spec = LambdaTarget().spec(ctx)
        self.assertEqual(stack, f"{prefix}-test")
        self.assertEqual(spec.function, f"{prefix}-test-api")
        self.assertLessEqual(len(spec.function), 64)
        self.assertIn(
            f"RolePath=/action-platform/{prefix}/",
            deploy[deploy.index("--parameter-overrides") + 1],
        )
        self.assertIn(
            f"action-platform:prefix={prefix}", deploy[deploy.index("--tags") + 1]
        )

    def test_a_stack_made_before_keeps_the_name_fitted_at_below_and_above_the_limit(
        self,
    ):
        head = "ap-acme-shop-"
        cases = {
            "below": ("a" * (53 - len(head)), "dev"),
            "at": ("a" * (53 - len(head)), "s" * (60 - 54)),
            "above": ("a" * (53 - len(head)), "s" * (60 - 53)),
            "long scope": ("orders", "s" * 80),
        }
        specs = {}

        for name, (app, scope) in cases.items():
            ctx = self.ctx(f"acme/shop/{app}", tagged=f"{head}{app}")
            ctx.stage = scope
            specs[name] = LambdaTarget().spec(ctx)

        self.assertEqual(specs["below"].stack, f"{head}{'a' * 40}-dev")
        self.assertEqual(specs["at"].stack, f"{head}{'a' * 40}-ssssss")
        self.assertEqual(len(specs["at"].function), 64)
        self.assertEqual(len(specs["above"].function), 64)
        self.assertNotIn("sssssss", specs["above"].stack)

        for spec in specs.values():
            self.assertLessEqual(len(spec.function), 64)
            self.assertTrue(spec.stack.startswith(f"{spec.connected.prefix}-"))

    def test_rollback_and_delete_reach_the_stack_the_deploy_named(self):
        ctx = self.ctx(
            "actionplatform-playground/playground-web/web-python-flask",
            tagged="ap-actionplatform-playground-playground-web-we-3b2cd3",
        )
        ctx.stage = "test"
        stack = "ap-actionplatform-playground-playground-web-we-3b2cd3-test"

        with self.patched():
            LambdaTarget().rollback(ctx)
            LambdaTarget().delete(ctx)

        rollback = next(
            c for c in self.calls if c[1:3] == ["cloudformation", "rollback-stack"]
        )
        delete = next(c for c in self.calls if c[:2] == ["sam", "delete"])
        self.assertEqual(rollback[rollback.index("--stack-name") + 1], stack)
        self.assertEqual(delete[delete.index("--stack-name") + 1], stack)

    def test_readiness_simulates_with_the_session_tag_and_the_boundary(self):
        with self.patched():
            checks = {c.id: c for c in LambdaTarget().readiness(self.ctx())}

        self.assertTrue(checks["template.boundary"].ok)
        self.assertTrue(checks["aws.permissions"].ok, checks["aws.permissions"].detail)
        simulated = [
            c for c in self.calls if c[1:3] == ["iam", "simulate-principal-policy"]
        ]
        self.assertTrue(simulated)

        for args in simulated:
            self.assertEqual(args[args.index("--policy-source-arn") + 1], self.ROLE)
            self.assertIn(
                "ContextKeyName=aws:PrincipalTag/action-platform:prefix,"
                "ContextKeyValues=ap-acme--orders-,ContextKeyType=string",
                args,
            )

        self.assertTrue(any("iam:CreateRole" in args for args in simulated))
        self.assertTrue(any("iam:PassRole" in args for args in simulated))

    def test_readiness_flags_an_overlay_without_the_boundary_parameter(self):
        (self.root / "template.yaml").write_text("Resources: {}\n")

        with self.patched():
            checks = {c.id: c for c in LambdaTarget().readiness(self.ctx())}

        self.assertFalse(checks["template.boundary"].ok)

    def test_an_account_id_names_the_connect_stacks_role(self):
        ctx = self.ctx()
        ctx.env["AP_AWS_LAMBDA_ROLE_ARN"] = "123456789012"

        connected = LambdaTarget().spec(ctx).connected
        self.assertEqual(
            (connected.role, connected.prefix), (self.ROLE, "ap-acme--orders-")
        )

    def test_the_connect_command_fills_in_the_platform_and_the_organization(self):
        from apx_aws_lambda.plugin import AwsLambdaPlugin

        option = AwsLambdaPlugin.options[0]

        self.assertIn("cloudshell", option.action_url)
        self.assertIn("aws cloudformation deploy", option.action_copy)
        self.assertIn(
            "IssuerUrl={issuer} Organization={organization}", option.action_copy
        )
        self.assertIn("connect/template.yaml", option.action_copy)

    def test_a_deploy_with_an_old_overlay_stops_before_building(self):
        (self.root / "template.yaml").write_text("Resources: {}\n")

        with self.patched(), self.assertRaises(DeployError) as caught:
            LambdaTarget().deploy(self.ctx())

        self.assertIn("overlay again", str(caught.exception))
        self.assertNotIn(["sam", "build"], [c[:2] for c in self.calls])

    def test_a_failed_creation_whose_delete_fails_is_deleted_keeping_the_stuck_role(
        self,
    ):
        statuses = iter(["ROLLBACK_FAILED", "DELETE_FAILED", "UPDATE_COMPLETE"])

        def run(args, cwd=None, env=None):
            key = " ".join(args[1:3])

            if key == "cloudformation describe-stacks":
                self.calls.append([Path(args[0]).name, *args[1:]])
                return json.dumps(
                    {"Stacks": [{"StackStatus": next(statuses, "UPDATE_COMPLETE")}]}
                )

            if key == "cloudformation describe-stack-resources":
                self.calls.append([Path(args[0]).name, *args[1:]])
                return json.dumps(
                    {
                        "StackResources": [
                            {
                                "LogicalResourceId": "ApiFunctionRole",
                                "ResourceStatus": "DELETE_FAILED",
                            },
                            {
                                "LogicalResourceId": "ApiLogGroup",
                                "ResourceStatus": "DELETE_COMPLETE",
                            },
                        ]
                    }
                )

            if key == "cloudformation wait" and not any(
                "--retain-resources" in c for c in self.calls
            ):
                self.calls.append([Path(args[0]).name, *args[1:]])
                raise DeployError("Waiter StackDeleteComplete failed")

            return self.run_fake(args, cwd, env)

        with mock.patch.multiple(
            shell, run=run, require=lambda t, h: [f"/usr/bin/{t}"]
        ):
            LambdaTarget().deploy(self.ctx())

        deletes = [
            c for c in self.calls if c[1:3] == ["cloudformation", "delete-stack"]
        ]
        self.assertEqual(len(deletes), 2)
        self.assertEqual(
            deletes[1][deletes[1].index("--retain-resources") + 1], "ApiFunctionRole"
        )
        self.assertNotIn("ApiLogGroup", deletes[1])

    def test_a_role_of_the_repository_wins_over_the_connected_account(self):
        target = LambdaTarget(role_arn="arn:aws:iam::1:role/own")

        self.assertIsNone(target.spec(self.ctx()).connected)

    def test_without_the_app_it_says_so(self):
        with self.assertRaises(DeployError) as caught:
            LambdaTarget().spec(self.ctx(app=None))

        self.assertIn("<org>/<project>/<app>", str(caught.exception))

    def test_the_connect_template_ships_with_the_plugin(self):
        from apx_aws_lambda.cli import CONNECT_TEMPLATE

        text = CONNECT_TEMPLATE.read_text()

        self.assertIn("ActionPlatformDeploy", text)
        self.assertIn("ActionPlatformAppBoundary", text)
        self.assertIn("aws:RequestTag/action-platform:prefix", text)

    def test_a_template_with_the_labels_gets_them_as_parameters(self):
        (self.root / "template.yaml").write_text(
            "Parameters:\n  PermissionsBoundaryArn: {}\n  RolePath: {}\n"
            + "".join(f"  {p}: {{}}\n" for p in PARAMETERS)
        )
        ctx = self.ctx()
        ctx.env["AP_REPOSITORY"] = "https://token@github.com/acme/orders"

        with self.patched():
            LambdaTarget().deploy(ctx)

        deploy = next(c for c in self.calls if c[:2] == ["sam", "deploy"])
        overrides = deploy[deploy.index("--parameter-overrides") + 1]
        self.assertTrue(
            overrides.endswith(
                " ActionPlatformOrganization=acme ActionPlatformProject=shop"
                " ActionPlatformApp=orders ActionPlatformRelease=1.4.0"
                " ActionPlatformRepository=https://github.com/acme/orders"
                " ActionPlatformPrefix=ap-acme--orders-"
            ),
            overrides,
        )
        self.assertIn(
            "action-platform:repository=https://github.com/acme/orders",
            deploy[deploy.index("--tags") + 1],
        )
        self.assertFalse(
            [c for c in self.calls if c[1:3] == ["apigatewayv2", "tag-resource"]]
        )
        self.assertFalse(
            [c for c in self.calls if c[2:3] == ["update-function-configuration"]]
        )

    def labelled(self, fail: bool = False):
        def run(args, cwd=None, env=None):
            key = " ".join(args[1:3])

            if key == "cloudformation describe-stack-resources":
                self.calls.append([Path(args[0]).name, *args[1:]])
                return json.dumps(
                    {
                        "StackResources": [
                            {
                                "ResourceType": "AWS::ApiGatewayV2::Api",
                                "PhysicalResourceId": "abc123",
                                "StackId": "arn:aws:cloudformation:eu-west-1:1:stack/x/y",
                            },
                            {
                                "ResourceType": "AWS::Lambda::Function",
                                "PhysicalResourceId": "ap-acme--orders--dev-api",
                            },
                        ]
                    }
                )

            if key == "apigatewayv2 tag-resource" and fail:
                raise DeployError("AccessDenied")

            return self.run_fake(args, cwd, env)

        return mock.patch.multiple(
            shell, run=run, require=lambda t, h: [f"/usr/bin/{t}"]
        )

    def test_an_overlay_from_before_the_labels_gets_them_after_the_deploy(self):
        with self.labelled():
            result = LambdaTarget().deploy(self.ctx())

        tagged = next(
            c for c in self.calls if c[1:3] == ["apigatewayv2", "tag-resource"]
        )
        self.assertEqual(
            tagged[tagged.index("--resource-arn") + 1],
            "arn:aws:apigateway:eu-west-1::/apis/abc123",
        )
        tags = json.loads(tagged[tagged.index("--tags") + 1])
        self.assertEqual(tags["action-platform:app"], "orders")
        self.assertEqual(tags["action-platform:prefix"], "ap-acme--orders-")
        described = next(
            c for c in self.calls if c[2:3] == ["update-function-configuration"]
        )
        self.assertEqual(
            described[described.index("--function-name") + 1],
            "ap-acme--orders--dev-api",
        )
        self.assertEqual(
            described[described.index("--description") + 1],
            "orders (shop) · dev · managed by Action Platform",
        )
        self.assertTrue(result.ok)

    def test_labels_that_cannot_be_set_do_not_fail_the_deploy(self):
        with self.labelled(fail=True):
            result = LambdaTarget().deploy(self.ctx())

        self.assertTrue(result.ok)

    def test_a_name_over_the_limit_is_refused_before_building(self):
        ctx = self.ctx(f"acme/shop/{'a' * 40}")
        ctx.stage = "s" * 20

        with self.patched(), self.assertRaises(DeployError) as caught:
            LambdaTarget().deploy(ctx)

        self.assertIn("Lambda function name limit of 64", str(caught.exception))
        self.assertNotIn(["sam", "build"], [c[:2] for c in self.calls])


class ModuleEnvTest(unittest.TestCase):
    def test_the_child_gets_the_given_env_with_telemetry_off(self):
        env = shell.module_env({"PATH": "/bin"})

        self.assertEqual(env, {"PATH": "/bin", "SAM_CLI_TELEMETRY": "0"})


class ShellStreamsSamTest(unittest.TestCase):
    def sam(self, script: str) -> list[str]:
        return [sys.executable, "-m", "samcli", "-u", "-c", script]

    def test_sam_output_reaches_the_log_sink_line_by_line(self):
        from action_platform.core.process import Completed
        from action_platform.runtime.logging import capture

        seen: list[str] = []

        def fake_stream(args, cwd=None, env=None, tail=60):
            for line in ("Building", "Build Succeeded"):
                from action_platform.runtime.logging import emit

                emit(line)

            return Completed(0, "Building\nBuild Succeeded")

        with mock.patch.object(shell, "stream", fake_stream), capture(seen.append):
            out = shell.run(self.sam("x"))

        self.assertEqual(seen, ["Building", "Build Succeeded"])
        self.assertEqual(out.splitlines()[-1], "Build Succeeded")

    def test_a_failing_sam_keeps_the_tail_in_the_error(self):
        from action_platform.core.process import Completed

        with mock.patch.object(
            shell, "stream", return_value=Completed(2, "step 1\nboom")
        ):
            with self.assertRaises(DeployError) as caught:
                shell.run(self.sam("x"))

        self.assertIn("boom", str(caught.exception))

    def test_aws_is_read_whole_not_streamed(self):
        with mock.patch.object(shell, "stream") as streamed:
            out = shell.run([sys.executable, "-c", "print('{\"ok\": 1}')"])

        streamed.assert_not_called()
        self.assertEqual(out.strip(), '{"ok": 1}')


class PartsTest(unittest.TestCase):
    def test_one_responsibility_is_swapped_without_touching_the_rest(self):
        from dataclasses import replace as swap

        from apx_aws_lambda.abc import Sam

        class Recorded(Sam):
            def __init__(self):
                self.done = []

            def build(self):
                self.done.append("build")

            def deploy(self):
                self.done.append("deploy")

            def delete(self):
                self.done.append("delete")

            def validate(self):
                self.done.append("validate")

        recorded = Recorded()

        class Target(LambdaTarget):
            def parts(self, spec, access):
                return swap(super().parts(spec, access), sam=recorded)

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "samconfig.toml").write_text(SAMCONFIG)
            (root / "template.yaml").write_text("Resources: {}\n")
            ctx = Context(repo_root=root, stage="dev", next_version="1.0.0")

            with mock.patch.multiple(
                shell,
                run=lambda args, cwd=None, env=None: "{}",
                require=lambda t, h: [f"/usr/bin/{t}"],
            ):
                result = Target().deploy(ctx)

        self.assertTrue(result.ok)
        self.assertEqual(recorded.done, ["build", "deploy"])


def sample_token(sub="org:acme:project:check:app:connection"):
    import base64

    def part(data):
        return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()

    payload = {
        "sub": sub,
        "https://aws.amazon.com/tags": {
            "principal_tags": {"action-platform:prefix": ["ap-acme-check-connection"]}
        },
    }

    return f"{part({'alg': 'RS256'})}.{part(payload)}.sig"


class CheckConnectionTest(unittest.TestCase):
    def check(self, role_arn, run, identity="default"):
        from action_platform.plugins.options import Options

        class Stored(Options):
            slug = "aws-lambda"

            def get(self, key, default=None):
                return {"role_arn": role_arn}.get(key, default) if role_arn else default

            def set(self, key, value):
                pass

            def delete(self, key):
                pass

            def all(self):
                return {}

        token = sample_token()
        minted = (lambda aud: token) if identity == "default" else identity

        with mock.patch.multiple(
            shell, run=run, require=lambda t, h: [f"/usr/bin/{t}"]
        ):
            return AwsLambdaPlugin().check_connection(Stored(), minted)

    def test_an_account_that_is_not_connected_says_so(self):
        got = self.check("", lambda *a, **k: "{}")

        self.assertEqual(got.status, "not_configured")

    def test_without_a_signer_it_is_an_error(self):
        got = self.check("123456789012", lambda *a, **k: "{}", identity=None)

        self.assertEqual(got.status, "error")

    def test_the_deploy_role_is_assumed_with_the_organizations_token(self):
        calls = []

        def run(args, cwd=None, env=None):
            calls.append((args[1:3], env))
            if args[1:3] == ["sts", "assume-role-with-web-identity"]:
                return json.dumps(
                    {
                        "Credentials": {
                            "AccessKeyId": "AKIA",
                            "SecretAccessKey": "s",
                            "SessionToken": "t",
                        }
                    }
                )
            return json.dumps(
                {"Arn": "arn:aws:sts::123456789012:assumed-role/ActionPlatformDeploy/x"}
            )

        got = self.check("123456789012", run)

        self.assertEqual(got.status, "connected")
        self.assertEqual(
            got.facts["role"],
            "arn:aws:iam::123456789012:role/action-platform/ActionPlatformDeploy",
        )
        self.assertEqual(got.facts["subject"], "org:acme:project:check:app:connection")
        self.assertEqual(got.facts["prefix"], "ap-acme-check-connection")
        self.assertIn("assumed-role/ActionPlatformDeploy", got.facts["arn"])
        self.assertEqual(calls[1][1]["AWS_ACCESS_KEY_ID"], "AKIA")

    def test_a_trust_policy_that_refuses_the_organization_is_unauthorized(self):
        def run(args, cwd=None, env=None):
            raise DeployError(
                "sts assume-role-with-web-identity failed: An error occurred (AccessDenied) when calling the AssumeRoleWithWebIdentity operation: Not authorized to perform sts:AssumeRoleWithWebIdentity"
            )

        got = self.check("arn:aws:iam::123456789012:role/deploy", run)

        self.assertEqual(got.status, "unauthorized")
        self.assertIn("AccessDenied", got.detail)
        self.assertEqual(got.facts["prefix"], "ap-acme-check-connection")

    def test_any_other_failure_is_an_error(self):
        def run(args, cwd=None, env=None):
            raise DeployError("sts failed: Could not connect to the endpoint URL")

        self.assertEqual(self.check("123456789012", run).status, "error")
