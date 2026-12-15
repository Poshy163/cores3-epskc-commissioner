"""Report newer releases of the firmware dependencies that Dependabot cannot read.

Dependabot has no ESP-IDF component manager support and does not look inside
Dockerfile RUN lines, so it never sees what the firmware is built from. This
script compares, using only the standard library:

* every ESP Component Registry package in dependencies.lock with the registry.
  The constraints recorded in the lock separate updates that a lockfile
  refresh (`idf.py update-dependencies`) picks up from versions that a pin in
  main/idf_component.yml or another package's constraint holds back;
* the ESP-IDF release that main/idf_component.yml pins with ESP-IDF's stable
  releases;
* the Mbed TLS tag that tools/Dockerfile clones with releases on its line.

It prints a Markdown report. With --github-output it also writes `actionable`
(how many updates can be applied) and `fingerprint` (which ones) for the
Firmware dependency check workflow.
"""

import argparse
from dataclasses import dataclass, field
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import quote
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
REGISTRY_API = "https://components.espressif.com/api/components/"
GITHUB_API = "https://api.github.com/repos/"
VERSION_RE = re.compile(r"v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:-([0-9A-Za-z.-]+))?(?:~(\d+))?")
CLAUSE_RE = re.compile(r"(\^|~|==|!=|>=|<=|>|<|=)?\s*(\S+)")
MBEDTLS_TAG_RE = re.compile(r"--branch\s+mbedtls-(\d+\.\d+\.\d+)")


# A small reader for the block YAML that idf_component.yml and
# dependencies.lock use: nested mappings, block sequences and plain or quoted
# scalars. Flow collections and multi-line scalars are not supported.
def load_yaml(text):
    lines = []
    for raw in text.splitlines():
        content = raw.strip()
        if content and not content.startswith("#"):
            lines.append([len(raw) - len(raw.lstrip(" ")), content])
    if not lines:
        return {}
    value, end = _yaml_block(lines, 0, lines[0][0])
    if end != len(lines):
        raise ValueError(f"unexpected indentation near {lines[end][1]!r}")
    return value


