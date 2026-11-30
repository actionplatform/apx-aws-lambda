import unittest
from pathlib import Path
from unittest import mock

from action_platform.core.context import Context
from action_platform.core.exception import DeployError
from action_platform.core.security import destination
from action_platform.core.security.destination import NetworkPolicy

from apx_aws_lambda import credentials, shell
from apx_aws_lambda.credentials import CliChain, OwnRole
from apx_aws_lambda.lambda_ import LambdaTarget
from apx_aws_lambda.spec import Options, _connected

WORKER = {
    "PATH": "/bin",
    "AP_AUTH_SECRET": "worker-secret",
    "AWS_ACCESS_KEY_ID": "worker-key",
    "AWS_ROLE_ARN": "arn:aws:iam::1:role/worker",
    "AP_AWS_LAMBDA_ROLE_ARN": "111111111111",
}
GRANTED = {
    "AWS_ACCESS_KEY_ID": "granted",
    "AWS_SECRET_ACCESS_KEY": "s",
    "AWS_SESSION_TOKEN": "t",
}


def on_platform():
    return mock.patch.object(destination, "POLICY", [NetworkPolicy(enforce=True)])


def worker_env():
    return mock.patch.dict("os.environ", WORKER, clear=True)


class ToolEnvTest(unittest.TestCase):
    def test_a_machine_keeps_the_users_environment(self):
        with worker_env():
            env = shell.tool_env(GRANTED)

        self.assertEqual(env["AP_AUTH_SECRET"], "worker-secret")
        self.assertEqual(env["AWS_ACCESS_KEY_ID"], "granted")

    def test_the_platform_hands_only_the_base_and_the_grant(self):
        with on_platform(), worker_env():
            env = shell.tool_env(GRANTED)

        self.assertEqual(env, {"PATH": "/bin", **GRANTED})

    def test_a_child_without_env_on_the_platform_gets_no_worker_secret(self):
        with on_platform(), worker_env():
            env = shell.module_env(None)

        self.assertEqual(env, {"PATH": "/bin", "SAM_CLI_TELEMETRY": "0"})


class CredentialsTest(unittest.TestCase):
    def test_the_cli_chain_is_a_machines_own(self):
        with worker_env():
            self.assertIsNone(CliChain().access(mock.Mock()).env)

    def test_the_platform_refuses_the_workers_identity(self):
        with on_platform(), self.assertRaisesRegex(DeployError, "connect"):
            CliChain().access(mock.Mock())

    def test_an_assumed_role_on_the_platform_carries_no_worker_secret(self):
        spec = mock.Mock()
        spec.options = Options(role_arn="arn:aws:iam::2:role/own")

        with (
            on_platform(),
            worker_env(),
            mock.patch.object(credentials, "assume_role", return_value=GRANTED),
        ):
            access = OwnRole(Context(repo_root=Path("."))).access(spec)

        self.assertEqual(access.env, {"PATH": "/bin", **GRANTED})

    def test_the_web_identity_exchange_runs_without_the_workers_keys(self):
        with (
            on_platform(),
            worker_env(),
            mock.patch.object(shell, "aws", return_value={"Credentials": {}}) as aws,
            self.assertRaises(DeployError),
        ):
            credentials.exchange("tok", "arn:aws:iam::2:role/own", "s", None)

        self.assertEqual(aws.call_args.kwargs["env"], {"PATH": "/bin"})


class RoleTest(unittest.TestCase):
    def test_the_platform_ignores_the_workers_role_variables(self):
        with on_platform(), worker_env():
            self.assertIsNone(LambdaTarget().options.role_arn)
            self.assertIsNone(_connected(Context(repo_root=Path(".")), Options()))

    def test_a_machine_reads_the_role_variable(self):
        with worker_env():
            self.assertEqual(
                LambdaTarget().options.role_arn, "arn:aws:iam::1:role/worker"
            )


if __name__ == "__main__":
    unittest.main()
