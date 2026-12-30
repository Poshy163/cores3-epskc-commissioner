"""Check the firmware dependency report offline against fixed registry and release data."""

from pathlib import Path
import tempfile
import unittest

import component_updates as cu

ROOT = Path(__file__).resolve().parents[1]

MANIFEST = """\
dependencies:
  idf:
    version: "6.1.1"
  espressif/board:
    version: "1.0.0"
overrides:
  - espressif/video:
      with:
        espressif/video:
          version: "2.6.0"
      reason: "Newer driver than the board's ~2.0."
"""

LOCK = """\
dependencies:
  espressif/board:
    dependencies:
    - name: espressif/video
      require: public
      version: ~2.0
    - name: espressif/port
      require: public
      version: ^2
    source:
      registry_url: https://components.espressif.com/
      type: service
    version: 1.0.0
  espressif/port:
    dependencies:
    - name: idf
      require: private
      version: '>=5.2'
    source:
      type: service
    version: 2.9.2
  espressif/sccb:
    source:
      type: service
    version: 1.0.0
  espressif/video:
    dependencies:
    - name: espressif/sccb
      require: private
      rules:
      - if: idf_version >= 6.1
      version: 1.0.*
    - name: espressif/h264
      require: private
      rules:
      - if: target in [esp32p4]
      version: 1.4.*
    source:
      type: service
    version: 2.6.0
  idf:
    source:
      type: idf
    version: 6.1.1
direct_dependencies:
- espressif/board
- idf
target: esp32s3
version: 3.0.0
"""

DOCKERFILE = "RUN git clone --depth 1 --branch mbedtls-4.1.2 https://github.com/Mbed-TLS/mbedtls.git\n"


def release(version, created="2026-12-01", idf=">=5.0", targets=(), yanked=None, depends=()):
    dependencies = [{"source": "idf", "spec": idf, "rules": []}] if idf else []
    for name, spec in depends:
        namespace, short = name.split("/")
        dependencies.append({"source": "service", "namespace": namespace, "name": short,
                             "spec": spec, "rules": []})
    return {"version": version, "created_at": created + "T00:00:00+00:00", "targets": list(targets),
            "yanked_at": yanked, "dependencies": dependencies}


REGISTRY = {
    # A pinned direct dependency: newer releases need a manifest change.
    "espressif/board": [release("1.1.0", "2026-12-03"), release("1.0.0")],
    # A transitive dependency: the lock refresh takes the newest allowed patch.
    "espressif/port": [release("3.0.0", "2026-12-09"), release("2.9.3", "2026-12-08"),
                       release("2.9.4", yanked="2026-12-09"), release("2.10.0-beta1"),
                       release("2.9.2")],
    # 1.1.0 is excluded by video's 1.0.* rule on ESP-IDF 6.1; 1.0.1 is allowed.
    "espressif/sccb": [release("1.1.0", "2026-12-10"), release("1.0.1", "2026-12-10"),
                       release("1.0.0")],
    # Overridden: only the override pin applies. 2.7.0 needs a newer ESP-IDF,
    # 2.6.1 does not support this target, and 2.6.2 needs a newer pinned board.
    "espressif/video": [release("2.7.0", "2026-12-12", idf=">=6.2"),
                        release("2.6.2", "2026-12-11", depends=[("espressif/board", "^2")]),
                        release("2.6.1", targets=["esp32p4"]), release("2.6.0")],
}

GITHUB = {
    "espressif/esp-idf": [
        {"tag_name": "v6.2-beta1", "prerelease": True, "published_at": "2026-12-08T00:00:00Z"},
        {"tag_name": "v6.1.2", "published_at": "2026-12-14T00:00:00Z"},
        {"tag_name": "v6.1.1", "published_at": "2026-11-16T00:00:00Z"},
        {"tag_name": "v5.5.6", "published_at": "2026-10-16T00:00:00Z"},
        {"tag_name": "v6.1", "published_at": "2026-08-27T00:00:00Z"},
    ],
    "Mbed-TLS/mbedtls": [
        {"tag_name": "mbedtls-4.3.0", "published_at": "2026-11-16T00:00:00Z"},
        {"tag_name": "mbedtls-4.1.2", "published_at": "2026-11-16T00:00:00Z"},
        {"tag_name": "mbedtls-3.6.8", "published_at": "2026-11-16T00:00:00Z"},
        {"tag_name": "mbedtls-4.1.3", "draft": True, "published_at": "2026-12-01T00:00:00Z"},
    ],
}


