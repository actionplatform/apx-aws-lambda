"""Scopes that share one stack: the main scope's deploy updates it and covers the others, which are never deployed alone."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from action_platform.core.context import Context
from action_platform.core.exception import DeployError

from apx_aws_lambda import health, shell
from apx_aws_lambda.checks import SharedStackCheck
from apx_aws_lambda.lambda_ import LambdaTarget

SAMCONFIG = """version = 0.1
[default.deploy.parameters]
stack_name = "shop-web"
region = "us-east-1"
"""


class SharedStackTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(health, "get", lambda url: 200)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "samconfig.toml").write_text(SAMCONFIG, encoding="utf-8")
        (self.root / "template.yaml").write_text("Resources: {}\n", encoding="utf-8")
        self.calls: list[list[str]] = []
        self.addCleanup(self.tmp.cleanup)

    def fake(self):
        def run(args, cwd=None, env=None):
            self.calls.append([Path(args[0]).name, *args[1:]])

            return json.dumps({})

        return mock.patch.multiple(
            shell, run=run, require=lambda tool, hint: [f"/usr/bin/{tool}"]
        )

    def ctx(self, stage):
        return Context(
            repo_root=self.root, branch="develop", next_version="1.2.0", stage=stage
        )

    def target(self):
        return LambdaTarget(main_scope="web", shared_scopes=["worker", "job"])

    def test_the_main_scope_covers_the_scopes_that_share_its_stack(self):
        self.assertEqual(self.target().covers(self.ctx("web")), ["worker", "job"])

    def test_a_shared_scope_covers_nothing(self):
        self.assertEqual(self.target().covers(self.ctx("worker")), [])

    def test_a_target_that_declares_nothing_covers_nothing(self):
        self.assertEqual(LambdaTarget().covers(self.ctx("web")), [])

    def test_a_shared_scope_reads_the_stack_of_the_main_scope(self):
        spec = self.target().spec(self.ctx("worker"))

        self.assertEqual(spec.stack, "shop-web")
        self.assertEqual(spec.owner, "web")

    def test_a_shared_scope_cannot_be_deployed_on_its_own(self):
        target = self.target()

        with self.fake(), self.assertRaises(DeployError) as caught:
            target.deploy(self.ctx("worker"))

        self.assertIn("'worker' shares the stack of 'web'", str(caught.exception))
        self.assertIn("deploy 'web'", str(caught.exception))
        self.assertEqual(self.calls, [])

    def test_preflight_refuses_a_shared_scope_naming_the_main_one(self):
        with self.fake(), self.assertRaises(DeployError) as caught:
            self.target().preflight(self.ctx("job"))

        self.assertIn("deploy 'web'", str(caught.exception))

    def test_rollback_and_delete_are_refused_too(self):
        target = self.target()

        with self.fake():
            with self.assertRaises(DeployError):
                target.rollback(self.ctx("worker"))

            with self.assertRaises(DeployError):
                target.delete(self.ctx("worker"))

        self.assertEqual(self.calls, [])

    def test_the_main_scope_deploys_the_shared_stack(self):
        with self.fake():
            result = self.target().deploy(self.ctx("web"))

        self.assertTrue(result.ok)
        self.assertIn(["sam", "build"], self.calls)
        self.assertTrue(any("shop-web" in call for call in self.calls))

    def test_a_weighted_step_on_a_shared_scope_is_refused(self):
        operations = self.target().operations()
        ctx = mock.Mock(deploy=self.ctx("worker"), operation="shift", params={})

        with self.fake():
            result = operations.shift(ctx)

        self.assertFalse(result.ok)
        self.assertIn("deploy 'web'", result.detail)

    def test_readiness_check_fails_for_a_shared_scope_only(self):
        spec = self.target().spec(self.ctx("worker"))
        check = SharedStackCheck().run(spec)

        self.assertFalse(check.ok)
        self.assertIn("web", check.fix)
        self.assertTrue(SharedStackCheck().run(self.target().spec(self.ctx("web"))).ok)

    def test_shared_scopes_need_a_main_scope(self):
        with self.assertRaises(DeployError):
            LambdaTarget(shared_scopes=["worker"])

    def test_the_main_scope_cannot_share_with_itself(self):
        with self.assertRaises(DeployError):
            LambdaTarget(main_scope="web", shared_scopes=["web"])

    def test_without_the_options_every_scope_deploys_on_its_own(self):
        spec = LambdaTarget().spec(self.ctx("worker"))

        self.assertFalse(spec.shares)
        spec.deployable()


if __name__ == "__main__":
    unittest.main()
