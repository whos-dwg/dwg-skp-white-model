"""Guard implementation imports, including imports made only during an operation."""
import ast
from graphlib import TopologicalSorter
import importlib
from importlib.util import resolve_name
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1] / "src/dwg_semantic"
LAYERS = ("core", "intake", "recognition", "geometry", "native", "sync", "modeling", "workflow")
LEGACY_PACKAGES = {"geometry", "intake", "modeling", "sync"}


def module_name(path):
    relative = path.relative_to(ROOT).with_suffix("")
    parts = relative.parts[:-1] if path.name == "__init__.py" else relative.parts
    return ".".join(("dwg_semantic", *parts))


def imported_modules(path, known):
    name = module_name(path)
    package = name if path.name == "__init__.py" else name.rpartition(".")[0]
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            target = resolve_name("." * node.level + (node.module or ""), package)
            children = [f"{target}.{alias.name}" for alias in node.names]
            module_imports = [child for child in children if child in known]
            yield from module_imports
            if len(module_imports) != len(node.names):
                yield target


@pytest.fixture(scope="module")
def import_graph():
    files = {module_name(path): path for path in ROOT.rglob("*.py")}
    implementations = {
        name: path for name, path in files.items()
        if name.split(".")[1:2] and name.split(".")[1] in LAYERS
        and not (name.count(".") == 1 and path.parent.name in LEGACY_PACKAGES)
        and path.name != "__main__.py"
    }
    return {
        module: {
            target for target in imported_modules(path, files)
            if target == "dwg_semantic" or target.startswith("dwg_semantic.")
        }
        for module, path in implementations.items()
    }


def test_primitives_have_no_package_dependencies(import_graph):
    assert not import_graph["dwg_semantic.core.primitives"]


def test_implementation_imports_form_a_dag(import_graph):
    rank = {layer: index for index, layer in enumerate(LAYERS)}
    for module, imports in import_graph.items():
        source_layer = module.split(".")[1]
        for target in imports:
            assert target in import_graph, f"{module} imports a legacy or unknown module {target}"
            assert rank[target.split(".")[1]] <= rank[source_layer], f"{module} -> {target}"
    assert len(tuple(TopologicalSorter(import_graph).static_order())) == len(import_graph)


def test_sync_cannot_reach_initial_modeling(import_graph):
    pending = [module for module in import_graph if module.startswith("dwg_semantic.sync.")]
    pending.append("dwg_semantic.workflow.sync_cli")
    reached = set()
    while pending:
        module = pending.pop()
        if module in reached:
            continue
        reached.add(module)
        assert not module.startswith("dwg_semantic.modeling.")
        assert module != "dwg_semantic.workflow.pipeline"
        pending.extend(import_graph[module])


def test_sync_entry_point_does_not_load_initial_modules():
    subprocess.run(
        [sys.executable, "-c",
         "import sys; from dwg_semantic.workflow.sync_cli import main; "
         "assert main(['doctor']) == 0; "
         "assert not any(name.startswith('dwg_semantic.modeling') or "
         "name == 'dwg_semantic.workflow.pipeline' for name in sys.modules)"],
        check=True, capture_output=True, text=True, encoding="utf-8",
    )


@pytest.mark.parametrize(("old", "new", "symbol"), [
    ("classifier", "recognition.classifier", "classify_document"),
    ("live_repair", "sync.live_repair", "build_live_repair_plan"),
    ("pipeline", "workflow.pipeline", "review_job"),
    ("sync", "workflow.sync_cli", "main"),
    ("modeling", "modeling.modeling", "write_model"),
    ("modeling", "geometry.geometry", "prepare_model"),
    ("geometry", "recognition.source_geometry", "entity_segments"),
    ("source_tags", "geometry.slabs.slab_modeling", "allocate_source_tags"),
])
def test_legacy_symbols_share_patch_points(monkeypatch, old, new, symbol):
    former = importlib.import_module(f"dwg_semantic.{old}")
    implementation = importlib.import_module(f"dwg_semantic.{new}")
    assert getattr(former, symbol) is getattr(implementation, symbol)
    if old in {"classifier", "live_repair", "pipeline"}:
        assert former is implementation
    marker = object()
    monkeypatch.setattr(former, symbol, marker)
    assert getattr(implementation, symbol) is marker
