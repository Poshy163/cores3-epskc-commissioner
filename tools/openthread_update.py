"""Resolve a published, stable upstream OpenThread release to a pinned Git commit."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.request import Request, urlopen


UPSTREAM = "https://github.com/openthread/openthread.git"
PIN_FILE = Path(__file__).with_name("openthread-pin.json")


def release_version(tag):
    match = re.fullmatch(r"v(\d{4})\.(0[1-9]|1[0-2])\.(0|[1-9]\d*)", tag)
    if not match:
        raise ValueError(f"expected a monthly stable OpenThread tag, got {tag!r}")
    return tuple(map(int, match.groups()))


def tag_commit(repository, tag):
    ref = f"refs/tags/{tag}"
    lines = subprocess.check_output(
        ["git", "ls-remote", "--exit-code", "--tags", repository, ref, ref + "^{}"],
        text=True, timeout=45,
    ).splitlines()
    refs = {}
    for line in lines:
        sha, name = line.split("\t")
        refs[name] = sha
    commit = refs.get(ref + "^{}", refs.get(ref, ""))
    if not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise ValueError(f"{repository} returned no commit for {tag}")
    return commit


def resolve(pin, release):
    if release["draft"] or release["prerelease"]:
        raise ValueError("upstream release is a draft or prerelease")
    tag = release["tag_name"]
    if release_version(tag) < release_version(pin["tag"]):
        raise ValueError(f"upstream release {tag} is older than the candidate pin")
    if pin["repository"] != UPSTREAM:
        raise ValueError(f"expected the upstream OpenThread repository at {UPSTREAM}")
    commit = tag_commit(UPSTREAM, tag)
    if tag == pin["tag"] and commit != pin["commit"]:
        raise ValueError(f"{tag} no longer matches the checked-in commit")
    return {"repository": UPSTREAM, "tag": tag, "commit": commit}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pinned", action="store_true",
                        help="validate the checked-in release instead of discovering the latest")
    args = parser.parse_args()
    pin = json.loads(PIN_FILE.read_bytes())
    release_version(pin["tag"])
    release_path = f"tags/{pin['tag']}" if args.pinned else "latest"
    url = f"https://api.github.com/repos/openthread/openthread/releases/{release_path}"
    headers = {"Accept": "application/vnd.github+json"}
    if os.environ.get("GH_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["GH_TOKEN"]
    with urlopen(Request(url, headers=headers), timeout=30) as response:
        release = json.load(response)
    if args.pinned and release["tag_name"] != pin["tag"]:
        raise ValueError("upstream returned the wrong release")
    print(json.dumps(resolve(pin, release), indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f"OpenThread release check failed: {error}")
