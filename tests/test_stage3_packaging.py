import hashlib
import json

from tools import package_skill


def test_packaged_adapter_matches_canonical_source(tmp_path):
    destination = tmp_path / "core"
    package_skill.package(destination)
    relative = "scripts/runtime/dwg_semantic/intake/adapters/ReadActiveCad2026.ps1"
    source = package_skill.ROOT / "src/dwg_semantic/intake/adapters/ReadActiveCad2026.ps1"
    expected = source.read_bytes().replace(b"\r\n", b"\n")
    assert (destination / relative).read_bytes() == expected
    manifest = json.loads((destination / "scripts/runtime-manifest.json").read_bytes())
    assert manifest["files"][relative] == hashlib.sha256(expected).hexdigest()
