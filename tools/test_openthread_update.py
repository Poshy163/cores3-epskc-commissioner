"""Exercise the CI release selection and both targets' candidate verification."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from check_openthread_build import verify
from openthread_update import UPSTREAM, resolve, tag_commit


class ReleaseTests(unittest.TestCase):
    pin = {"repository": UPSTREAM, "tag": "v2026.12.0", "commit": "a" * 40}

    def release(self, tag, **kwargs):
        return {"tag_name": tag, "draft": False, "prerelease": False, **kwargs}

    def test_new_stable_release(self):
        new_sha = "b" * 40
        with patch("openthread_update.tag_commit", return_value=new_sha):
            self.assertEqual(resolve(self.pin, self.release("v2027.01.1")),
                             {**self.pin, "tag": "v2027.01.1", "commit": new_sha})

    def test_current_release(self):
        with patch("openthread_update.tag_commit", return_value=self.pin["commit"]):
            self.assertEqual(resolve(self.pin, self.release(self.pin["tag"])), self.pin)

    def test_reject_unpublished_and_older_versions(self):
        for release in (self.release("v2027.01.0", draft=True),
                        self.release("v2027.01.0", prerelease=True),
                        self.release("v2026.11.1"), self.release("main"),
                        self.release("v2026.13.0"), self.release("v2027.01.0-rc1")):
            with self.subTest(release=release), self.assertRaises(ValueError):
                resolve(self.pin, release)

    def test_reject_moved_tag(self):
        with patch("openthread_update.tag_commit", return_value="b" * 40), \
                self.assertRaisesRegex(ValueError, "no longer matches"):
            resolve(self.pin, self.release(self.pin["tag"]))

    def test_annotated_tags_resolve_to_commit(self):
        ref = "refs/tags/v2026.12.0"
        result = f"{'a'*40}\t{ref}\n{'b'*40}\t{ref}^{{}}\n"
        with patch("openthread_update.subprocess.check_output", return_value=result):
            self.assertEqual(tag_commit(UPSTREAM, self.pin["tag"]), "b" * 40)


class BuildTests(unittest.TestCase):
    def test_reject_fallback_on_either_target_and_wrong_radio_version(self):
        sha = "a" * 40
        with tempfile.TemporaryDirectory() as temp, \
                patch("check_openthread_build.subprocess.check_output", return_value=sha + "\n"):
            root = Path(temp).resolve()
            h2, s3 = root / "h2", root / "s3"
            for build in (h2, s3):
                build.mkdir()
                core = build / "cores3-openthread/key/openthread/openthread/src/core/mac.cpp"
                (build / "compile_commands.json").write_text(json.dumps([{"file": str(core)}]))
            (h2 / "rcp_version").write_text(f"OPENTHREAD/abc-{sha[:12]}+001122")
            verify(h2, s3, sha)
            (h2 / "rcp_version").write_text("old-radio")
            with self.assertRaisesRegex(ValueError, "H2 radio"):
                verify(h2, s3, sha)
            for build in (s3, h2):
                with self.subTest(build=build):
                    path = build / "compile_commands.json"
                    before = path.read_bytes()
                    fallback = root / "idf/components/openthread/openthread/src/core/mac.cpp"
                    path.write_text(json.dumps([{"file": str(fallback)}]))
                    with self.assertRaisesRegex(ValueError, "outside candidate staging"):
                        verify(h2, s3, sha)
                    path.write_bytes(before)


if __name__ == "__main__":
    unittest.main()
