import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from cookiecutter.main import cookiecutter

OVERLAYS = Path(__file__).resolve().parents[1] / "apx_aws_lambda" / "overlays"
OVERLAY = OVERLAYS / "cloud" / "aws" / "lambda"
RUNTIMES = {
    "python": "python3.12",
    "node": "nodejs22.x",
    "go": "provided.al2023",
    "java": "java21",
    "kotlin": "java21",
    "ruby": "ruby3.3",
    "php": "provided.al2023",
    "rust": "provided.al2023",
    "csharp": "provided.al2023",
}


class OverlayTest(unittest.TestCase):
    def render(self, language: str) -> str:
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
            },
        )

        return (Path(out) / "template.yaml").read_text()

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
