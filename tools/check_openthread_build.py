"""Verify both targets compiled the pinned OpenThread source and H2 reports its SHA."""

import json
from pathlib import Path
import subprocess
import sys


def check_target(build, commit):
    # IDF writes absolute input paths in each target's compilation database.
    commands = json.loads((build / "compile_commands.json").read_bytes())
    roots = set()
    for command in commands:
        path = Path(command["file"]).as_posix()
        prefix, match, _ = path.partition("/openthread/openthread/src/core/")
        if match:
            roots.add(Path(prefix) / "openthread/openthread")
    if len(roots) != 1:
        raise ValueError(f"{build}: expected one OpenThread core source, got {roots}")
    core = roots.pop().resolve()
    if not core.is_relative_to((build / "cores3-openthread").resolve()):
        raise ValueError(f"{build}: compiler selected {core} outside candidate staging")
    head = subprocess.check_output(["git", "-C", str(core), "rev-parse", "HEAD"], text=True).strip()
    if head != commit:
        raise ValueError(f"{build}: selected {head}, expected {commit}")
    print(f"{build}: compiled OpenThread {head}")


def verify(h2, s3, commit):
    for build in (h2, s3):
        check_target(build, commit)
    if f"-{commit[:12]}".encode() not in (h2 / "rcp_version").read_bytes():
        raise ValueError("H2 radio version does not identify the candidate OpenThread commit")


if __name__ == "__main__":
    pin = Path(__file__).with_name("openthread-pin.json")
    verify(Path(sys.argv[1]), Path(sys.argv[2]), json.loads(pin.read_bytes())["commit"])