def fake_fetch(url):
    if url.startswith(cu.REGISTRY_API):
        return {"versions": REGISTRY[url[len(cu.REGISTRY_API):]]}
    repository = url[len(cu.GITHUB_API):].split("/releases")[0]
    return GITHUB[repository]


class VersionTests(unittest.TestCase):
    def test_constraints(self):
        cases = [
            ("2.9.3", "^2", True), ("3.0.0", "^2", False), ("2.2.0", "^2.2", True),
            ("0.1.9", "^0.1.4", True), ("0.2.0", "^0.1.4", False), ("0.0.4", "^0.0.3", False),
            ("1.5.9", "~1.5", True), ("1.6.0", "~1.5", False), ("2.7.5", "~2.7.0", True),
            ("1.0.1", "1.0.*", True), ("1.1.0", "1.0.*", False), ("0.9.0", "0.*", True),
            ("2.7.0", "2.7.0", True), ("2.7.1", "2.7.0", False), ("2.7.0~1", "==2.7.0", True),
            ("9.6.0~1", ">=8,<10", True), ("10.0.0", ">=8,<10", False), ("1.7.19~2", "^1.7.19", True),
            ("6.1.1", ">=6.1", True), ("6.0.3", ">=6.1", False), ("1.2.3", "*", True),
            ("2.0.0-beta5", "^1.5", False), ("1.2.0", "!=1.2.0", False),
        ]
        for version, spec, expected in cases:
            with self.subTest(version=version, spec=spec):
                self.assertIs(cu.satisfies(version, spec), expected)

    def test_ordering(self):
        ordered = ["1.2.0-beta1", "1.2.0", "1.2.0~1", "1.2.0~2", "1.2.1", "1.10.0"]
        self.assertEqual(sorted(reversed(ordered), key=cu.version_key), ordered)

    def test_rules(self):
        self.assertIs(cu.rule_holds("idf_version >= 6.1", "esp32s3", "6.1.1"), True)
        self.assertIs(cu.rule_holds("target in [esp32p4]", "esp32s3", "6.1.1"), False)
        self.assertIs(cu.rule_holds('target not in ["linux"]', "esp32s3", "6.1.1"), True)
        self.assertIs(cu.rule_holds("idf_version >=5.5 && $CONFIG{LV_USE_PNG} == True",
                                    "esp32s3", "6.1.1"), None)
        self.assertIs(cu.rule_holds("idf_version <5.0 && $CONFIG{X} == True", "esp32s3", "6.1.1"), False)
        self.assertIs(cu.rule_holds("target == esp32p4 || idf_version >= 6.0", "esp32s3", "6.1.1"), True)


class ProjectFileTests(unittest.TestCase):
    def test_reads_this_projects_manifest_and_lock(self):
        manifest = cu.load_yaml((ROOT / "main/idf_component.yml").read_text(encoding="utf-8"))
        lock = cu.load_yaml((ROOT / "dependencies.lock").read_text(encoding="utf-8"))
        direct, overrides = cu.manifest_pins(manifest)
        self.assertEqual(direct["idf"], lock["dependencies"]["idf"]["version"])
        self.assertIn("espressif/esp_matter", direct)
        self.assertIn("espressif/esp_video", overrides)
        for name, version in overrides.items():
            with self.subTest(override=name):
                self.assertEqual(version, lock["dependencies"][name]["version"])
        self.assertEqual(lock["target"], "esp32s3")
        self.assertEqual(sorted(lock["direct_dependencies"]), sorted(direct))
        for name, entry in lock["dependencies"].items():
            with self.subTest(component=name):
                cu.parse_version(entry["version"])
                for dependency in entry.get("dependencies") or []:
                    cu.satisfies("1.0.0", dependency["version"])
                    for rule in dependency.get("rules") or []:
                        cu.rule_holds(rule["if"], "esp32s3", "6.1.1")


