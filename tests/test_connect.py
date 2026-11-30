import unittest
from pathlib import Path
from unittest import mock

import yaml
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


class Tagless(yaml.SafeLoader):
    pass


Tagless.add_multi_constructor(
    "!",
    lambda loader, suffix, node: (
        loader.construct_sequence(node)
        if isinstance(node, yaml.SequenceNode)
        else loader.construct_scalar(node)
    ),
)


class ConnectTaggingTest(unittest.TestCase):
    def setUp(self):
        template = yaml.load(TEMPLATE.read_text(), Loader=Tagless)
        role = template["Resources"]["DeployRole"]["Properties"]
        self.statements = {
            s["Sid"]: s for s in role["Policies"][0]["PolicyDocument"]["Statement"]
        }
        self.version = template["Outputs"]["TemplateVersion"]["Value"]

    def actions(self, sid: str) -> list[str]:
        found = self.statements[sid]["Action"]

        return found if isinstance(found, list) else [found]

    def test_every_service_tags_only_the_apps_own_resources(self):
        for sid, action, owned in (
            (
                "TagOwnStacks",
                "cloudformation:TagResource",
                ":stack/${!aws:PrincipalTag/action-platform:prefix}*",
            ),
            (
                "TagOwnFunctions",
                "lambda:TagResource",
                ":function:${!aws:PrincipalTag/action-platform:prefix}*",
            ),
            (
                "TagOwnLogs",
                "logs:TagResource",
                ":log-group:/aws/lambda/${!aws:PrincipalTag/action-platform:prefix}*",
            ),
            (
                "TagExecutionRoleWithItsOwnPrefix",
                "iam:TagRole",
                "/${!aws:PrincipalTag/action-platform:prefix}/*",
            ),
        ):
            with self.subTest(sid=sid):
                self.assertIn(action, self.actions(sid))
                self.assertTrue(self.statements[sid]["Resource"].endswith(owned))

    def test_tags_through_apis_amplify_and_the_tagging_api_carry_the_own_prefix(self):
        own = "${aws:PrincipalTag/action-platform:prefix}"

        for sid, action in (
            ("TagApisWithItsOwnPrefix", "apigateway:PUT"),
            ("TagWithItsOwnPrefix", "tag:TagResources"),
            ("AmplifyTagOwnAppsAndBranches", "amplify:TagResource"),
        ):
            with self.subTest(sid=sid):
                self.assertIn(action, self.actions(sid))
                self.assertEqual(
                    self.statements[sid]["Condition"]["StringEquals"][
                        "aws:RequestTag/action-platform:prefix"
                    ],
                    own,
                )

    def test_amplify_retags_only_what_already_carries_its_prefix(self):
        statement = self.statements["AmplifyTagOwnAppsAndBranches"]

        self.assertEqual(
            statement["Condition"]["StringEqualsIfExists"][
                "aws:ResourceTag/action-platform:prefix"
            ],
            "${aws:PrincipalTag/action-platform:prefix}",
        )
        self.assertNotIn(
            "amplify:TagResource", self.actions("AmplifyCreateAppWithItsOwnPrefix")
        )

    def test_amplify_reads_the_domains_of_its_own_apps_only(self):
        statement = self.statements["AmplifyOwnAppsAndBranches"]

        self.assertIn(
            "amplify:ListDomainAssociations", self.actions("AmplifyOwnAppsAndBranches")
        )
        self.assertEqual(
            statement["Condition"]["StringEquals"][
                "aws:ResourceTag/action-platform:prefix"
            ],
            "${aws:PrincipalTag/action-platform:prefix}",
        )

    def test_the_prefix_tag_cannot_be_removed(self):
        self.assertEqual(
            self.statements["UntagAllButThePrefix"]["Condition"],
            {"ForAllValues:StringNotEquals": {"aws:TagKeys": "action-platform:prefix"}},
        )

    def test_the_template_version_says_the_policy_changed(self):
        self.assertEqual(self.version, "6")
