import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

STUBS = """
gh() {
  case "$*" in
    *git/ref/tags/*) echo "$TAG_OBJECT" ;;
    *repos/*owner.type*) echo "$OWNER_TYPE" ;;
    *repos/*visibility*) echo "$REPO_VISIBILITY" ;;
    *packages/container/*/versions*)
      if [ "$FAIL_LIST" = yes ]; then return 1; fi
      printf '%s\\n' "$EXISTING_TAGS" ;;
    *packages/container/*visibility*)
      if [ "$PACKAGE_VISIBILITY" = missing ]; then return 1; fi
      if [ -e published ]; then echo "$AFTER"; else echo "$PACKAGE_VISIBILITY"; fi ;;
    *) return 1 ;;
  esac
}
docker() {
  case "$*" in
    "buildx imagetools create "*) echo "$*" > published ;;
    "buildx imagetools inspect "*:latest*) echo "$LATEST_DIGEST" ;;
    "buildx imagetools inspect "*) echo "sha256:example" ;;
    "push "*) echo "$*" >> pushed ;;
    "load "*|"tag "*) return 0 ;;
    *) return 1 ;;
  esac
}
"""


class PublishTests(unittest.TestCase):
    def publish(self, tag, *, success=True, **settings):
        workflow = Path(".github/workflows/container.yml").read_text()
        script = workflow.split("- name: Publish tested images\n")[1].split("run: |\n", 1)[1]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for command in ("grep", "sort", "tail"):
                (root / command).symlink_to(shutil.which(command))
            result = subprocess.run(
                [shutil.which("bash"), "-eo", "pipefail", "-c", STUBS + textwrap.dedent(script)],
                env={
                    "PATH": directory,
                    "RUNNER_TEMP": directory,
                    "GITHUB_STEP_SUMMARY": str(root / "summary"),
                    "GITHUB_SHA": "a" * 40,
                    "REPOSITORY": "Example/Bridge",
                    "RELEASE_TAG": tag,
                    "TAG_OBJECT": "b" * 40,
                    "OWNER_TYPE": "User",
                    "REPO_VISIBILITY": "public",
                    "PACKAGE_VISIBILITY": "public",
                    "AFTER": "public",
                    "LATEST_DIGEST": "sha256:example",
                    "EXISTING_TAGS": "v0.1.0\nlatest\nv2.0.0-rc.1\nv0.9.9\nsha-abc-arm64",
                    **settings,
                },
                cwd=root,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
            if not (root / "published").exists():
                self.assertFalse((root / "pushed").exists())
                return ""
            return (root / "published").read_text()

    def test_only_newest_stable_version_updates_latest(self):
        for tag, latest in (
            ("v0.10.0", True),
            ("v0.9.9", True),
            ("v0.2.0", False),
            ("v2.0.0-rc.2", False),
        ):
            with self.subTest(tag=tag):
                command = self.publish(tag)
                self.assertIn(f"-t ghcr.io/example/bridge:{tag} ", command)
                self.assertEqual("-t ghcr.io/example/bridge:latest " in command, latest)
                self.assertIn("-t ghcr.io/example/bridge:sha-" + "a" * 40 + " ", command)
                for arch in ("amd64", "arm64"):
                    self.assertIn("ghcr.io/example/bridge:sha-" + "a" * 40 + "-" + arch, command)

    def test_private_package_with_private_repository(self):
        command = self.publish(
            "v1.0.0",
            OWNER_TYPE="Organization",
            REPO_VISIBILITY="private",
            PACKAGE_VISIBILITY="private",
            AFTER="private",
        )
        self.assertIn("ghcr.io/example/bridge:latest", command)

    def test_unsafe_visibility_and_failed_lookups_block_all_pushes(self):
        for change in (
            {"PACKAGE_VISIBILITY": "private"},
            {"REPO_VISIBILITY": "private"},
            {"PACKAGE_VISIBILITY": "missing"},
            {"REPO_VISIBILITY": "unknown", "PACKAGE_VISIBILITY": "unknown"},
            {"FAIL_LIST": "yes"},
        ):
            with self.subTest(change=change):
                self.assertEqual(self.publish("v1.0.0", success=False, **change), "")

    def test_unexpected_changes_after_publication_fail_verification(self):
        for change in ({"AFTER": "private"}, {"LATEST_DIGEST": "sha256:different"}):
            with self.subTest(change=change):
                self.assertTrue(self.publish("v1.0.0", success=False, **change))
