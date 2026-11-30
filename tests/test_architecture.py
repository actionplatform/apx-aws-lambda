import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from action_platform.core.context import Context

from apx_aws_lambda import architecture
from apx_aws_lambda.checks import ArchitectureCheck
from apx_aws_lambda.spec import Options, Spec

SAMCONFIG = """version = 0.1
[default.deploy.parameters]
stack_name = "shop-dev"
parameter_overrides = "Architecture=arm64 DomainName="
"""
DECLARED = """Parameters:
  Architecture:
    Type: String
    Default: arm64
Globals:
  Function:
    Architectures: [!Ref Architecture]
"""
FIXED = """Globals:
  Function:
    Architectures: [arm64]
"""


class ArchitectureTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        (self.root / "samconfig.toml").write_text(SAMCONFIG)
        patcher = mock.patch.object(architecture, "host", lambda: "x86_64")
        patcher.start()
        self.addCleanup(patcher.stop)

    def spec(self, language: str, template: str) -> Spec:
        (self.root / "platform.toml").write_text(
            f'[project]\nlanguage = "{language}"\n'
        )
        (self.root / "template.yaml").write_text(template)
        ctx = Context(
            repo_root=self.root, branch="develop", next_version="1.2.0", stage="dev"
        )

        return Spec.of(ctx, Options())

    def overrides(self, spec: Spec) -> list[str]:
        return spec.overrides[1].split()

    def test_ruby_and_node_deploy_on_the_build_host_arch(self):
        for language in ("ruby", "node"):
            with self.subTest(language=language):
                overrides = self.overrides(self.spec(language, DECLARED))

                self.assertIn("Architecture=x86_64", overrides)
                self.assertNotIn("Architecture=arm64", overrides)

    def test_other_languages_keep_the_template_arch(self):
        for language in ("python", "go", "java", "php", "rust", "csharp"):
            with self.subTest(language=language):
                spec = self.spec(language, DECLARED)

                self.assertIsNone(spec.architecture)
                self.assertNotIn("Architecture=x86_64", self.overrides(spec))

    def test_a_template_without_the_parameter_gets_no_override(self):
        spec = self.spec("ruby", FIXED)

        self.assertIsNone(spec.architecture)
        self.assertNotIn("Architecture=x86_64", self.overrides(spec))

    def test_readiness_skips_languages_that_cross_build(self):
        self.assertIsNone(ArchitectureCheck().run(self.spec("python", FIXED)))

    def test_readiness_passes_a_template_that_takes_the_parameter(self):
        check = ArchitectureCheck().run(self.spec("node", DECLARED))

        assert check is not None
        self.assertTrue(check.ok)

    def test_readiness_refuses_a_template_fixed_to_another_arch(self):
        check = ArchitectureCheck().run(self.spec("ruby", FIXED))

        assert check is not None
        self.assertFalse(check.ok)
        self.assertIn("arm64", check.detail)
        self.assertIn("x86_64", check.detail)
        self.assertIn("cloud set aws/lambda", check.fix or "")

    def test_readiness_passes_a_template_fixed_to_the_host_arch(self):
        check = ArchitectureCheck().run(
            self.spec("ruby", FIXED.replace("arm64", "x86_64"))
        )

        assert check is not None
        self.assertTrue(check.ok)

    def test_a_template_without_architectures_runs_on_x86_64(self):
        self.assertEqual(architecture.fixed("Resources: {}\n"), "x86_64")
