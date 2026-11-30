import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from apx_aws_lambda.lambda_ import LambdaTarget


class RuntimesTest(unittest.TestCase):
    def test_each_language_lists_its_lambda_runtimes_with_their_deprecation(self):
        python = {r.id: r.deprecates for r in LambdaTarget.runtimes("python")}

        self.assertIn("python3.12", python)
        self.assertEqual(python["python3.12"].isoformat(), "2028-10-31")
        self.assertEqual(
            [r.id for r in LambdaTarget.runtimes("node")],
            ["nodejs22.x", "nodejs24.x", "nodejs26.x"],
        )
        self.assertEqual(
            [r.id for r in LambdaTarget.runtimes("go")], ["provided.al2023"]
        )
        self.assertEqual(LambdaTarget.runtimes("kotlin"), LambdaTarget.runtimes("java"))

    def test_a_language_the_overlay_does_not_deploy_has_none(self):
        self.assertEqual(LambdaTarget.runtimes("elixir"), [])


class PinTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_the_template_s_runtime_line_is_rewritten(self):
        (self.root / "template.yaml").write_text(
            "    Properties:\n      Runtime: python3.14\n      Handler: run.sh\n",
            encoding="utf-8",
        )

        self.assertEqual(
            LambdaTarget.pin_runtime(self.root, "python3.12"), ["template.yaml"]
        )
        self.assertEqual(
            (self.root / "template.yaml").read_text(encoding="utf-8"),
            "    Properties:\n      Runtime: python3.12\n      Handler: run.sh\n",
        )

    def test_nothing_changes_when_it_already_runs_it_or_there_is_no_template(self):
        self.assertEqual(LambdaTarget.pin_runtime(self.root, "python3.12"), [])

        (self.root / "template.yaml").write_text(
            "      Runtime: python3.12\n", encoding="utf-8"
        )

        self.assertEqual(LambdaTarget.pin_runtime(self.root, "python3.12"), [])


if __name__ == "__main__":
    unittest.main()
