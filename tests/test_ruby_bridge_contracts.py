"""Bridge behavior in the installed SketchUp Ruby, with synthetic app state."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from dwg_semantic.live_repair import pack_live_repair_plan, seal_live_repair_plan
from native_safety.embedded_ruby import DEFAULT_INSTALL, ruby_libraries
from native_safety.test_native_safety_contract import plan_add, snapshot, source


ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "tests/native_safety"
BRIDGE = ROOT / "skills/dwg-layered-skp/scripts/sketchup/dwg_live_repair_bridge.rb"
INSTALL = Path(os.environ.get("DWG_AUDIT_RUBY_HOME", DEFAULT_INSTALL))


def run_ruby(tmp_path, code, request=None):
    if os.name != "nt" or not ruby_libraries(INSTALL):
        pytest.skip("Installed SketchUp Ruby unavailable")
    script = tmp_path / "contract.rb"
    script.write_text(code, encoding="utf-8")
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps(request), encoding="utf-8")
    completed = subprocess.run([sys.executable, str(HERE / "embedded_ruby.py"), str(script)],
                               env={**os.environ, "DWG_AUDIT_RUBY_HOME": str(INSTALL),
                                    "DWG_AUDIT_BRIDGE": str(BRIDGE),
                                    "DWG_AUDIT_REQUEST_FILE": str(request_path), "PYTHONIOENCODING": "utf-8"},
                               capture_output=True, encoding="utf-8", timeout=20)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    return json.loads(completed.stdout.splitlines()[-1])


def adapter():
    return (HERE / "ruby_bridge_adapter.rb").read_text(encoding="utf-8")


@pytest.mark.integration
@pytest.mark.sketchup_ruby
def test_ruby_syntax_geometry_material_and_binding(tmp_path):
    setup = adapter().split("request=JSON.parse", 1)[0]
    result = run_ruby(tmp_path, setup + r'''
    RubyVM::InstructionSequence.compile_file(ENV.fetch('DWG_AUDIT_BRIDGE'))
    load ENV.fetch('DWG_AUDIT_BRIDGE')
    bridge=DWGLiveRepair::Bridge
    def points(xy); xy.map { |x,y| Geom::Point3d.new([x,y,0.0]) }; end
    normal=bridge.send(:ring_normal, points([[0,0],[0,1],[0,2],[2,2],[2,0]])).to_a
    concave=bridge.send(:ring_normal, points([[2,1],[1,1],[1,2],[0,2],[0,0],[2,0]])).to_a
    transform=Struct.new(:to_a).new([1,0,0,0,0.5,2,0,0,0,0,3,0,2,0,0,0.5])
    summary=bridge.send(:transform_summary, transform)
    begin
      bridge.send(:validate_model_binding, Struct.new(:guid,:path).new('same',' '), {'guid'=>'same','path'=>''})
    rescue DWGLiveRepair::RepairError => error
      binding=error.code
    end
    module Sketchup
      Color=Struct.new(:red,:green,:blue)
    end
    class MaterialTable < Hash
      Material=Struct.new(:name,:color)
      def add(name); self[name]=Material.new(name); end
    end
    model=Struct.new(:materials).new(MaterialTable.new)
    material=bridge.send(:white_model_material,model,'DWG white model')
    reused=material.equal?(bridge.send(:white_model_material,model,'DWG white model'))
    distance=bridge.send(:signed_line_distance,[0,0],[20_000,0],[17_000,0.00008])
    degenerate=bridge.send(:signed_line_distance,[0,0],[1e-10,0],[1,1])
    JSON.generate(normal:normal,concave:concave,transform:summary,binding:binding,
      color:material.color.to_a,reused:reused,distance:distance,degenerate:degenerate,
      parent_category:bridge.send(:category_for,{},'architectural_wall'))
    ''')
    assert result["normal"][2] == -8
    assert result["concave"][2] == 6
    assert result["distance"] == pytest.approx(0.00008)
    assert result["degenerate"] is None
    assert result["transform"] == {"origin_mm": [101.6, 0, 0], "xaxis": [2, 0, 0],
                                   "yaxis": [1, 4, 0], "zaxis": [0, 0, 6]}
    assert result["binding"] == "MODEL_CHANGED"
    assert result["color"] == [242, 242, 238] and result["reused"]
    assert result["parent_category"] == "architectural_wall"


@pytest.mark.integration
@pytest.mark.sketchup_ruby
def test_ruby_closes_eof_and_idle_clients_and_bounds_nonblocking_writes(tmp_path):
    result = run_ruby(tmp_path, r'''
    require 'json'
    def file_loaded?(_); true; end
    load ENV.fetch('DWG_AUDIT_BRIDGE')
    bridge=DWGLiveRepair::Bridge
    class SocketFixture
      attr_accessor :blocked
      attr_reader :written
      def initialize; @written=''; @blocked=true; end
      def read_nonblock(_); raise EOFError; end
      def write_nonblock(bytes)
        progress=bytes.byteslice(0,3)
        @written << progress
        progress.bytesize
      end
      def closed?; @closed; end
      def close; @closed=true; end
    end
    class ServerFixture
      def accept_nonblock; SocketFixture.new; end
    end
    IO.define_singleton_method(:select) do |_, writers, _, timeout|
      raise 'blocking select on the UI thread' unless timeout == 0
      writers.first.blocked ? nil : [[],writers,[]]
    end
    now=1.0
    bridge.define_singleton_method(:monotonic_now) { now }
    bridge.instance_variable_set(:@server,ServerFixture.new)
    bridge.instance_variable_set(:@clients,clients={})
    bridge.send(:accept_clients)
    capacity=clients.size
    eof=clients.keys.first
    bridge.send(:read_clients)
    after_eof=clients.size
    idle,writing,blocked=Array.new(3) { SocketFixture.new }
    [idle,writing,blocked].each { |socket| clients[socket]={request:'',deadline:31.0} }
    bridge.send(:write_response,writing,{ok:true})
    bridge.send(:write_response,blocked,{ok:true})
    queued=clients[writing][:offset]
    writing.blocked=false
    10.times { bridge.send(:read_clients) }
    now=32.0
    bridge.send(:read_clients)
    JSON.generate(capacity:capacity,eof_closed:eof.closed?,after_eof:after_eof,
      queued:queued,reply:JSON.parse(writing.written),write_closed:writing.closed?,
      stalled_closed:blocked.closed?,idle_closed:idle.closed?,remaining:clients.size)
    ''')
    assert result == {"capacity": 16, "eof_closed": True, "after_eof": 0,
                      "queued": 0, "reply": {"ok": True}, "write_closed": True,
                      "stalled_closed": True, "idle_closed": True, "remaining": 0}


@pytest.mark.integration
@pytest.mark.sketchup_ruby
@pytest.mark.parametrize("read_fails", [False, True])
def test_ruby_reads_index_after_commit_and_keeps_success_if_read_fails(tmp_path, source, read_fails):
    plan = plan_add(source)
    plan["component_index_update"] = {"document_sha256": "fixture"}
    envelope = pack_live_repair_plan(seal_live_repair_plan(plan))
    hook = r'''
    original_commit=model.method(:commit_operation)
    model.define_singleton_method(:commit_operation) do
      original_commit.call
      self.guid='post-commit-guid'
    end
    bridge.define_singleton_method(:inspect_white_model_global) do
      raise 'index read failed' if request['read_fails']
      {model:{guid:model.guid},operations:model.operations.dup}
    end
    '''
    code = adapter().replace("result=nil\nbegin", hook + "\nresult=nil\nbegin", 1)
    result = run_ruby(tmp_path, code, {"snapshot": snapshot(source, entities=[]), "plan": envelope,
                                       "read_fails": read_fails})
    assert result["accepted"], result
    assert result["operations"] == ["start", "commit"]
    receipt = result["receipt"]
    assert receipt["verified"] and receipt["model_guid"] == "post-commit-guid"
    if read_fails:
        assert receipt["component_index_error"] == "index read failed"
        assert "component_index_snapshot" not in receipt
    else:
        assert receipt["component_index_snapshot"] == {
            "model": {"guid": receipt["model_guid"]}, "operations": ["start", "commit"],
        }


@pytest.mark.integration
@pytest.mark.sketchup_ruby
def test_ruby_rejects_stale_cad_before_reading_complete_skp(tmp_path, source):
    plan = plan_add(source)
    plan["model"]["global_read"] = {"fixture": True}
    now = datetime.now(timezone.utc)
    observation = {"schema": "dwg-cad-model-observation-v1", "selection_count": 0,
                   "geometry_signature": "same", "document": {"path": "fixture"}}
    plan["source"]["sync_model"] = {**observation, "observed_at_utc": (now - timedelta(seconds=120)).isoformat()}
    envelope = pack_live_repair_plan(seal_live_repair_plan(plan))
    hook = "bridge.define_singleton_method(:inspect_white_model_global) { raise 'full SKP read should not run' }"
    code = adapter().replace("result=nil\nbegin", hook + "\nresult=nil\nbegin", 1)
    code = code.replace("'confirmation_sha256'=>plan['plan_sha256']})",
                        "'confirmation_sha256'=>plan['plan_sha256'],'current_cad_model'=>request['current_cad_model']})")
    result = run_ruby(tmp_path, code, {"snapshot": snapshot(source, entities=[]), "plan": envelope,
        "current_cad_model": {**observation, "observed_at_utc": (now - timedelta(seconds=60)).isoformat()}})
    assert result["code"] == "CAD_MODEL_STALE" and result["operations"] == [], result