class ReportTests(unittest.TestCase):
    def build(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "main").mkdir()
            (root / "tools").mkdir()
            (root / "main/idf_component.yml").write_text(MANIFEST, encoding="utf-8")
            (root / "dependencies.lock").write_text(LOCK, encoding="utf-8")
            (root / "tools/Dockerfile").write_text(DOCKERFILE, encoding="utf-8")
            return cu.build_report(fetch=fake_fetch, root=root)

    def test_classifies_every_kind_of_update(self):
        report = self.build()
        found = {(item.name, item.available): item for item in report.findings}
        self.assertEqual(report.checked, 4)
        self.assertIn("raise the pin", found["espressif/board", "1.1.0"].how)
        self.assertIn("update-dependencies", found["espressif/port", "2.9.3"].how)
        self.assertIn("update-dependencies", found["espressif/sccb", "1.0.1"].how)
        self.assertIn("6.1.2", [item.available for item in report.actionable if item.name == "ESP-IDF"])
        actionable = sorted((item.name, item.available) for item in report.actionable)
        self.assertEqual(actionable, [("ESP-IDF", "6.1.2"), ("espressif/board", "1.1.0"),
                                      ("espressif/port", "2.9.3"), ("espressif/sccb", "1.0.1")])
        held = {(item.name, item.available): item.note for item in report.findings if not item.actionable}
        self.assertEqual(held["espressif/port", "3.0.0"], "`espressif/board` requires `^2`")
        self.assertEqual(held["espressif/sccb", "1.1.0"], "`espressif/video` requires `1.0.*`")
        self.assertEqual(held["espressif/video", "2.7.0"], "needs ESP-IDF `>=6.2`")
        self.assertIn("4.1 line", held["Mbed TLS (desktop commissioner)", "4.3.0"])
        # Yanked, prerelease, other-target and draft releases never appear.
        versions = {item.available for item in report.findings}
        self.assertFalse(versions & {"2.9.4", "2.10.0-beta1", "2.6.1", "4.1.3", "6.2"})

    def test_pinned_dependency_blocks_a_release(self):
        lock = cu.load_yaml(LOCK)
        direct, overrides = cu.manifest_pins(cu.load_yaml(MANIFEST))
        report = cu.Report(target="esp32s3", idf_version="6.1.1")
        reason = cu.release_blocker(REGISTRY["espressif/video"][1], report, lock["dependencies"],
                                    direct, overrides)
        self.assertEqual(reason, "needs `espressif/board` `^2`, pinned at 1.0.0")

    def test_report_and_fingerprint(self):
        report = self.build()
        text = cu.render(report, "2026-12-15")
        self.assertIn("### Updates to apply (4)", text)
        self.assertIn("| espressif/port | 2.9.2 | **2.9.3** | 2026-12-08 |", text)
        self.assertIn(f"<!-- fingerprint: {report.fingerprint} -->", text)
        before = report.fingerprint
        report.findings.reverse()
        self.assertEqual(report.fingerprint, before)
        report.findings = [item for item in report.findings if not item.actionable]
        self.assertEqual(report.fingerprint, "")
        self.assertIn("Everything that can be updated is current.", cu.render(report, "2026-12-15"))

    def test_lock_and_manifest_must_agree_on_esp_idf(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "main").mkdir()
            (root / "tools").mkdir()
            (root / "main/idf_component.yml").write_text(MANIFEST.replace("6.1.1", "6.1.2"), encoding="utf-8")
            (root / "dependencies.lock").write_text(LOCK, encoding="utf-8")
            (root / "tools/Dockerfile").write_text(DOCKERFILE, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "ESP-IDF"):
                cu.build_report(fetch=fake_fetch, root=root)


if __name__ == "__main__":
    unittest.main()
