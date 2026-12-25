"""Session discovery and authentication against the installed SketchUp Ruby."""
from contextlib import ExitStack
import json
import os
import socket
import subprocess
import sys
import time

import pytest

from dwg_semantic.native import sketchup_live as client
from test_ruby_bridge_contracts import BRIDGE, HERE, INSTALL, adapter


RUBY_WINDOW = r"""
RubyVM::InstructionSequence.compile_file(ENV.fetch('DWG_AUDIT_BRIDGE'))
load ENV.fetch('DWG_AUDIT_BRIDGE')
module UI
  def self.start_timer(*_); 1; end
  def self.stop_timer(_); end
end
class AuditModel
  def active_path; []; end
end
bridge = DWGLiveRepair::Bridge
control = ENV.fetch('DWG_AUDIT_WINDOW')
model = AuditModel.new('model' => {'guid' => 'blank', 'path' => ''})
Sketchup.active_model = model
raise 'Could not start the real bridge' unless bridge.start
deadline = Process.clock_gettime(Process::CLOCK_MONOTONIC) + 30
last_identity = nil
until File.exist?(control + '.exit') || Process.clock_gettime(Process::CLOCK_MONOTONIC) > deadline
  if File.exist?(control) && (mtime = File.mtime(control)) != last_identity
    identity = JSON.parse(File.read(control))
    last_identity = mtime
    model.path = identity.fetch('path')
    model.guid = identity.fetch('guid')
    if model.entities.empty?
      model.entities << Sketchup::Group.new(10, 'DWG model',
        'schema'=>'dwg-skp-model-v2', 'payload_sha256'=>identity.fetch('payload'),
        'source_manifest'=>JSON.generate(identity.fetch('manifest')))
    end
  end
  bridge.poll
  sleep(0.01)
end
bridge.stop if ENV.fetch('DWG_AUDIT_STOP') == '1'
JSON.generate(stopped: true)
"""


def _registration(directory, pid, port, token):
    path = directory / f"skp-{pid}.json"
    path.write_text(json.dumps({"schema": client.SESSION_SCHEMA, "pid": pid, "host": client.DEFAULT_HOST,
                                "port": port, "token": token, "started_at_utc": "test"}), encoding="utf-8")
    return path


def _wait_for_session(process, directory, existing_pids):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline and process.poll() is None:
        for path in directory.glob("skp-*.json"):
            if path.stem not in existing_pids:
                return json.loads(path.read_text(encoding="utf-8"))
        time.sleep(0.02)
    pytest.fail("The isolated Ruby bridge did not publish a session.")


def _request(port, method, **extra):
    request = {"request_id": "auth-test", "method": method, "params": {}, **extra}
    with socket.create_connection((client.DEFAULT_HOST, port), timeout=5) as connection:
        connection.sendall(json.dumps(request).encode() + b"\n")
        with connection.makefile("rb") as stream:
            return json.loads(stream.readline())


def _model(control, *, guid, path):
    temporary = control.with_suffix(".tmp")
    temporary.write_text(json.dumps({"path": path, "guid": guid, "payload": "payload",
                                     "manifest": {"source_sha256": "cad-source"}}), encoding="utf-8")
    os.replace(temporary, control)


