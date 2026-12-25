"""Create NEW native DWG/DXF fixtures. Requires local AutoCAD 2025+ and .NET 8.

Run with PYTHONPATH=src: python tests/native_fixture/generate.py NEW_OUTPUT_DIR
The separate test-only command refuses to overwrite either drawing.
"""
from pathlib import Path
import os
import shutil
import sys
import argparse
import json
from xml.sax.saxutils import escape

from dwg_semantic.intake import _find_autocad, _run
from dwg_semantic.intake.cad_reader import _dotnet_probe_env, resolve_dotnet_sdk


def main():
    parser=argparse.ArgumentParser();parser.add_argument('output');parser.add_argument('--annotations',action='store_true');args=parser.parse_args()
    folder = Path(args.output).resolve()
    if folder.exists():
        raise SystemExit("Fixture output directory must be new")
    folder.mkdir(parents=True)
    core = _find_autocad()
    if core is None:
        raise SystemExit("AutoCAD Core Console unavailable")
    try:
        dotnet, target, sdk = resolve_dotnet_sdk(core)
    except Exception as error:
        raise SystemExit(str(error)) from error
    build = folder / "test-only-writer"
    build.mkdir()
    writer=Path(__file__).parents[1]/'native_annotation_fixture.cs'if args.annotations else Path(__file__).with_name("Fixture.cs")
    shutil.copyfile(writer, build / "Fixture.cs")
    (build / "global.json").write_text(json.dumps({"sdk": {"version": sdk, "rollForward": "disable"}}, indent=2), encoding="utf-8")
    refs = "".join(f'<Reference Include="{name}"><HintPath>{escape(str(core.parent/(name.lower()+".dll")))}</HintPath><Private>false</Private></Reference>'
                   for name in ("AcCoreMgd", "AcDbMgd", "AcMgd"))
    (build / "Fixture.csproj").write_text(f'<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>{target}</TargetFramework>'
        '<ImplicitUsings>enable</ImplicitUsings><Nullable>enable</Nullable><GenerateAssemblyInfo>false</GenerateAssemblyInfo>'
        '<NuGetAudit>false</NuGetAudit></PropertyGroup><ItemGroup>'+refs+'</ItemGroup></Project>',encoding="utf-8")
    (build / "NuGet.Config").write_text('<configuration><packageSources><clear /></packageSources></configuration>',encoding="utf-8")
    env = _dotnet_probe_env(os.environ, dotnet=dotnet)
    env.update({"DWG_FIXTURE_OUTPUT": str(folder), "DOTNET_CLI_HOME": str(build / "dotnet-home"),
                "MSBUILDDISABLENODEREUSE": "1"})
    if args.annotations:env['DWG_ANNOTATION_FIXTURE_OUTPUT']=str(folder)
    result = _run([dotnet,"build",str(build / "Fixture.csproj"),"--configuration","Release","--nologo","--disable-build-servers"],
                 directory=build,env=env,timeout=120,log=folder/"fixture-build.log")
    if result.returncode:
        raise SystemExit("Fixture compilation failed; inspect fixture-build.log")
    dll = (build / f"bin/Release/{target}/Fixture.dll").as_posix()
    script = build / "create.scr"
    commands='CREATEANNOTATIONFIXTURE\nCREATEOPENINGHEIGHTFIXTURE'if args.annotations else 'CREATEINTAKEFIXTURE'
    script.write_text(f'SECURELOAD\n0\n_.NETLOAD\n"{dll}"\n{commands}\n_.QUIT\n_Y\n',encoding="utf-8")
    scratch = build / "context.dwg"
    shutil.copyfile(core.parent / "Support/chroma.dwg", scratch)
    result = _run([str(core),"/i",str(scratch),"/readonly","/s",str(script),"/l","en-US","/isolate","dwglayered_fixture_"+folder.name,str(build/"profile")],
                 directory=build,env=env,timeout=120,log=folder/"fixture-create.log")
    expected=['annotation-plan.dwg','opening-height-plan.dwg']if args.annotations else ['vendor-plan.dwg','vendor-plan.dxf']
    if result.returncode or not all((folder/name).is_file()for name in expected):
        raise SystemExit("Fixture generation failed; inspect fixture-create.log")
    for name in expected:print(folder/name)


if __name__ == "__main__":
    main()
