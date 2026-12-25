import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

import pytest

from dwg_semantic import default_rules_path
from tools import install_skill, package_skill


CORE = package_skill.CORE_SKILL
SYNC = package_skill.SYNC_SKILL


def test_rebuild_removes_obsolete_files_and_pins_both_launchers(tmp_path):
    package_skill.build_pair(tmp_path)
    core = tmp_path / CORE
    obsolete = core / "scripts/runtime/dwg_semantic/obsolete.py"
    obsolete.write_text("# removed module")
    package_skill.package(core)
    manifest = json.loads((core / "scripts/runtime-manifest.json").read_bytes())
    dependency = json.loads((tmp_path / SYNC / "scripts/core-dependency.json").read_bytes())
    assert not obsolete.exists()
    assert obsolete.relative_to(core).as_posix() not in manifest["files"]
    for name in ("scripts/dwg_to_skp.py", "scripts/review_proposals.py"):
        expected = hashlib.sha256((core / name).read_bytes()).hexdigest()
        assert expected == manifest["files"][name] == dependency["files"][name]


def test_core_launcher_prefers_packaged_runtime(tmp_path, packaged_skills):
    fake = tmp_path / "dwg_semantic"
    fake.mkdir()
    (fake / "__init__.py").write_text("raise RuntimeError('shadowed runtime')")
    script = packaged_skills / CORE / "scripts/dwg_to_skp.py"
    result = subprocess.run([sys.executable, str(script), "--help"], cwd=tmp_path, timeout=20,
                            capture_output=True, env={**os.environ, "DWG_SKP_DEPENDENCIES": str(tmp_path)})
    assert result.returncode == 0, result.stderr


def test_layered_runtime_and_adapters_are_recursively_pinned(packaged_skills):
    core = packaged_skills / CORE
    runtime = core / "scripts/runtime/dwg_semantic"
    manifest = json.loads((core / "scripts/runtime-manifest.json").read_bytes())["files"]
    source = package_skill.ROOT / "src/dwg_semantic"
    for pattern in ("*.py", "*.cs", "*.ps1", "default_rules.json"):
        for path in source.rglob(pattern):
            relative = path.relative_to(source)
            if {"bin", "obj", "__pycache__"} & set(relative.parts):
                continue
            target = runtime / relative
            content = path.read_bytes().replace(b"\r\n", b"\n")
            assert target.read_bytes() == content
            assert manifest[target.relative_to(core).as_posix()] == hashlib.sha256(content).hexdigest()


def test_install_from_clean_sources_builds_only_in_staging(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    shutil.copytree(package_skill.ROOT / "src/dwg_semantic", repo / "src/dwg_semantic",
                    ignore=shutil.ignore_patterns("__pycache__", "bin", "obj"))
    templates = repo / "skills"
    shutil.copytree(package_skill.ROOT / "skills", templates,
                    ignore=shutil.ignore_patterns("runtime", "runtime-manifest.json", "core-dependency.json",
                                                  ".deps", "__pycache__"))
    monkeypatch.setattr(package_skill, "ROOT", repo)
    monkeypatch.setattr(install_skill, "ROOT", repo)
    monkeypatch.setattr(install_skill, "SOURCE", templates / CORE)
    target = tmp_path / "installed"
    with pytest.raises(ValueError, match="core first"):
        install_skill.install(target / SYNC, skill=SYNC, dry_run=True)
    assert install_skill.install(target / CORE, dry_run=True)["files"]
    assert not target.exists()
    created = install_skill.install(target / CORE, dry_run=False)
    assert created["verified"] == created["files"]
    install_skill.install(target / SYNC, skill=SYNC, dry_run=True)
    installed = install_skill.install(target / SYNC, skill=SYNC, dry_run=False)
    assert installed["shared_core"]["verified_files"] > 0
    upgraded = install_skill.install(target / CORE, dry_run=False, build=True)
    assert (Path(upgraded["backup"]) / "scripts/runtime-manifest.json").is_file()
    assert not (templates / CORE / "scripts/runtime").exists()
    assert not (templates / CORE / "scripts/runtime-manifest.json").exists()
    assert not (templates / SYNC / "scripts/core-dependency.json").exists()


def test_release_zip_pair_matches_checksums_and_runs_without_checkout(tmp_path):
    release = tmp_path / "release"
    subprocess.run([sys.executable, str(package_skill.ROOT / "tools/package_skill.py"),
                    "--zip", str(release)], cwd=tmp_path, check=True)
    for name in (CORE, SYNC):
        archive = release / (name + ".zip")
        checksum, filename = archive.with_suffix(".zip.sha256").read_text().split()
        assert filename == archive.name
        assert checksum == hashlib.sha256(archive.read_bytes()).hexdigest()
        with zipfile.ZipFile(archive) as bundle:
            assert bundle.testzip() is None
            bundle.extractall(tmp_path)
        assert (tmp_path / name / "SKILL.md").is_file()
    script = tmp_path / SYNC / "scripts/dwg_skp_sync.py"
    subprocess.run([sys.executable, str(script), "doctor"], cwd=tmp_path, check=True, timeout=20)
    relative = Path("intake/adapters/ReadActiveSelection2026.ps1")
    packaged_adapter = tmp_path / CORE / "scripts/runtime/dwg_semantic" / relative
    source_adapter = package_skill.ROOT / "src/dwg_semantic" / relative
    assert packaged_adapter.read_bytes() == source_adapter.read_bytes().replace(b"\r\n", b"\n")
    # Help must work even when the pin file cannot be read.
    (script.parent / "core-dependency.json").unlink()
    subprocess.run([sys.executable, str(script), "--help"], cwd=tmp_path, check=True, timeout=10)


def test_canonical_default_rules_path():
    path = default_rules_path()
    assert path == package_skill.ROOT / "src/dwg_semantic/config/default_rules.json"
    assert path.is_file()
