"""Observe integer output, errors and traps in standalone Wasm programs through Wasmtime."""
import json

from direct_host import unique_fields
from wasm_wasi import imports, leb, name, run, sections


def quoted(data):
    return '"' + "".join(f"\\{b:02x}" for b in data) + '"'


def function_count(data):
    # Wasm folding can change the function count when a body is replaced.
    # Check each module against its own function section.
    for section, start, _ in sections(data):
        if section == 3:
            return leb(data, start)[0]
    raise ValueError("missing Wasm function section")


# Keep the sign separately. The same i64 bits can print as -1 or 18446744073709551615.
# A real host stops at the trap. Invalidate the reason if guest code prints after the callback returns.
HOST = """(module $host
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
 (func (export "state") (result i32 i32 i32) global.get $count global.get $reason global.get $traps)
 (func (export "line") (param i32) (result i64 i32)
  local.get 0 i32.const 4 i32.shl i64.load local.get 0 i32.const 4 i32.shl i32.load offset=8))
(register "env" $host)"""


def bindings(data):
    initialize = False
    errors = None
    for section, start, end in sections(data):
        if section == 0:
            key, pos = name(data, start)
            if key == "qq.errors":
                if errors is not None:
                    raise ValueError("duplicate qq.errors section")
                errors = json.loads(data[pos:end], object_pairs_hook=unique_fields)
                if not isinstance(errors, dict):
                    raise ValueError("invalid qq.errors section")
        elif section == 7:
            size, pos = leb(data, start)
            for _ in range(size):
                symbol, pos = name(data, pos)
                initialize |= symbol == "__qq_init"
                _, pos = leb(data, pos + 1)
            assert pos == end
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
    wast = path.with_suffix(".wast")
    wast.write_text("\n".join(lines) + "\n")
    result = run([wasmtime, "wast", wast])
    if result.returncode or result.stderr:
        raise ValueError(f"{path} Wasmtime failed: {result.stdout!r} {result.stderr!r}")
