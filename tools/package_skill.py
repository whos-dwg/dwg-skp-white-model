"""Copy the tested runtime into the skill; the source package remains canonical."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
CORE_SKILL = "dwg-layered-skp"
SYNC_SKILL = "dwg-skp-sync"
DEPENDENCY_SCHEMA = "dwg-skp-sync-core-dependency-v1"
CORE_SCRIPTS = ("scripts/dwg_to_skp.py", "scripts/review_proposals.py")


@contextmanager
def staging_directory(parent: Path):
    if os.name != "nt":
        with tempfile.TemporaryDirectory(dir=parent) as directory:
            yield Path(directory)
        return
    # Inherit the destination ACL so restricted build processes can write
    # and clean up their own staging data under Python 3.13 on Windows.
    staging = parent / (".build-" + uuid4().hex)
    staging.mkdir()
    try:
        yield staging
    finally:
        shutil.rmtree(staging)


def _copy_text(source: Path, target: Path) -> None:
    """Hash the same LF bytes that Git will store and export."""
    target.write_bytes(source.read_bytes().replace(b"\r\n", b"\n"))


def _write_json(path: Path, value: dict) -> None:
    # write_text() translates LF to CRLF on Windows, invalidating a raw-byte
    # manifest pin after Git applies the repository's eol=lf policy.
    path.write_bytes((json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"))


def package_sync(destination: Path, core: Path) -> dict:
    """Pin the packaged sibling runtime; the sync action carries no engine copy."""
    destination, core = destination.resolve(), core.resolve()
    if not (destination / "SKILL.md").is_file():
        raise ValueError("Sync skill entrypoint is missing")
    if (destination / "scripts/runtime").exists():
        raise ValueError("Sync must share the sibling runtime, not contain a second engine")
    manifest_path = core / "scripts/runtime-manifest.json"
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes)
    if manifest.get("schema") != "dwg-layered-skp-package-v2" or not manifest.get("files"):
        raise ValueError("Core runtime manifest is invalid")
    files = dict(manifest["files"])
    if not set(CORE_SCRIPTS).issubset(files):
        raise ValueError("Package the core launchers before pinning the sync skill")
    bridge = "scripts/sketchup/dwg_live_repair_bridge.rb"
    _copy_text(core / bridge, core / bridge)
    files.setdefault(bridge, hashlib.sha256((core / bridge).read_bytes()).hexdigest())
    for relative, expected in files.items():
        path = (core / relative).resolve()
        if core not in path.parents or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError("Core runtime manifest does not match: " + relative)
    dependency = {
        "schema": DEPENDENCY_SCHEMA,
        "skill": CORE_SKILL,
        "runtime_manifest": "scripts/runtime-manifest.json",
        "runtime_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "files": files,
    }
    target = destination / "scripts/core-dependency.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    _write_json(target, dependency)
    return {"destination": str(destination), "shared_core": str(core), "pinned_files": len(files)}


def package(destination: Path) -> dict:
    destination = destination.resolve()
    source_root = ROOT / "src/dwg_semantic"
    templates = ROOT / "skills" / CORE_SKILL
    if not (source_root / "config/default_rules.json").is_file() or not all(
        (templates / name).is_file() for name in CORE_SCRIPTS
    ):
        raise ValueError("Missing core package sources")
    runtime = destination / "scripts/runtime/dwg_semantic"
    if runtime.resolve() != runtime or runtime.is_symlink():
        raise ValueError("Unexpected linked runtime directory")
    if runtime.exists():
        shutil.rmtree(runtime)
    files = {}
    for source in sorted(source_root.rglob("*")):
        relative = source.relative_to(source_root)
        if not source.is_file() or {"__pycache__", "bin", "obj"}.intersection(relative.parts):
            continue
        if source.suffix not in {".py", ".cs", ".csproj", ".json", ".ps1"}:
            continue
        if relative.parts[0] == "config" and relative.as_posix() != "config/default_rules.json":
            continue
        target = runtime / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        _copy_text(source, target)
        files[target.relative_to(destination).as_posix()] = hashlib.sha256(target.read_bytes()).hexdigest()
    for name in CORE_SCRIPTS:
        target = destination / name
        _copy_text(templates / name, target)
        files[name] = hashlib.sha256(target.read_bytes()).hexdigest()
    manifest = {"schema": "dwg-layered-skp-package-v2", "files": files}
    _write_json(destination / "scripts/runtime-manifest.json", manifest)
    report = {"destination": str(destination), "runtime_files": len(files)}
    sync = destination.parent / SYNC_SKILL
    if (sync / "SKILL.md").is_file():
        report["sync"] = package_sync(sync, destination)
    return report


def build_pair(staging: Path) -> None:
    ignore = shutil.ignore_patterns("runtime", "runtime-manifest.json", "core-dependency.json",
                                    ".deps", "__pycache__", "*.pyc")
    for name in (CORE_SKILL, SYNC_SKILL):
        shutil.copytree(ROOT / "skills" / name, staging / name, ignore=ignore)
    package(staging / CORE_SKILL)


def release_zips(output: Path) -> list[str]:
    output.mkdir(parents=True, exist_ok=True)
    archives = []
    with staging_directory(output) as staging:
        build_pair(staging)
        for name in (CORE_SKILL, SYNC_SKILL):
            archive = Path(shutil.make_archive(str(output / name), "zip", staging, name))
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            archive.with_suffix(".zip.sha256").write_text(f"{digest}  {archive.name}\n", encoding="ascii")
            archives.append(str(archive))
    return archives


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--destination", type=Path, default=ROOT / "skills" / CORE_SKILL)
    mode.add_argument("--zip", type=Path, metavar="OUT_DIR")
    args = parser.parse_args()
    print(json.dumps(release_zips(args.zip) if args.zip else package(args.destination), ensure_ascii=False))
