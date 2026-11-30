import re
import unittest
from pathlib import Path
from unittest import mock

import yaml
from action_platform.core.exception import DeployError

from apx_aws_lambda import cli
from apx_aws_lambda.naming import AppRef, Prefix, prefix_for, stack_name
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
                ":stack/${!aws:PrincipalTag/action-platform:prefix}-*",
            ),
            (
                "TagOwnFunctions",
                "lambda:TagResource",
                ":function:${!aws:PrincipalTag/action-platform:prefix}-*",
            ),
            (
                "TagOwnLogs",
                "logs:TagResource",
                ":log-group:/aws/lambda/${!aws:PrincipalTag/action-platform:prefix}-*",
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
        self.assertEqual(self.version, "7")


ACCOUNT = "123456789012"
TAG = "aws:PrincipalTag/action-platform:prefix"


def name_patterns(template: dict) -> list[str]:
    documents = [
        template["Resources"]["Boundary"]["Properties"]["PolicyDocument"],
        template["Resources"]["DeployRole"]["Properties"]["Policies"][0][
            "PolicyDocument"
        ],
    ]
    found = []

    for document in documents:
        for statement in document["Statement"]:
            resources = statement.get("Resource")
            resources = resources if isinstance(resources, list) else [resources]
            found += [r for r in resources if isinstance(r, str) and TAG in r]

    return found


def allows(pattern: str, prefix: str, arn: str) -> bool:
    filled = (
        pattern.replace("${!" + TAG + "}", prefix)
        .replace("${" + TAG + "}", prefix)
        .replace("${AWS::AccountId}", ACCOUNT)
    )
    expression = "".join(
        ".*" if c == "*" else "." if c == "?" else re.escape(c) for c in filled
    )

    return re.fullmatch(expression, arn) is not None


def arns_of(prefix: Prefix, scope: str = "prod") -> list[str]:
    stack = stack_name(prefix, scope)
    region = f"us-east-1:{ACCOUNT}"

    return [
        f"arn:aws:cloudformation:{region}:stack/{stack}/0a1b2c3d",
        f"arn:aws:lambda:{region}:function:{stack}-api",
        f"arn:aws:logs:{region}:log-group:/aws/lambda/{stack}-api:*",
        f"arn:aws:dynamodb:{region}:table/{stack}-orders",
        f"arn:aws:s3:::{stack}-assets/index.html",
        f"arn:aws:sqs:{region}:{stack}-jobs",
        f"arn:aws:iam::{ACCOUNT}:role/action-platform/{prefix.value}/{stack}-Role",
    ]


def new(organization: str, app: str) -> Prefix:
    return prefix_for(AppRef(organization, "any", app), "")


def legacy(organization: str, project: str, app: str) -> Prefix:
    ref = AppRef(organization, project, app)

    return prefix_for(ref, ref.legacy_prefix)


class PrefixCollisionTest(unittest.TestCase):
    def setUp(self):
        self.patterns = name_patterns(yaml.load(TEMPLATE.read_text(), Loader=Tagless))

    def reaches(self, session: Prefix, arn: str) -> bool:
        return any(allows(p, session.value, arn) for p in self.patterns)

    def assert_apart(self, one: Prefix, other: Prefix):
        for session, owner in ((one, other), (other, one)):
            for arn in arns_of(owner):
                with self.subTest(session=session.value, arn=arn):
                    self.assertFalse(self.reaches(session, arn))

    def test_every_name_pattern_ends_on_the_prefix_and_a_separator(self):
        self.assertTrue(self.patterns)

        for pattern in self.patterns:
            with self.subTest(pattern=pattern):
                self.assertRegex(pattern, r"prefix\}[-/]")

    def test_an_app_reaches_every_resource_it_names(self):
        for session in (new("acme", "web"), legacy("acme", "shop", "web")):
            for arn in arns_of(session):
                with self.subTest(arn=arn):
                    self.assertTrue(self.reaches(session, arn))

    def test_web_and_web_x_stay_apart(self):
        self.assert_apart(new("acme", "web"), new("acme", "web-x"))

    def test_a_new_app_and_names_made_before_starting_like_it_stay_apart(self):
        self.assert_apart(new("acme", "web"), legacy("acme", "web", "x"))

    def test_a_legacy_prefix_and_the_new_app_spelling_it_stay_apart(self):
        self.assert_apart(legacy("acme", "shop", "web"), new("acme", "shop-web"))
        self.assert_apart(legacy("acme", "shop", "web"), new("acme", "shop-web-x"))

    def test_one_organization_does_not_reach_another_starting_like_it(self):
        self.assert_apart(new("acme", "x-web"), new("acme-x", "web"))
