"""Run an isolated Ruby script with the installed DLL, without starting SketchUp.

This process has no SketchUp API, no UI, and does not start the repair listener.
Only the supplied synthetic test adapter provides Sketchup constants.
"""
from __future__ import annotations

import ctypes as C
import json
import os
from pathlib import Path
import sys


DEFAULT_INSTALL = Path("C:/Program Files/SketchUp/SketchUp 2025/SketchUp")


def main():
    install = Path(os.environ.get("DWG_AUDIT_RUBY_HOME", DEFAULT_INSTALL))
    candidates = ruby_libraries(install)
    if not candidates:
        print(json.dumps({"environment_unavailable":"No standalone Ruby DLL found"}))
        return 77
    dll_path = candidates[0]
    tools = dll_path.parent / "Tools"
    stdlib = tools / "RubyStdLib"
    os.environ["PATH"] = os.pathsep.join((str(dll_path.parent), str(stdlib / "platform_specific"),
                                         os.environ.get("PATH", "")))
    if os.name == "nt":
        C.windll.kernel32.SetDllDirectoryW(str(dll_path.parent))
    dll_dir = os.add_dll_directory(str(dll_path.parent)) if os.name == "nt" else None
    ruby = C.CDLL(str(dll_path))
    ruby.ruby_sysinit.argtypes = [C.POINTER(C.c_int), C.POINTER(C.POINTER(C.c_char_p))]
    ruby.ruby_sysinit.restype = None
    ruby.ruby_init_stack.argtypes = [C.c_void_p]
    ruby.ruby_init_stack.restype = None
    ruby.ruby_setup.argtypes = []
    ruby.ruby_setup.restype = C.c_int
    ruby.rb_eval_string_protect.argtypes = [C.c_char_p, C.POINTER(C.c_int)]
    ruby.rb_eval_string_protect.restype = C.c_size_t
    ruby.rb_obj_as_string.argtypes = [C.c_size_t]
    ruby.rb_obj_as_string.restype = C.c_size_t
    ruby.rb_string_value_cstr.argtypes = [C.POINTER(C.c_size_t)]
    ruby.rb_string_value_cstr.restype = C.c_char_p
    ruby.rb_errinfo.argtypes = []
    ruby.rb_errinfo.restype = C.c_size_t
    ruby.ruby_cleanup.argtypes = [C.c_int]
    ruby.ruby_cleanup.restype = C.c_int
    argc = C.c_int(1)
    args = (C.c_char_p * 2)(b"isolated-ruby-audit", None)
    argv = C.cast(args, C.POINTER(C.c_char_p))
    ruby.ruby_sysinit(C.byref(argc), C.byref(argv))
    stack_low, stack_high = C.c_size_t(), C.c_size_t()
    C.windll.kernel32.GetCurrentThreadStackLimits(C.byref(stack_low), C.byref(stack_high))
    ruby.ruby_init_stack(C.c_void_p(stack_high.value - 16))
    if ruby.ruby_setup() != 0:
        print(json.dumps({"environment_unavailable":"ruby_setup failed"}))
        return 77
    # ruby_setup alone omits Ruby 3.2's builtin prelude (e.g. Float#to_f).
    # Process an empty, gem-disabled program before evaluating the adapter.
    ruby.ruby_options.argtypes = [C.c_int, C.POINTER(C.c_char_p)]
    ruby.ruby_options.restype = C.c_void_p
    ruby.ruby_exec_node.argtypes = [C.c_void_p]
    ruby.ruby_exec_node.restype = C.c_int
    boot_args = (C.c_char_p * 4)(b'isolated-ruby-audit', b'--disable-gems', b'-e', b'')
    boot = ruby.ruby_options(4, boot_args)
    if ruby.ruby_exec_node(boot) != 0:
        print(json.dumps({'environment_unavailable': 'Ruby builtin prelude initialization failed'}))
        return 77
    script = Path(sys.argv[1]).resolve()
    # Ruby 3.2 ships matrix as a bundled gem rather than a stdlib file. Load
    # only the installed SketchUp copy used by the synthetic geometry adapter.
    matrix_libs = sorted((tools / 'gems').glob('*/gems/matrix-*/lib'))
    prefix = "$LOAD_PATH.unshift(" + ",".join(json.dumps(str(p).replace("\\","/"))
                      for p in [stdlib, stdlib / "platform_specific", *matrix_libs]) + ");\n"
    code = prefix + script.read_text(encoding="utf-8")
    state = C.c_int()
    result = ruby.rb_eval_string_protect(code.encode("utf-8"), C.byref(state))
    if state.value:
        value = C.c_size_t(ruby.rb_obj_as_string(ruby.rb_errinfo()))
        message = ruby.rb_string_value_cstr(C.byref(value)).decode("utf-8", errors="replace")
        print(json.dumps({"ruby_error":message, "state":state.value}))
        ruby.ruby_cleanup(1)
        return 1
    value = C.c_size_t(ruby.rb_obj_as_string(result))
    output = ruby.rb_string_value_cstr(C.byref(value)).decode("utf-8", errors="replace")
    print(output, flush=True)
    # ruby_cleanup attempts to tear down process-owned extension state; isolate
    # it here, never in the pytest host or an application process.
    ruby.ruby_cleanup(0)
    if dll_dir:
        dll_dir.close()
    return 0


def ruby_libraries(install):
    return sorted(install.glob("*ruby*.dll")) or sorted((install / "SketchUp").glob("*ruby*.dll"))


if __name__ == "__main__":
    raise SystemExit(main())


