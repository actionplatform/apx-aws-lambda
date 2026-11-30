import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from action_platform.core.context import Context
from action_platform.core.exception import DeployError

from apx_aws_lambda import health, native, shell
from apx_aws_lambda.lambda_ import LambdaTarget

SAMCONFIG = """version = 0.1
[default.deploy.parameters]
stack_name = "shop-dev"
region = "us-east-1"
"""
NODE = (
    '[project]\ntype = "web"\nstack = "node"\ntemplate = "fastify"\nlanguage = "node"\n'
)
PYTHON = '[project]\ntype = "web"\nstack = "python"\ntemplate = "fastapi"\nlanguage = "python"\n'


def package_lock(packages: dict) -> str:
    return json.dumps(
        {
            "name": "shop",
            "lockfileVersion": 3,
            "packages": {"": {"name": "shop", "hasInstallScript": True}, **packages},
        }
    )


FASTIFY = package_lock(
    {
        "node_modules/fastify": {"version": "5.0.0"},
        "node_modules/esbuild": {
            "version": "0.25.0",
            "dev": True,
            "hasInstallScript": True,
        },
        "node_modules/fsevents": {
            "version": "2.3.3",
            "dev": True,
            "optional": True,
            "hasInstallScript": True,
        },
    }
)
NATIVE = package_lock(
    {
        "node_modules/fastify": {"version": "5.0.0"},
        "node_modules/bcrypt": {"version": "5.1.1", "hasInstallScript": True},
        "node_modules/a/node_modules/@scope/addon": {
            "version": "1.0.0",
            "hasInstallScript": True,
        },
    }
)
PNPM = """lockfileVersion: '6.0'

dependencies:
  bcrypt:
    specifier: ^5.1.1
    version: 5.1.1

packages:

  /bcrypt@5.1.1:
    resolution: {integrity: sha512-x}
    requiresBuild: true
    dev: false

  /@parcel/watcher@2.4.1:
    resolution: {integrity: sha512-y}
    requiresBuild: true
    dev: true

  /fastify@5.0.0:
    resolution: {integrity: sha512-z}
    dev: false
"""


class LockfileTest(unittest.TestCase):
    def test_package_lock_names_production_packages_with_install_scripts(self):
        self.assertEqual(native.from_package_lock(NATIVE), ["@scope/addon", "bcrypt"])

    def test_package_lock_of_a_pure_js_app_has_none(self):
        self.assertEqual(native.from_package_lock(FASTIFY), [])

    def test_a_broken_package_lock_has_none(self):
        self.assertEqual(native.from_package_lock("{"), [])

    def test_pnpm_lock_names_production_packages_that_require_a_build(self):
        self.assertEqual(native.from_pnpm_lock(PNPM), ["bcrypt"])


class Files:
    def __init__(self, files: dict[str, str]) -> None:
        self.files = files

    def exists(self, path: str) -> bool:
        return path in self.files

    def read_text(self, path: str) -> str | None:
        return self.files.get(path)


def release(platform: str, lock: str) -> Context:
    ctx = Context(repo_root=Path("/nonexistent/release"), stage="dev")
    ctx.files = Files(
        {
            "samconfig.toml": SAMCONFIG,
            "template.yaml": "Resources: {}\n",
            "platform.toml": platform,
            "package-lock.json": lock,
        }
    )

    return ctx


class ReadinessTest(unittest.TestCase):
    def readiness(self, ctx: Context) -> dict:
        with mock.patch.multiple(
            shell, run=lambda *a, **k: "{}", require=lambda tool, hint: [tool]
        ):
            return {c.id: c for c in LambdaTarget().readiness(ctx)}

    def test_a_node_app_with_a_native_package_is_refused_naming_it(self):
        supported = self.readiness(release(NODE, NATIVE))["template.supported"]

        self.assertFalse(supported.ok)
        self.assertIn("bcrypt", supported.detail)
        self.assertIn("@scope/addon", supported.detail)
        self.assertIn("glibc", supported.detail)
        self.assertEqual(supported.fix, "deploy this app with docker")

    def test_a_pure_js_node_app_passes(self):
        checks = self.readiness(release(NODE, FASTIFY))

        self.assertTrue(checks["template.supported"].ok)
        self.assertTrue(checks["template.present"].ok)

    def test_another_language_is_not_read_for_node_addons(self):
        self.assertTrue(
            self.readiness(release(PYTHON, NATIVE))["template.supported"].ok
        )

    def test_preflight_refuses_with_the_reason(self):
        with (
            mock.patch.multiple(shell, require=lambda tool, hint: [tool]),
            self.assertRaises(DeployError) as caught,
        ):
            LambdaTarget().preflight(release(NODE, NATIVE))

        self.assertIn("bcrypt", str(caught.exception))


class BuiltArtifactTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(health, "get", lambda url: 200)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "samconfig.toml").write_text(SAMCONFIG)
        (self.root / "template.yaml").write_text("Resources: {}\n")
        (self.root / "platform.toml").write_text(NODE)
        self.calls: list[list[str]] = []

    def deploy(self, built: list[str]):
        def build(args, cwd=None, env=None):
            self.calls.append([Path(args[0]).name, *args[1:]])

            if args[1:2] == ["build"]:
                for path in built:
                    file = self.root / native.BUILD / "ApiFunction" / path
                    file.parent.mkdir(parents=True, exist_ok=True)
                    file.write_bytes(b"\x7fELF")

            return "{}"

        ctx = Context(
            repo_root=self.root, branch="develop", next_version="1.2.0", stage="dev"
        )

        with mock.patch.multiple(
            shell, run=build, require=lambda tool, hint: [f"/usr/bin/{tool}"]
        ):
            return LambdaTarget().deploy(ctx)

    def test_a_built_node_file_stops_the_deploy_before_sam_deploy(self):
        with self.assertRaises(DeployError) as caught:
            self.deploy(
                [
                    "node_modules/sharp/build/Release/sharp.node",
                    "node_modules/@img/sharp-linux-x64/lib/sharp.node",
                    "node_modules/fastify/index.js",
                ]
            )

        self.assertIn("@img/sharp-linux-x64, sharp", str(caught.exception))
        self.assertIn("deploy this app with docker", str(caught.exception))
        self.assertNotIn("deploy", [c[1] for c in self.calls if c[0] == "sam"])

    def test_a_pure_js_artifact_deploys(self):
        result = self.deploy(["node_modules/fastify/index.js"])

        self.assertTrue(result.ok)
        self.assertIn("deploy", [c[1] for c in self.calls if c[0] == "sam"])
