"""Observe integer output, errors and traps in standalone Wasm programs through Wasmtime."""
import json
import re

from direct_host import unique_fields
from wasm_sections import count_function_declarations, imports, leb, name, sections
from wasm_test_support import run


def quoted(data):
    return '"' + "".join(f"\\{b:02x}" for b in data) + '"'


def function_count(data):
    # Wasm folding can change the function count when a body is replaced.
    # Check each module against its own function section.
    count = None
    for section, start, end in sections(data):
        if section == 3:
            count = count_function_declarations(data, start, end)
    if count is None:
        raise ValueError("missing Wasm function section")
    return count


# Wasmtime can exit silently on a successful script. Count the host checks that
# followed the calls, including traps, and report the total after all assertions.
HOST_START = """(module $host
 (import "spectest" "print_i32" (func $print_count (param i32)))
 (global $checked (mut i32) (i32.const 0))
 (func $observe global.get $checked i32.const 1 i32.add global.set $checked)
 (func (export "finish") global.get $checked call $print_count)"""


ASSERT_INVOKE = re.compile(r'^\(assert_(?:return|trap) \(invoke (\$\S+) "([^"]+)"', re.M)


def run_wast(wasmtime, wast, lines, cases):
    if cases <= 0:
        raise ValueError(f"{wast} requires at least one Wasm call")
    # A missing successful call can leave the expected zero host state. Check
    # the generated guest assertions separately from the observed host checks.
    script = "\n".join(lines)
    calls = sum(target != "$host" and name not in ("__qq_init", "qq_last_err")
                for target, name in ASSERT_INVOKE.findall(script))
    if calls != cases:
        raise ValueError(f"{wast} expected {cases} guest assertions, got {calls}")
    wast.write_text(script + '\n(invoke $host "finish")\n', encoding="utf-8")
    result = run([wasmtime, "wast", wast])
    expected = f"{cases}: i32\n".encode()
    if (result.returncode, result.stdout, result.stderr) != (0, expected, b""):
        raise ValueError(f"{wast} expected {cases} completed Wasm checks, got exit {result.returncode}, "
                         f"stdout {result.stdout!r}, stderr {result.stderr!r}")


# Keep the sign separately. The same i64 bits can print as -1 or 18446744073709551615.
# A real host stops at the trap. Invalidate the reason if guest code prints after the callback returns.
HOST = HOST_START + """
 (memory 1)
 (global $argc (mut i32) (i32.const 0))
 (global $count (mut i32) (i32.const 0))
 (global $reason (mut i32) (i32.const 0))
 (global $traps (mut i32) (i32.const 0))
 (func (export "reset") (param i32)
  local.get 0 global.set $argc i32.const 0 global.set $count
  i32.const 0 global.set $reason i32.const 0 global.set $traps)
 (func (export "args_len") (result i32) global.get $argc)
 (func (export "trap") (param i32)
  local.get 0 global.set $reason global.get $traps i32.const 1 i32.add global.set $traps)
 (func $print (param i64 i32)
  global.get $traps if i32.const -1 global.set $reason end
  global.get $count i32.const 4 i32.shl local.get 0 i64.store
  global.get $count i32.const 4 i32.shl local.get 1 i32.store offset=8
  global.get $count i32.const 1 i32.add global.set $count)
 (func (export "print_u64") (param i64) local.get 0 i32.const 0 call $print)
 (func (export "print_i64") (param i64) local.get 0 local.get 0 i64.const 0 i64.lt_s call $print)
 (func (export "state") (result i32 i32 i32)
  call $observe global.get $count global.get $reason global.get $traps)
 (func (export "line") (param i32) (result i64 i32)
  local.get 0 i32.const 4 i32.shl i64.load local.get 0 i32.const 4 i32.shl i32.load offset=8))
(register "env" $host)"""


def bindings(data):
    initialize = False
    errors = None
    for section, start, end in sections(data):
        if section == 0:
            key, pos = name(data, start, end)
            if key == "qq.errors":
                if errors is not None:
                    raise ValueError("duplicate qq.errors section")
                errors = json.loads(data[pos:end], object_pairs_hook=unique_fields)
                if not isinstance(errors, dict):
                    raise ValueError("invalid qq.errors section")
        elif section == 7:
            size, pos = leb(data, start, end)
            for _ in range(size):
                symbol, pos = name(data, pos, end)
                if pos == end:
                    raise ValueError("missing Wasm export kind")
                if symbol == "__qq_init":
                    if data[pos] != 0 or initialize:
                        raise ValueError("invalid Wasm initializer export")
                    initialize = True
                _, pos = leb(data, pos + 1, end)
            if pos != end:
                raise ValueError("trailing Wasm exports")
    return initialize, errors or {}


def hosted(path, data, cases, wasmtime):
    required = imports(data, "env")
    if required - {"args_len", "trap", "print_u64", "print_i64"}:
        raise ValueError(f"{path} unexpected env imports {required}")
    initialize, errors = bindings(data)
    lines = [HOST, f"(module definition $code binary {quoted(data)})"]
    for argc, case in enumerate(cases, 1):
        # Traps interrupt stack cleanup. Instantiate fresh for each invocation.
        target = f"$program{argc}"
        lines.append(f'(invoke $host "reset" (i32.const {argc}))')
        lines.append(f"(module instance {target} $code)")
        if initialize:
            lines.append(f'(assert_return (invoke {target} "__qq_init"))')
        tag = trap = 0
        if isinstance(case.error, str):
            tag = {"missing": 0xb6f40207}[case.error]
            if errors.get(str(tag)) != case.error:
                raise ValueError(f"{path} missing error name for {tag:#x}")
        elif case.error is not None:
            trap = case.error
        call = f'(invoke {target} "main")'
        lines.append(f'(assert_trap {call} "unreachable")' if trap else
                     f"(assert_return {call} (i64.const {0 if tag else case.status}))")
        lines.append(f'(assert_return (invoke {target} "qq_last_err") (i32.const {tag}))')
        values = case.output.splitlines()
        lines.append(f'(assert_return (invoke $host "state") (i32.const {len(values)}) '
                     f'(i32.const {trap}) (i32.const {int(bool(trap))}))')
        for i, value in enumerate(values):
            number = int(value)
            lines.append(f'(assert_return (invoke $host "line" (i32.const {i})) '
                         f'(i64.const {number}) (i32.const {int(number < 0)}))')
    run_wast(wasmtime, path.with_suffix(".wast"), lines, len(cases))
