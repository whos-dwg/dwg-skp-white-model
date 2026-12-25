"""Real blocked CLI revisions must link to output artifacts, never the input job."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import shapely

from test_shared_job_workflow import fixture
from dwg_semantic.workflow_io import _write, digest_file

PROBE = Path(__file__).parent / "fixtures" / "summary_cli_probe.py"


def read(path):
    return json.loads(path.read_bytes())


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def cli(packaged_skills, root, label, *arguments):
    evidence = root / label
    evidence.mkdir()
    entry = Path(os.environ.get(
        "CMD08_SUMMARY_ENTRY",
        packaged_skills / "dwg-layered-skp/scripts/dwg_to_skp.py")).resolve()
    env = dict(os.environ)
    env["DWG_SKP_DEPENDENCIES"] = str(Path(shapely.__file__).resolve().parents[1])
    env["MPLCONFIGDIR"] = str(root / "matplotlib-cache")
    command = [sys.executable, "-I", "-S", "-B", "-X", "utf8",
               str(PROBE), str(entry), str(evidence / "loaded-modules.json"), *map(str, arguments)]
    started = datetime.now(timezone.utc).isoformat()
    begin = time.perf_counter()
    result = subprocess.run(command, cwd=evidence, env=env, capture_output=True, check=False)
    elapsed = time.perf_counter() - begin
    for name, data in (("stdout.bin", result.stdout), ("stderr.bin", result.stderr)):
        (evidence / name).write_bytes(data)
    _write(evidence / "command.json", {
        "argv": command, "cwd": str(evidence), "started_utc": started,
        "finished_utc": datetime.now(timezone.utc).isoformat(),
        "elapsed_seconds": elapsed, "exit_code": result.returncode,
        "stdout_sha256": sha(evidence / "stdout.bin"),
        "stderr_sha256": sha(evidence / "stderr.bin"),
    })
    assert result.returncode == 2, result.stderr.decode("utf-8")
    assert result.stdout, result.stderr.decode("utf-8")
    value = json.loads(result.stdout.decode("utf-8"))
    assert value["status"] == "blocked"
    loaded = read(evidence / "loaded-modules.json")
    assert loaded["isolated"] == loaded["no_site"] == loaded["dont_write_bytecode"] == 1
    runtime = entry.parent / "runtime"
    for module in loaded["modules"].values():
        assert Path(module["path"]).is_relative_to(runtime)
        assert sha(Path(module["path"])) == module["sha256"]
    return value


def seed(root):
    root.mkdir()
    # Shared synthetic stored-job fixture; its bytes are identity data, never a CAD decoder input.
    job, document, decisions, _ = fixture(root / "s", height=None)
    return job, document, decisions


def assert_artifacts(summary, job):
    expected = {"review.json", "model.plan.json", "review-performance.json"}
    assert expected <= set(summary["artifacts"])
    for name, target in summary["artifacts"].items():
        path = Path(target)
        assert path == (job / name).resolve()
        assert path.is_file()
    review = read(Path(summary["artifacts"]["review.json"]))
    assert review["review_sha256"] == summary["review_sha256"]
    plan = read(job / "model.plan.json")
    assert not plan["groups"] and not plan["native_preflight"]["checks"]
    assert not (job / "approval.json").exists() and not list(job.glob("*.skp"))
    return review


def test_revise_output_job(tmp_path, packaged_skills):
    root = tmp_path / "中 文"
    job, document, _ = seed(root)
    prior = cli(packaged_skills, root, "01-current-review", "review", job, "--summary")
    original_review = assert_artifacts(prior, job)
    before = {p.name: sha(p) for p in job.glob("*.json")}
    patch = root / "new decision version.json"
    _write(patch, {
        "schema": "dwg-job-decision-patch-v1",
        "source_sha256": document["intake"]["source_sha256"],
        "expected_decisions_file_sha256": digest_file(job / "decisions.json"),
        "reason": "Synthetic summary output identity regression; no human approval",
        "edits": [{"op": "set", "path": ["notes"], "value": "distinct synthetic output version"}],
    })
    output = root / "輸 出"
    revised = cli(packaged_skills, root, "02-revise-output", "revise", job, "--to", output,
                  "--decisions-patch", patch, "--summary")
    assert before == {p.name: sha(p) for p in job.glob("*.json")}
    assert read(output / "review.json")["review_sha256"] != original_review["review_sha256"]
    assert read(output / "decisions.json")["notes"] == "distinct synthetic output version"
    assert_artifacts(revised, output)
    _write(root / "contract-proof.json", {
        "input_review_sha256": original_review["review_sha256"],
        "output_review_sha256": revised["review_sha256"],
        "input_top_level_JSON_unchanged": True,
        "output_review_file_sha256": sha(output / "review.json"),
        "artifact_paths": revised["artifacts"],
        "actual_exit": 2, "no_native_model_or_human_T1": True,
    })


def test_current_job(tmp_path, packaged_skills):
    root = tmp_path / "當 前"
    job, _, _ = seed(root)
    summary = cli(packaged_skills, root, "01-current-review", "review", job, "--summary")
    assert_artifacts(summary, job)