def _yaml_scalar(text):
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] == "'":
        return text[1:-1].replace("''", "'")
    if len(text) >= 2 and text[0] == text[-1] == '"':
        return text[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return text


def _yaml_key_value(content):
    match = re.match(r"""((?:'[^']*'|"[^"]*"|[^:'"])+?):(?:\s+(.*))?$""", content)
    if not match:
        return None
    return _yaml_scalar(match.group(1)), match.group(2) or ""


def _yaml_block(lines, pos, indent):
    if lines[pos][1] == "-" or lines[pos][1].startswith("- "):
        return _yaml_sequence(lines, pos, indent)
    return _yaml_mapping(lines, pos, indent)


def _yaml_sequence(lines, pos, indent):
    items = []
    while pos < len(lines) and lines[pos][0] == indent and (
            lines[pos][1] == "-" or lines[pos][1].startswith("- ")):
        content = lines[pos][1][1:].strip()
        if not content:
            value, pos = _yaml_block(lines, pos + 1, lines[pos + 1][0])
        elif _yaml_key_value(content):
            # "- key: value" starts a mapping two columns in.
            lines[pos] = [indent + 2, content]
            value, pos = _yaml_mapping(lines, pos, indent + 2)
        else:
            value, pos = _yaml_scalar(content), pos + 1
        items.append(value)
    return items, pos


def _yaml_mapping(lines, pos, indent):
    result = {}
    while pos < len(lines) and lines[pos][0] == indent and not lines[pos][1].startswith("- "):
        parsed = _yaml_key_value(lines[pos][1])
        if not parsed:
            raise ValueError(f"expected 'key: value', got {lines[pos][1]!r}")
        key, rest = parsed
        pos += 1
        if rest:
            result[key] = _yaml_scalar(rest)
        elif pos < len(lines) and lines[pos][0] > indent:
            result[key], pos = _yaml_block(lines, pos, lines[pos][0])
        elif pos < len(lines) and lines[pos][0] == indent and lines[pos][1].startswith("- "):
            result[key], pos = _yaml_sequence(lines, pos, indent)
        else:
            result[key] = None
    return result, pos


# Versions follow the component manager: semantic versions with an optional
# "~N" revision ("1.2.0~1" republishes 1.2.0) and constraints in the
# semantic_version "simple" syntax (^, ~, wildcards, comparisons, commas).
def parse_version(text):
    match = VERSION_RE.fullmatch(str(text).strip())
    if not match:
        raise ValueError(f"unsupported version {text!r}")
    major, minor, patch, prerelease, revision = match.groups()
    return (int(major), int(minor or 0), int(patch or 0)), prerelease or "", int(revision or 0)


def version_key(text):
    release, prerelease, revision = parse_version(text)
    # A prerelease sorts before the release it leads up to.
    return release, (0, prerelease) if prerelease else (1, ""), revision


def is_prerelease(text):
    return bool(parse_version(text)[1])


def _caret_upper(release, given):
    major, minor, patch = release
    if major or given == 1:
        return major + 1, 0, 0
    if minor or given == 2:
        return 0, minor + 1, 0
    return 0, 0, patch + 1


def satisfies(version, spec):
    release, prerelease, _ = parse_version(version)
    key = version_key(version)
    for clause in str(spec).split(","):
        clause = clause.strip()
        if clause in ("", "*"):
            continue
        match = CLAUSE_RE.fullmatch(clause)
        if not match:
            raise ValueError(f"unsupported version constraint {spec!r}")
        operator, target = match.group(1) or "==", match.group(2)
        if target.endswith("*"):
            if operator not in ("==", "="):
                raise ValueError(f"unsupported version constraint {spec!r}")
            fixed = tuple(int(part) for part in target.split(".") if part != "*")
            if release[:len(fixed)] != fixed or prerelease:
                return False
            continue
        given = len(re.split(r"[-~]", target.lstrip("v"))[0].split("."))
        target_release, target_prerelease, target_revision = parse_version(target)
        if operator == "^":
            ok = target_release <= release < _caret_upper(target_release, given)
        elif operator == "~":
            upper = (target_release[0] + 1, 0, 0) if given == 1 else \
                (target_release[0], target_release[1] + 1, 0)
            ok = target_release <= release < upper
        elif operator in ("==", "=", "!="):
            same = release == target_release and prerelease == target_prerelease and (
                not target_revision or parse_version(version)[2] == target_revision)
            ok = same if operator != "!=" else not same
        else:
            target_key = version_key(target)
            ok = {">=": key >= target_key, "<=": key <= target_key,
                  ">": key > target_key, "<": key < target_key}[operator]
        if not ok:
            return False
    return True


def _rule_atom(atom, target, idf_version):
    atom = atom.strip()
    match = re.fullmatch(r"idf_version\s*(>=|<=|==|!=|>|<)\s*(\S+)", atom)
    if match:
        return satisfies(idf_version, match.group(1) + match.group(2))
    match = re.fullmatch(r"target\s+(not\s+in|in)\s*\[(.*)\]", atom)
    if match:
        names = {_yaml_scalar(name) for name in match.group(2).split(",") if name.strip()}
        return (target in names) != match.group(1).startswith("not")
    match = re.fullmatch(r"target\s*(==|!=)\s*(\S+)", atom)
    if match:
        return (target == _yaml_scalar(match.group(2))) == (match.group(1) == "==")
    return None   # Kconfig values and anything else this report cannot evaluate


def rule_holds(expression, target, idf_version):
    """Evaluate a manifest `if` with three-valued logic: True, False or None."""
    alternatives = []
    for alternative in str(expression).split("||"):
        atoms = [_rule_atom(atom, target, idf_version) for atom in alternative.split("&&")]
        alternatives.append(False if False in atoms else None if None in atoms else True)
    return True if True in alternatives else None if None in alternatives else False


def dependency_active(dependency, target, idf_version):
    """A dependency edge constrains the graph unless one of its rules is known false."""
    for rule in dependency.get("rules") or []:
        if rule_holds(rule.get("if", ""), target, idf_version) is False:
            return False
    return True


@dataclass
class Finding:
    name: str
    current: str
    available: str
    released: str = ""
    how: str = ""
    actionable: bool = True
    note: str = ""


@dataclass
class Report:
    target: str
    idf_version: str
    checked: int = 0
    findings: list = field(default_factory=list)

    @property
    def actionable(self):
        return [item for item in self.findings if item.actionable]

    @property
    def fingerprint(self):
        names = sorted(f"{item.name}@{item.available}" for item in self.actionable)
        return hashlib.sha256("\n".join(names).encode()).hexdigest()[:16] if names else ""


def fetch_json(url):
    headers = {"Accept": "application/json", "User-Agent": "firmware-dependency-check"}
    if url.startswith("https://api.github.com/") and os.environ.get("GH_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["GH_TOKEN"]
    with urlopen(Request(url, headers=headers), timeout=30) as response:
        return json.load(response)


def manifest_pins(manifest):
    """Return the manifest's direct pins and its overrides, each as {name: version}."""
    direct = {name: spec.get("version") if isinstance(spec, dict) else spec
              for name, spec in (manifest.get("dependencies") or {}).items()}
    overrides = {}
    for override in manifest.get("overrides") or []:
        for name, details in override.items():
            overrides[name] = (details or {}).get("with", {}).get(name, {}).get("version")
    return direct, overrides


def release_blocker(release, report, packages, direct, overrides):
    """Why a newer registry release cannot join this graph, or None if it can.

    It cannot when it needs another ESP-IDF, or when one of its dependencies is
    held at a version it rejects by a direct pin (an override always wins).
    """
    for dependency in release.get("dependencies") or []:
        if not dependency_active(dependency, report.target, report.idf_version):
            continue
        spec = dependency.get("spec") or "*"
        if dependency.get("source") == "idf":
            if not satisfies(report.idf_version, spec):
                return f"needs ESP-IDF `{spec}`"
            continue
        name = f"{dependency.get('namespace')}/{dependency.get('name')}"
        if name in direct and name not in overrides and name in packages and \
                not satisfies(packages[name]["version"], spec):
            return f"needs `{name}` `{spec}`, pinned at {packages[name]['version']}"
    return None


def check_components(report, manifest, lock, fetch):
    direct, overrides = manifest_pins(manifest)
    packages = lock.get("dependencies") or {}
    for name, entry in sorted(packages.items()):
        if (entry.get("source") or {}).get("type") != "service":
            continue
        report.checked += 1
        current = entry["version"]
        constraints = []
        if name not in overrides:
            for dependent, details in packages.items():
                for dependency in details.get("dependencies") or []:
                    if dependency.get("name") == name and \
                            dependency_active(dependency, report.target, report.idf_version):
                        constraints.append((dependent, str(dependency.get("version", "*"))))

        compatible, blocked = [], []
        for release in fetch(REGISTRY_API + quote(name, safe="/")).get("versions", []):
            version = release.get("version", "")
            if release.get("yanked_at") or not VERSION_RE.fullmatch(version) or \
                    is_prerelease(version) or version_key(version) <= version_key(current):
                continue
            targets = release.get("targets") or []
            if targets and report.target not in targets:
                continue
            released = (release.get("created_at") or "")[:10]
            reason = release_blocker(release, report, packages, direct, overrides)
            (blocked if reason else compatible).append((version, released, reason))
        compatible.sort(key=lambda item: version_key(item[0]))
        blocked.sort(key=lambda item: version_key(item[0]))

        if compatible and (name in direct or name in overrides):
            version, released, _ = compatible[-1]
            report.findings.append(Finding(name, current, version, released,
                                           "raise the pin in `main/idf_component.yml`"))
        elif compatible:
            allowed = [item for item in compatible
                       if all(satisfies(item[0], spec) for _, spec in constraints)]
            if allowed:
                version, released, _ = allowed[-1]
                report.findings.append(Finding(name, current, version, released,
                                               "refresh the lock: `idf.py update-dependencies`"))
            newest, released, _ = compatible[-1]
            if not allowed or newest != allowed[-1][0]:
                blockers = ", ".join(f"`{dependent}` requires `{spec}`" for dependent, spec in constraints
                                     if not satisfies(newest, spec))
                report.findings.append(Finding(name, current, newest, released, actionable=False,
                                               note=blockers or "held back by the solver"))
        if blocked and (not compatible or version_key(blocked[-1][0]) > version_key(compatible[-1][0])):
            version, released, reason = blocked[-1]
            report.findings.append(Finding(name, current, version, released, actionable=False,
                                           note=reason))


def stable_releases(fetch, repository, tag_pattern):
    found = []
    for release in fetch(GITHUB_API + repository + "/releases?per_page=100"):
        match = re.fullmatch(tag_pattern, release.get("tag_name", ""))
        if match and not release.get("draft") and not release.get("prerelease"):
            found.append((parse_version(match.group(1))[0], release.get("published_at", "")[:10]))
    return sorted(found)


def dotted(release):
    return ".".join(map(str, release))


def check_idf(report, fetch):
    pinned = parse_version(report.idf_version)[0]
    releases = [item for item in stable_releases(fetch, "espressif/esp-idf", r"v(\d+\.\d+(?:\.\d+)?)")
                if item[0] > pinned]
    same_line = [item for item in releases if item[0][:2] == pinned[:2]]
    if same_line:
        report.findings.append(Finding("ESP-IDF", report.idf_version, dotted(same_line[-1][0]),
                                       same_line[-1][1], "bump every ESP-IDF pin (manifests, CI, build scripts)"))
    if releases and releases[-1][0][:2] != pinned[:2]:
        report.findings.append(Finding("ESP-IDF", report.idf_version, dotted(releases[-1][0]),
                                       releases[-1][1], "new release line: check ESP-Matter support first"))


def check_mbedtls(report, dockerfile_text, fetch):
    match = MBEDTLS_TAG_RE.search(dockerfile_text)
    if not match:
        raise ValueError("tools/Dockerfile no longer clones a mbedtls-X.Y.Z tag")
    pinned = parse_version(match.group(1))[0]
    releases = [item for item in stable_releases(fetch, "Mbed-TLS/mbedtls", r"mbedtls-(\d+\.\d+\.\d+)")
                if item[0] > pinned]
    same_line = [item for item in releases if item[0][:2] == pinned[:2]]
    name = "Mbed TLS (desktop commissioner)"
    if same_line:
        report.findings.append(Finding(name, dotted(pinned), dotted(same_line[-1][0]), same_line[-1][1],
                                       "update the tag and commit check in `tools/Dockerfile`"))
    newer_lines = [item for item in releases if item[0][:2] > pinned[:2]]
    if newer_lines:
        report.findings.append(Finding(name, dotted(pinned), dotted(newer_lines[-1][0]), newer_lines[-1][1],
                                       actionable=False,
                                       note=f"newer than the {pinned[0]}.{pinned[1]} line the image tracks"))


def render(report, date):
    out = ["## Firmware dependency check", "",
           f"Checked {report.checked} ESP Component Registry packages ({report.target}, "
           f"ESP-IDF {report.idf_version}), ESP-IDF releases and the desktop commissioner's "
           f"Mbed TLS tag on {date}.", ""]
    actionable = report.actionable
    if actionable:
        out += [f"### Updates to apply ({len(actionable)})", "",
                "| Dependency | Current | Available | Released | How |",
                "|---|---|---|---|---|"]
        out += [f"| {item.name} | {item.current} | **{item.available}** | {item.released} | {item.how} |"
                for item in actionable]
    else:
        out.append("Everything that can be updated is current.")
    held = [item for item in report.findings if not item.actionable]
    if held:
        out += ["", "### Held back", ""]
        out += [f"- {item.name} {item.available} ({item.released}): {item.note}" for item in held]
    out += ["", "Dependabot covers GitHub Actions, the esptool requirement and the Debian base image. "
            "OpenThread has its own release-candidate workflow.",
            f"<!-- fingerprint: {report.fingerprint} -->"]
    return "\n".join(out) + "\n"


def build_report(fetch=fetch_json, root=ROOT):
    manifest = load_yaml((root / "main/idf_component.yml").read_text(encoding="utf-8"))
    lock = load_yaml((root / "dependencies.lock").read_text(encoding="utf-8"))
    idf_version = (lock.get("dependencies") or {}).get("idf", {}).get("version")
    pinned_idf = ((manifest.get("dependencies") or {}).get("idf") or {}).get("version")
    if not idf_version or idf_version != pinned_idf:
        raise ValueError(f"dependencies.lock resolves ESP-IDF {idf_version}, the manifest pins {pinned_idf}")
    report = Report(target=lock.get("target", ""), idf_version=idf_version)
    check_components(report, manifest, lock, fetch)
    check_idf(report, fetch)
    check_mbedtls(report, (root / "tools/Dockerfile").read_text(encoding="utf-8"), fetch)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--markdown", type=Path, help="also write the report to this file")
    parser.add_argument("--github-output", type=Path, help="append actionable= and fingerprint= here")
    parser.add_argument("--date", default=None, help="date shown in the report (default: today, UTC)")
    args = parser.parse_args()
    date = args.date or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    report = build_report()
    text = render(report, date)
    sys.stdout.write(text)
    if args.markdown:
        args.markdown.write_text(text, encoding="utf-8")
    if args.github_output:
        with args.github_output.open("a", encoding="utf-8") as output:
            output.write(f"actionable={len(report.actionable)}\nfingerprint={report.fingerprint}\n")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError) as error:
        sys.exit(f"Firmware dependency check failed: {error}")
