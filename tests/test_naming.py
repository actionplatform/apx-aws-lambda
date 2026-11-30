import unittest

from action_platform.core.exception import DeployError

from apx_aws_lambda.labels import Labels, repository_of
from apx_aws_lambda.naming import (
    LAMBDA_LIMITS,
    AppRef,
    Limit,
    Prefix,
    prefix_for,
    scoped,
    stack_name,
    within,
)

REF = AppRef("actionplatform", "playground", "playground-web-java-spring")


class AppRefTest(unittest.TestCase):
    def test_it_reads_org_project_and_app(self):
        self.assertEqual(
            AppRef.parse("/acme/shop/orders/"), AppRef("acme", "shop", "orders")
        )

    def test_anything_else_is_not_an_app(self):
        for value in ("", "acme", "acme/shop", "acme//orders", "a/b/c/d"):
            with self.subTest(value=value):
                self.assertIsNone(AppRef.parse(value))

    def test_the_prefix_leaves_the_project_out_and_ends_the_org_and_the_app(self):
        self.assertEqual(REF.prefix, "ap-actionplatform--playground-web-java-spring-")

    def test_the_legacy_prefix_is_the_old_fitted_one(self):
        self.assertEqual(
            AppRef("actionplatform", "playground", "playground-web-we").legacy_prefix,
            "ap-actionplatform-playground-playground-web-we",
        )


class PrefixForTest(unittest.TestCase):
    def test_no_tag_and_the_new_tag_give_the_new_prefix(self):
        for tagged in ("", REF.prefix):
            with self.subTest(tagged=tagged):
                self.assertEqual(prefix_for(REF, tagged), Prefix(REF.prefix))

    def test_the_old_tag_keeps_the_old_names(self):
        self.assertEqual(
            prefix_for(REF, REF.legacy_prefix), Prefix(REF.legacy_prefix, legacy=True)
        )

    def test_the_prefix_without_its_separators_is_refused(self):
        with self.assertRaises(DeployError):
            prefix_for(AppRef("acme", "shop", "web"), "ap-acme-web")

    def test_a_slug_that_could_hide_the_separator_is_refused(self):
        for ref in (
            AppRef("acme", "shop", "web--x"),
            AppRef("acme", "shop", "web-"),
            AppRef("acme", "shop", "-web"),
            AppRef("ac--me", "shop", "web"),
        ):
            with self.subTest(ref=ref):
                with self.assertRaises(DeployError) as caught:
                    prefix_for(ref, "")

                self.assertIn("rename it", str(caught.exception))

    def test_a_legacy_prefix_keeps_working_whatever_its_slugs(self):
        ref = AppRef("acme", "shop", "web-")

        self.assertTrue(prefix_for(ref, ref.legacy_prefix).legacy)

    def test_any_other_tag_is_refused(self):
        with self.assertRaises(DeployError) as caught:
            prefix_for(REF, "ap-other-thing")

        self.assertIn("ap-other-thing", str(caught.exception))


