import base64
import json
from pathlib import Path
import unittest
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
RENDERERS = (
    "transcriber/stem/delivery_renderer",
    "transcriber/enrichment/delivery_renderer",
    "research/stem/renderer",
)


class RendererLockfileTests(unittest.TestCase):
    def test_manifests_match_locks_and_native_platforms_are_retained(self):
        for directory in RENDERERS:
            with self.subTest(directory=directory):
                root = ROOT / directory
                manifest = json.loads((root / "package.json").read_bytes())
                raw = (root / "package-lock.json").read_bytes()
                self.assertNotIn(b"\r", raw)
                lock = json.loads(raw)
                self.assertEqual(lock["lockfileVersion"], 3)
                packages = lock["packages"]
                for field in ("name", "version", "dependencies", "engines"):
                    self.assertEqual(packages[""][field], manifest[field])
                for name, version in manifest["dependencies"].items():
                    self.assertEqual(packages[f"node_modules/{name}"]["version"], version)
                native = packages["node_modules/@resvg/resvg-js"]["optionalDependencies"]
                for suffix in ("linux-x64-gnu", "linux-arm64-gnu", "darwin-arm64", "win32-x64-msvc"):
                    self.assertIn(f"@resvg/resvg-js-{suffix}", native)
                for name, version in native.items():
                    package = packages[f"node_modules/{name}"]
                    self.assertTrue(package["optional"])
                    self.assertEqual(package["version"], version)
                    self.assertTrue(package["cpu"])
                    self.assertTrue(package["os"])
                for name, package in packages.items():
                    if not name:
                        continue
                    with self.subTest(package=name):
                        url = urlsplit(package["resolved"])
                        self.assertEqual((url.scheme, url.netloc), ("https", "registry.npmjs.org"))
                        self.assertFalse(url.query or url.fragment)
                        algorithm, digest = package["integrity"].split("-", 1)
                        self.assertEqual(algorithm, "sha512")
                        self.assertEqual(len(base64.b64decode(digest, validate=True)), 64)

    def test_production_docker_uses_locked_notation_dependencies(self):
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        dependency_stage = dockerfile.split("FROM python:", 1)[0]
        self.assertIn("transcriber/stem/delivery_renderer/package-lock.json", dependency_stage)
        self.assertIn("RUN npm ci --ignore-scripts --no-audit --no-fund --omit=dev", dependency_stage)
        self.assertNotIn("RUN npm install", dependency_stage)
        dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        self.assertGreater(
            dockerignore.index("!transcriber/stem/delivery_renderer/package-lock.json"),
            dockerignore.index("**/package-lock.json"),
        )


if __name__ == "__main__":
    unittest.main()
