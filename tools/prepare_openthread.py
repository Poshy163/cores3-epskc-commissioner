"""Stage the pinned OpenThread core with ESP-IDF's platform adapter for a candidate build."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


def revision(directory):
    return subprocess.check_output(
        ["git", "-C", str(directory), "rev-parse", "HEAD"], text=True).strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--idf", required=True, type=Path)
    parser.add_argument("--cache", required=True, type=Path)
    args = parser.parse_args()
    tools_dir = Path(__file__).resolve().parent
    pin_file = tools_dir / "openthread-pin.json"
    patch = tools_dir / "openthread-idf.patch"
    pin = json.loads(pin_file.read_text())
    source_adapter = args.idf / "components/openthread"
    cache_key = hashlib.sha256()
    cache_key.update(revision(args.idf).encode())
    for source in (pin_file, patch, Path(__file__)):
        cache_key.update(source.read_text(encoding="utf-8").encode())
    cache = args.cache.resolve()
    destination = cache / cache_key.hexdigest()[:16]
    component = destination / "openthread"
    if not destination.exists():
        cache.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=cache) as temp:
            staged = Path(temp) / "staged/openthread"
            staged.mkdir(parents=True)
            for child in source_adapter.iterdir():
                if child.name == "openthread":
                    continue
                if child.is_dir():
                    shutil.copytree(child, staged / child.name)
                else:
                    shutil.copy2(child, staged / child.name)
            core = staged / "openthread"
            subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "core.longpaths=true",
                            "clone", "--depth", "1",
                            "--single-branch", "--branch", pin["tag"], "--",
                            pin["repository"], str(core)], check=True, stdout=sys.stderr)
            if revision(core) != pin["commit"]:
                raise SystemExit(f'{pin["tag"]} does not match pinned commit {pin["commit"]}')
            # A staged component may be inside the user repository's build dir.
            # Apply the adapter changes relative to this copy only.
            env = dict(os.environ, GIT_CEILING_DIRECTORIES=str(staged.parent.resolve()))
            subprocess.run(["git", "apply", "--no-index", "--ignore-space-change", str(patch)],
                           cwd=staged, env=env, check=True)
            # The S3 compares the entire running H2 version before updating.
            # Include adapter edits even when the core commit has not changed.
            adapter_id = hashlib.sha256(patch.read_text(encoding="utf-8").encode()).hexdigest()[:12]
            (staged / "adapter-version").write_text(adapter_id + "\n", encoding="ascii")
            try:
                staged.parent.rename(destination)
            except OSError:
                if not destination.is_dir():
                    raise
    if revision(component / "openthread") != pin["commit"]:
        raise SystemExit(f"Unexpected OpenThread revision in {component}")
    print(component.as_posix())


if __name__ == "__main__":
    main()