class StackNameTest(unittest.TestCase):
    def test_the_example(self):
        name = stack_name(Prefix(REF.prefix), "production")

        self.assertEqual(
            name, "ap-actionplatform--playground-web-java-spring--production"
        )
        self.assertEqual(
            f"{name}-api",
            "ap-actionplatform--playground-web-java-spring--production-api",
        )

    def test_no_app_names_start_another_apps_names(self):
        web = stack_name(prefix_for(AppRef("acme", "shop", "web"), ""), "prod")
        others = [
            stack_name(prefix_for(AppRef("acme", "shop", "web-x"), ""), "prod"),
            stack_name(prefix_for(AppRef("acme", "web", "x"), ""), "prod"),
            stack_name(
                prefix_for(
                    AppRef("acme", "web", "x"), AppRef("acme", "web", "x").legacy_prefix
                ),
                "prod",
            ),
        ]

        self.assertEqual(web, "ap-acme--web--prod")
        self.assertIn("ap-acme-web-x-prod", others)

        for other in others:
            with self.subTest(other=other):
                self.assertFalse(other.startswith(web.removesuffix("prod")))

    def test_a_function_at_the_limit_fits(self):
        prefix = Prefix("ap-acme-" + "a" * 40)
        scope = "s" * (64 - len(prefix.value) - 1 - len("-api"))

        self.assertEqual(len(stack_name(prefix, scope) + "-api"), 64)

    def test_one_over_the_function_limit_is_refused_naming_it(self):
        prefix = Prefix("ap-acme-" + "a" * 40)
        scope = "s" * (64 - len(prefix.value) - len("-api"))

        with self.assertRaises(DeployError) as caught:
            stack_name(prefix, scope)

        self.assertIn("Lambda function name limit of 64", str(caught.exception))
        self.assertIn("65 characters", str(caught.exception))

    def test_app_and_scope_are_never_cut(self):
        app, scope = "a" * 30, "s" * 30

        with self.assertRaises(DeployError):
            stack_name(Prefix(f"ap-acme-{app}"), scope)

        self.assertEqual(
            stack_name(Prefix(f"ap-a-{app}"), "s" * 20), f"ap-a-{app}-{'s' * 20}"
        )

    def test_a_stack_made_before_keeps_its_fitted_name(self):
        legacy = AppRef(
            "actionplatform-playground", "playground-web", "web-python-flask"
        )
        prefix = prefix_for(legacy, legacy.legacy_prefix)

        self.assertEqual(
            stack_name(prefix, "test"),
            "ap-actionplatform-playground-playground-web-we-3b2cd3-test",
        )

    def test_the_fitted_name_of_before_is_the_same_every_time(self):
        prefix = Prefix("ap-acme-shop-" + "a" * 40, legacy=True)

        self.assertEqual(stack_name(prefix, "s" * 30), stack_name(prefix, "s" * 30))
        self.assertLessEqual(len(stack_name(prefix, "s" * 30)), 60)


class ScopedTest(unittest.TestCase):
    def test_the_scope_follows_the_prefix_whole_within_the_given_limits(self):
        self.assertEqual(
            scoped(Prefix("ap-acme-web"), "production", (Limit("x", 22),)),
            "ap-acme-web-production",
        )

        with self.assertRaises(DeployError):
            scoped(Prefix("ap-acme-web"), "production", (Limit("x", 21),))


class WithinTest(unittest.TestCase):
    def test_the_first_limit_passed_is_named(self):
        limits = (Limit("short", 3), Limit("long", 5))

        with self.assertRaises(DeployError) as caught:
            within("abcdef", limits)

        self.assertIn("short limit of 3", str(caught.exception))

    def test_the_lambda_limits_cover_what_the_overlay_creates(self):
        self.assertEqual(
            {limit.resource for limit in LAMBDA_LIMITS},
            {
                "Lambda function name",
                "CloudFormation stack name",
                "HTTP API name",
                "CloudWatch log group name",
            },
        )


class LabelsTest(unittest.TestCase):
    def labels(self, **kwargs):
        return Labels(
            **{
                "ref": AppRef("acme", "shop", "orders"),
                "name": "ap-acme-orders-production",
                "scope": "production",
                "release": "1.4.0",
                "repository": "https://github.com/acme/orders",
                "prefix": "ap-acme-orders",
                **kwargs,
            }
        )

    def test_every_tag(self):
        self.assertEqual(
            self.labels().tags,
            {
                "Name": "ap-acme-orders-production",
                "action-platform:managed-by": "action-platform",
                "action-platform:release": "1.4.0",
                "action-platform:scope": "production",
                "action-platform:organization": "acme",
                "action-platform:project": "shop",
                "action-platform:app": "orders",
                "action-platform:repository": "https://github.com/acme/orders",
                "action-platform:prefix": "ap-acme-orders",
            },
        )

    def test_what_is_not_known_is_left_out(self):
        tags = self.labels(ref=None, repository="", prefix="").tags

        self.assertEqual(
            set(tags),
            {
                "Name",
                "action-platform:managed-by",
                "action-platform:release",
                "action-platform:scope",
            },
        )

    def test_the_description(self):
        self.assertEqual(
            self.labels().description,
            "orders (shop) · production · managed by Action Platform",
        )
        self.assertEqual(self.labels(ref=None).description, "")

    def test_the_repository_drops_credentials_and_what_a_tag_cannot_hold(self):
        self.assertEqual(
            repository_of("https://x-token:secret@github.com/acme/orders.git"),
            "https://github.com/acme/orders.git",
        )
        self.assertEqual(repository_of("https://github.com/acme/my repo"), "")
        self.assertEqual(repository_of(""), "")