def test_two_ruby_windows_authenticate_and_observe_open_and_save_as(tmp_path, monkeypatch, capsys):
    if os.name != "nt" or not list(INSTALL.glob("*ruby*.dll")):
        pytest.skip("Installed SketchUp 2025 Ruby unavailable")
    session_dir = tmp_path / "sessions"
    monkeypatch.setenv("DWG_SKP_SESSION_DIR", str(session_dir))
    script = tmp_path / "window.rb"
    script.write_text(adapter().split("request=JSON.parse", 1)[0] + RUBY_WINDOW, encoding="utf-8")
    controls = [tmp_path / f"window-{index}.json" for index in range(2)]
    recordings = []
    with ExitStack() as stack:
        processes = []
        records = []
        preferred = client.DEFAULT_PORT
        with socket.socket() as check:
            try:
                check.bind((client.DEFAULT_HOST, preferred))
            except OSError:
                check.bind((client.DEFAULT_HOST, 0))
                preferred = check.getsockname()[1]
        try:
            for index, control in enumerate(controls):
                env = {**os.environ, "DWG_AUDIT_RUBY_HOME": str(INSTALL), "DWG_AUDIT_BRIDGE": str(BRIDGE),
                       "DWG_AUDIT_WINDOW": str(control), "DWG_AUDIT_STOP": str(index),
                       "DWG_SKP_PORT": str(preferred), "PYTHONIOENCODING": "utf-8"}
                log = stack.enter_context((tmp_path / f"bridge-{index}.log").open("w+", encoding="utf-8"))
                recordings.append(log)
                process = subprocess.Popen([sys.executable, str(HERE / "embedded_ruby.py"), str(script)],
                                           stdout=log, stderr=subprocess.STDOUT, env=env)
                processes.append(process)
                records.append(_wait_for_session(process, session_dir, {f"skp-{row['pid']}" for row in records}))

            first, second = records
            tokens = [record["token"] for record in records]
            assert first["port"] == preferred and second["port"] != preferred
            assert len(set(tokens)) == 2 and all(len(bytes.fromhex(token)) == 32 for token in tokens)
            assert all(set(record) == {"schema", "pid", "host", "port", "token", "started_at_utc"}
                       for record in records)
            port = first["port"]
            health = _request(port, "health")
            assert set(health["data"]) == {"ok", "bridge", "protocol_version", "port", "pid",
                                           "auth_required", "supported_operations"}
            assert health["data"]["pid"] == first["pid"]
            for method in health["data"]["supported_operations"]:
                for credentials in ({}, {"auth_token": tokens[1]}):
                    refusal = _request(port, method, **credentials)
                    assert refusal["error"]["code"] == "UNAUTHORIZED"
                    assert all(token not in json.dumps(refusal) for token in tokens)
            assert client.live_status(port=port)["protocol"] == "dwg-live-repair"
            assert {s["model_guid"] for s in client.discover_live_sessions()} == {"blank"}
            _model(controls[0], guid="target", path="first.skp")
            _model(controls[1], guid="elsewhere", path="other.skp")
            assert _request(port, "inspect_white_model_context", auth_token=tokens[0])["ok"]
            assert client.resolve_live_session(model_guid="target")["port"] == port
            assert client.resolve_live_session(model_guid="elsewhere")["port"] == second["port"]
            _model(controls[0], guid="target", path="renamed.skp")
            assert client.resolve_live_session(model_path="renamed.skp", source_sha256="cad-source",
                                               root_payload_sha256="payload")["pid"] == first["pid"]
            with pytest.raises(client.SketchUpLiveError, match="--port") as ambiguous:
                client.resolve_live_session(root_payload_sha256="payload")
            assert {item["model_path"] for item in ambiguous.value.details["sessions"]} == {"renamed.skp", "other.skp"}
            assert client.resolve_live_session(root_payload_sha256="payload", port=port)["model_guid"] == "target"
            assert all(token not in str(ambiguous.value) + json.dumps(ambiguous.value.details) for token in tokens)
        finally:
            for control in controls:
                control.with_suffix(control.suffix + ".exit").touch()
            for process in processes:
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    process.wait(timeout=5)
        logs = []
        for log in recordings:
            log.seek(0)
            logs.append(log.read())
        assert all(process.returncode == 0 for process in processes), logs
    assert not list(session_dir.glob("skp-*.json"))  # both explicit stop and at_exit
    console = capsys.readouterr()
    assert all(token not in "".join(logs) + console.out + console.err for token in tokens)


def test_registry_removes_reaped_process_and_errors_scrub_credentials(tmp_path, monkeypatch, capsys):
    # Keep a process object so its exact PID can be checked after exit.
    with subprocess.Popen([sys.executable, "-c", "pass"]) as process:
        assert process.wait(timeout=5) == 0
        dead_pid = process.pid
    stale = _registration(tmp_path, dead_pid, 53100, "8" * 64)
    token = "9" * 64
    _registration(tmp_path, os.getpid(), 53101, token)
    monkeypatch.setenv("DWG_SKP_SESSION_DIR", str(tmp_path))

    def create_connection(address, timeout):
        def respond(request):
            assert address == (client.DEFAULT_HOST, 53101)
            assert request["auth_token"] == token
            return {"request_id": request["request_id"], "ok": False,
                    "error": {"code": "UNAUTHORIZED", "message": f"Echo {token}",
                              "details": {"auth_token": token, "nested": [{"token": token}]}}}
        return ResponseSocket(respond)

    monkeypatch.setattr(client.socket, "create_connection", create_connection)
    assert client.discover_live_sessions() == [{"pid": os.getpid(), "port": 53101, "model_path": None, "model_guid": None}]
    assert not stale.exists()
    with pytest.raises(client.SketchUpLiveError, match="UNAUTHORIZED") as error:
        client.inspect_active_white_model_context(port=53101)
    assert token not in str(error.value) and "auth_token" not in str(error.value)
    console = capsys.readouterr()
    assert token not in console.out + console.err


class ResponseSocket:
    """Run the real client's serialization with an isolated bridge response."""

    def __init__(self, respond):
        self.respond = respond

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def settimeout(self, _):
        pass

    def sendall(self, payload):
        response = self.respond(json.loads(payload))
        self.payload = json.dumps(response).encode() + b"\n"

    def recv(self, count):
        chunk, self.payload = self.payload[:count], self.payload[count:]
        return chunk
