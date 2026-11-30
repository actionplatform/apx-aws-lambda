import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from cookiecutter.main import cookiecutter

from apx_aws_lambda.spec import PARAMETERS

OVERLAYS = Path(__file__).resolve().parents[1] / "apx_aws_lambda" / "overlays"
OVERLAY = OVERLAYS / "cloud" / "aws" / "lambda"
RUNTIMES = {
    "python": "python3.14",
    "node": "nodejs26.x",
    "go": "provided.al2023",
    "java": "java25",
    "kotlin": "java25",
    "ruby": "ruby3.3",
    "php": "provided.al2023",
    "rust": "provided.al2023",
    "csharp": "provided.al2023",
}


class OverlayTest(unittest.TestCase):
    def render(self, language: str, runtime: str = "") -> str:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = cookiecutter(
            str(OVERLAY),
            no_input=True,
            output_dir=tmp.name,
            extra_context={
                "project_name": "demo",
                "language": language,
                "type": "web",
                "ci": "github",
                "runtime": runtime,
            },
        )

        return (Path(out) / "template.yaml").read_text(encoding="utf-8")

    def test_the_index_and_the_overlay_list_the_same_languages(self):
        index = json.loads((OVERLAYS / "index.json").read_text())
        context = json.loads((OVERLAY / "cookiecutter.json").read_text())

        self.assertEqual(index["clouds"][0]["languages"], context["language"])
        self.assertEqual(set(context["language"]), set(RUNTIMES))

    def test_every_language_gets_its_runtime(self):
        for language, runtime in RUNTIMES.items():
            with self.subTest(language=language):
                template = self.render(language)

                self.assertIn(f"Runtime: {runtime}", template)

                if runtime == "provided.al2023":
                    self.assertIn("Handler: bootstrap", template)
                    self.assertNotIn("AWS_LAMBDA_EXEC_WRAPPER", template)
                else:
                    self.assertIn("Handler: run.sh", template)
                    self.assertIn("AWS_LAMBDA_EXEC_WRAPPER: /opt/bootstrap", template)

    def test_the_project_runtime_replaces_the_default(self):
        template = self.render("python", "python3.12")

        self.assertIn("Runtime: python3.12", template)
        self.assertNotIn("python3.14", template)

    def test_the_api_and_its_domain_carry_every_label_and_the_function_its_description(
        self,
    ):
        template = self.render("python")

        self.assertEqual(
            template.count("action-platform:managed-by: action-platform"), 2
        )

        for key in (
            "Name",
            "action-platform:organization",
            "action-platform:project",
            "action-platform:app",
            "action-platform:scope",
            "action-platform:release",
            "action-platform:repository",
            "action-platform:prefix",
        ):
            with self.subTest(key=key):
                self.assertEqual(template.count(f"        {key}: !Ref "), 2)

        self.assertIn(
            "${ActionPlatformApp} (${ActionPlatformProject}) · ${Stage} · managed by Action Platform",
            template,
        )

    def test_the_template_declares_every_parameter_the_target_passes(self):
        template = self.render("node")

        for name in PARAMETERS:
            with self.subTest(name=name):
                self.assertIn(f"  {name}:\n    Type: String\n    Default: ''", template)

    def test_the_architecture_parameter_picks_the_function_arch_and_its_adapter(self):
        template = self.render("ruby")

        self.assertIn("  Architecture:\n    Type: String\n    Default: arm64", template)
        self.assertIn("AllowedValues: [arm64, x86_64]", template)
        self.assertIn("Architectures: [!Ref Architecture]", template)
        self.assertIn("IsArm64: !Equals [!Ref Architecture, arm64]", template)
        self.assertIn("layer:LambdaAdapterLayerArm64:25", template)
        self.assertIn("layer:LambdaAdapterLayerX86:25", template)

    def test_cfn_lint_leaves_the_runtime_list_to_the_runtime_checks(self):
        for language in ("node", "python", "go"):
            self.assertIn(
                "Metadata:\n  cfn-lint:\n    config:\n      ignore_checks:\n        - E3030\n",
                self.render(language),
            )
