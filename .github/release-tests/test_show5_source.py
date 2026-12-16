"""Verify the real distribution inventory, isolated installation and receipts."""

import hashlib
import io
import json
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import package_source
import stage_release_assets
import version_plan
import version_state
import version_receipt


class SourceDistributionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="show5-package-contract-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for name in package_source.inventory(ROOT) + [".release-policy.json"]:
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        shutil.copytree(ROOT / "scripts", self.root / "scripts", dirs_exist_ok=True)
        self.command("git", "init", "-q")
        # Short-lived fixtures must not leave a background Git writer racing
        # TemporaryDirectory cleanup after their foreground commands finish.
        self.command("git", "config", "gc.auto", "0")
        self.command("git", "config", "gc.autoDetach", "false")
        self.command("git", "config", "maintenance.auto", "false")
        self.command("git", "add", ".")
        self.command(
            "git",
            "-c",
            "user.name=Source fixture",
            "-c",
            "user.email=source@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "Synthetic source snapshot",
        )
        self.policy = json.loads((self.root / ".release-policy.json").read_text())
        self.base_version = version_state.base_version(ROOT, self.policy)

    def command(self, *args):
        return subprocess.check_output(
            args, cwd=self.root, text=True, stderr=subprocess.STDOUT
        )

    def freeze(self, channel):
        plan = version_plan.create_plan(
            self.base_version,
            channel,
            7,
            self.command("git", "rev-parse", "HEAD").strip(),
            self.policy,
            build_number=7,
        )
        (self.root / ".release-plan.json").write_text(json.dumps(plan))
        self.command(
            sys.executable,
            "scripts/version_plan.py",
            "scripts/version_state.py",
            "sync",
            "--plan",
            ".release-plan.json",
        )
        return plan

    def test_beta_and_rc_archive_versions_receipts_and_component_independence(self):
        independent = [
            "integrations/fcc-voice-backup/bridge.py",
            "integrations/fcc-voice-backup/cloud_speech.py",
            "integrations/show5-intercom/custom_components/show5_intercom/manifest.json",
        ]
        before = {name: (self.root / name).read_bytes() for name in independent}
        for channel, expected in (("beta", f"{self.base_version}-beta.7"), ("rc", self.base_version)):
            with self.subTest(channel=channel):
                (self.root / "SOURCE_VERSION").write_text(self.base_version + "\n")
                plan = self.freeze(channel)
                output = self.root / channel
                archive = package_source.build(self.root, self.base_version, channel, output)
                with tarfile.open(archive) as package:
                    self.assertEqual(
                        package.extractfile("ha-echo-show-5/SOURCE_VERSION")
                        .read()
                        .decode()
                        .strip(),
                        expected,
                    )
                staged = stage_release_assets.stage(
                    self.root, channel, [channel + "/*"]
                )
                inventory = [
                    {
                        "name": p.name,
                        "size": p.stat().st_size,
                        "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
                    }
                    for p in sorted(staged.iterdir())
                ]
                version_receipt.verify_receipts(staged, plan, inventory, self.policy)
                version_receipt.verify_declared_artifacts(staged, self.policy, plan)
                self.assertEqual(
                    before,
                    {name: (self.root / name).read_bytes() for name in independent},
                )

    def test_actual_extracted_sources_and_browser_resources_pass(self):
        self.freeze("rc")
        archive = package_source.build(self.root, self.base_version, "rc", self.root / "output")
        package_source.verify(archive, self.root)

    def test_extracted_documentation_is_complete_without_git(self):
        self.freeze("beta")
        archive = package_source.build(self.root, self.base_version, "beta", self.root / "docs-output")
        installed = package_source.unpack(archive, self.root, self.root / "docs-unpacked")
        command = [sys.executable, "scripts/check_docs.py", "--inventory"]
        result = subprocess.run(command, cwd=installed, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        # Catch an omitted full-size target even when its linked preview exists.
        (installed / "docs/assets/clock-screenshot.jpg").unlink()
        result = subprocess.run(command, cwd=installed, text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("clock-screenshot.jpg", result.stdout)

    def test_native_overlay_inputs_are_in_distribution(self):
        names = set(package_source.inventory(ROOT))
        required = set()
        for relative in (
            "integrations/vaca-announce/src",
            "integrations/vaca-wake-audio/src",
            "integrations/vaca-voice-feedback/src",
            "integrations/vaca-nearest/src",
            "integrations/show5-sip/vaca-bridge/src",
        ):
            for path in (ROOT / relative).rglob("*"):
                if path.is_file() and path.suffix in {".kt", ".java", ".py", ".txt", ".go"}:
                    required.add(path.relative_to(ROOT).as_posix())
        self.assertTrue(required)
        self.assertFalse(required - names, f"Missing native overlay inputs: {sorted(required - names)}")

    def test_archive_is_reproducible_and_excludes_local_state(self):
        self.freeze("beta")
        (self.root / "private").mkdir()
        (self.root / "private/example.local.json").write_text(
            '{"synthetic":"do not package"}'
        )
        first = package_source.build(self.root, self.base_version, "beta", self.root / "first")
        second = package_source.build(self.root, self.base_version, "beta", self.root / "second")
        self.assertEqual(first.read_bytes(), second.read_bytes())
        with tarfile.open(first) as package:
            self.assertFalse(any("/private/" in name for name in package.getnames()))
            self.assertTrue(
                all(
                    item.mtime == 0 and item.uid == 0 and item.gid == 0
                    for item in package
                )
            )

    def test_missing_and_linked_required_inputs_fail(self):
        path = self.root / "SOURCE_VERSION"
        path.unlink()
        with self.assertRaisesRegex(ValueError, "Missing, untracked or linked"):
            package_source.sources(self.root)
        path.symlink_to(self.root / "README.md")
        with self.assertRaisesRegex(ValueError, "Missing, untracked or linked"):
            package_source.sources(self.root)

    def test_inventory_rejects_traversal_and_duplicates(self):
        for names in (
            ["../outside", "SOURCE_VERSION", "release-files.json"],
            ["SOURCE_VERSION", "SOURCE_VERSION", "release-files.json"],
        ):
            with self.subTest(names=names):
                (self.root / "release-files.json").write_text(
                    json.dumps({"files": names})
                )
                with self.assertRaises(ValueError):
                    package_source.inventory(self.root)

    def test_changed_archive_fails_before_extraction(self):
        self.freeze("rc")
        archive = package_source.build(self.root, self.base_version, "rc", self.root / "output")
        with tarfile.open(archive, "w:gz") as package:
            entry = tarfile.TarInfo("ha-echo-show-5/SOURCE_VERSION")
            entry.size = 6
            package.addfile(entry, io.BytesIO(b"9.9.9\n"))
        destination = self.root / "unpacked"
        with self.assertRaisesRegex(ValueError, "membership differs"):
            package_source.unpack(archive, self.root, destination)
        self.assertFalse(destination.exists())


if __name__ == "__main__":
    unittest.main()
