import unittest
from pathlib import Path
from unittest import mock

from action_platform.core.exception import DeployError

from apx_aws_lambda import cli
from apx_aws_lambda.plugin import connect_command

TEMPLATE = Path(__file__).parent.parent / "apx_aws_lambda/connect/template.yaml"


class ConnectStackTest(unittest.TestCase):
    def setUp(self):
        self.text = TEMPLATE.read_text()

    def test_more_organizations_are_optional_so_old_stacks_update(self):
        self.assertIn(
            '  Organizations:\n    Type: CommaDelimitedList\n    Default: ""', self.text
        )

    def test_every_trusted_organization_is_a_list_entry(self):
        self.assertIn('"${Host}:sub": ["org:${Trusted}:*"]', self.text)
        self.assertIn(
            '"aws:RequestTag/action-platform:prefix": ["ap-${Prefixes}-*"]', self.text
        )

    def test_amplify_apps_and_branches_are_scoped_by_the_prefix_tag(self):
        for sid in (
            "AmplifyCreateAppWithItsOwnPrefix",
            "AmplifyCreateBranchWithItsOwnPrefix",
            "AmplifyOwnAppsAndBranches",
            "AmplifyDeploymentsAndJobs",
        ):
            self.assertIn(f"Sid: {sid}", self.text)

        self.assertIn(
            'aws:ResourceTag/action-platform:prefix: "${aws:PrincipalTag/action-platform:prefix}"',
            self.text,
        )


class ConnectCommandTest(unittest.TestCase):
    def test_it_keeps_the_organizations_the_stack_already_trusts(self):
        command = connect_command()

        self.assertIn("ParameterKey=='Organizations'", command)
        self.assertIn('"Organizations=$ORGS"', command)
        self.assertIn("Organization={organization}", command)


class TrustedTest(unittest.TestCase):
    def test_it_reads_both_parameters_and_drops_the_one_connecting(self):
        stack = {
            "Stacks": [
                {
                    "Parameters": [
                        {"ParameterKey": "Organization", "ParameterValue": "acme"},
                        {"ParameterKey": "Organizations", "ParameterValue": "beta,new"},
                    ]
                }
            ]
        }

        with mock.patch.object(cli.shell, "aws", return_value=stack):
            self.assertEqual(
                cli.trusted("action-platform-connect", "us-east-1", "new"),
                ["acme", "beta"],
            )

    def test_no_stack_trusts_nobody_else(self):
        with mock.patch.object(
            cli.shell, "aws", side_effect=DeployError("does not exist")
        ):
            self.assertEqual(cli.trusted("s", "us-east-1", "acme"), [])
