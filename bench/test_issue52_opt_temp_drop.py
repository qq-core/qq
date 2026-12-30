#!/usr/bin/env python3
"""Verify temporary cleanup for optional Buf and Vec owners coerced to views."""
import argparse
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]

POSITIVE_CASES = {
    "repro_issue52_parse_u64": """import std/json
import std/str

read(data str) str.Buf!bad uses alloc:
 text = json.obj_get_str(data, \"user_id\") else bad
 text

as_id(s str) uint!bad: str.parse_u64_strict(s) !badint: fail bad

main()!bad uses alloc:
 total = 0
 for _..64:
  total += as_id(read(\"{\\\"user_id\\\":\\\"42\\\"}\")?)?
 assert(total == 2688)
""",
    "repro1_fallible_json_id": """import std/str
import std/json

read(d str) str.Buf!bad uses alloc:
 if v = json.obj_get_str(d, "a"): return v
 fail bad

as_id(s str) uint!bad:
 if s == "3": return 3
 fail bad

check_one(d str) uint!bad uses alloc:
 as_id(read(d)?)?

main() uses alloc:
 i = 0
 while i < 32:
  got = check_one("{\\"a\\":\\"3\\"}") !_ { 0 }
  assert(got == 3)
  miss = check_one("{\\"b\\":\\"3\\"}") !_ { 9 }
  assert(miss == 9)
  i += 1
""",
    "repro2_json_opt_eq": """import std/json

eq_opt(d str) ?bool uses alloc:
 json.obj_get_str(d, "a")? == "3"

main() uses alloc:
 i = 0
 while i < 32:
  assert((eq_opt("{\\"a\\":\\"3\\"}") ?? false) == true)
  assert((eq_opt("{\\"a\\":\\"4\\"}") ?? true) == false)
  assert((eq_opt("{\\"b\\":\\"3\\"}") ?? false) == false)
  i += 1
""",
    "opt_vec_byte_slice_coerce": """import std/vec

make_bytes(ok bool) ?vec.Vec<byte> uses alloc:
 if !ok: return none
 v = vec.new<byte>()
 v.push(1)
 v.push(2)
 v.push(3)
 v.push(4)
 v

sum_bytes(xs const []byte) uint:
 total = 0
 for b in xs: total += b as uint
 total

check_vec(ok bool) ?uint uses alloc:
 sum_bytes(make_bytes(ok)?)

main() uses alloc:
 i = 0
 while i < 32:
  assert((check_vec(true) ?? 0) == 10)
  assert((check_vec(false) ?? 99) == 99)
  i += 1
""",
    "straight_line_opt_buf_ctor": """import std/str

build_opt(x byte) ?str.Buf uses alloc state:
 out = str.buf_new()
 out.push_byte(x)
 out.push_byte(x + 1)
 out.push_byte(x + 2)
 out

measure(s str) uint: s.len

check_eq() ?bool uses alloc state:
 build_opt(65)? == "ABC"

check_call() ?uint uses alloc state:
 measure(build_opt(65)?)

main() uses alloc state:
 i = 0
 while i < 32:
  assert((check_eq() ?? false) == true)
  assert((check_call() ?? 0) == 3)
  i += 1
""",
    "uses_state_scalar_counter": """import std/json
import std/str

mut calls = 0

read(data str) str.Buf!bad uses alloc state:
 calls += 1
 json.obj_get_str(data, "user_id") else bad

as_id(s str) uint!bad: str.parse_u64_strict(s) !badint: fail bad

main()!bad uses alloc state:
 total = 0
 for _..16:
  total += as_id(read("{\\"user_id\\":\\"42\\"}")?)?
 assert(total == 672)
 assert(calls == 16)
""",
    "fnptr_closure_and_recursive_buf": """import std/str

make_hi() str.Buf uses alloc: str.buf_from("hello")

wrap(b str.Buf) str.Buf uses alloc:
 out = str.buf_from(b)
 out.push_byte(33)
 b.close()
 out

echo_view(s str) str: s
append(b *str.Buf, s str) uses alloc: b.push(echo_view(s))
build_loop(n uint) str.Buf uses alloc:
 b = str.buf_new()
 for _..n: append(&b, "A")
 b

build_rec(n int) ?str.Buf uses alloc:
 if n <= 0:
  return str.buf_from("base")
 prev = build_rec(n - 1)?
 out = str.buf_from(prev)
 out.push_byte(43)
 prev.close()
 out

measure(s str) uint: s.len

check_rec(n int) ?uint uses alloc:
 measure(build_rec(n)?)

main() uses alloc:
 tag = "hello"
 mk_plain = || { b = str.buf_from("hello"); b }
 mk_cap = || { str.buf_from(tag) }
 f fn() str.Buf = make_hi
 total = 0
 for _..8:
  total += measure(mk_plain())
  total += measure(mk_cap())
  total += measure(f())
  total += measure(wrap(str.buf_from("ok")))
  total += check_rec(2) ?? 0
  total += measure(build_loop(4))
 assert(total == 224)
""",
    "enum_view_and_coalesce_temps": """import std/json
import std/str

enum ViewE:
 S(str)
 N

take_v(v ViewE) uint:
 match v:
  ViewE.S(s): s.len
  ViewE.N: 0

check_e(d str) ?uint uses alloc:
 take_v(ViewE.S(json.obj_get_str(d, "a")?))

make_buf(tag str) str.Buf uses alloc:
 str.buf_from(tag)

opt_buf(flag bool) ?str.Buf uses alloc:
 if !flag: return none
 make_buf("some")

opt_str(flag bool, s str) ?str:
 if flag: return s
 none

measure(s str) uint: s.len

main() uses alloc:
 total = 0
 for i..8:
  total += check_e("{\\"a\\":\\"abc\\"}") ?? 0
  total += measure(opt_buf(true) ?? make_buf("none"))
  total += measure(opt_buf(false) ?? make_buf("none"))
  total += measure(opt_str(true, "lit") ?? make_buf("fallback"))
  total += measure(opt_str(false, "lit") ?? make_buf("fallback"))
  total += measure(opt_str(false, "aa") ?? (opt_str(false, "bb") ?? make_buf("fallback")))
  total += measure(opt_str(false, "aa") ?? (opt_buf(true) ?? make_buf("empty")))
  total += measure(opt_str(false, "aa") ?? (opt_buf(false) ?? make_buf("empty")))
  total += measure(opt_str(true, "aa") ?? (opt_buf(true) ?? make_buf("empty")))
  total += measure(opt_str(false, "lit") ?? f"v={i}")
 assert(total == 352)
""",
}

NEGATIVE_SOUNDNESS_CASE = """import std/str

enum BoxB:
 B(str.Buf)

struct Wrap:
 cb fn() str.Buf

mut cached = str.Buf{}

peek_cached() ?str.Buf uses state:
 trust { str.Buf{ptr=cached.ptr len=cached.len cap=cached.cap} }

maybe_cached(alias bool) str.Buf uses alloc state:
 if alias:
  if b = peek_cached(): return b
 str.buf_from("fresh")

peek_ptr(p const *str.Buf) ?str.Buf:
 trust { str.Buf{ptr=p.ptr len=p.len cap=p.cap} }

maybe_ptr(p const *str.Buf, alias bool) str.Buf uses alloc:
 if alias:
  if b = peek_ptr(p): return b
 str.buf_from("fresh")

alias_pair() (str.Buf, int) uses state:
 trust { (str.Buf{ptr=cached.ptr len=cached.len cap=cached.cap}, 1) }

wrap_tuple() str.Buf uses alloc state:
 dummy = str.buf_new()
 dummy.close()
 b, _ = alias_pair()
 b

alias_enum() BoxB uses state:
 trust { BoxB.B(str.Buf{ptr=cached.ptr len=cached.len cap=cached.cap}) }

wrap_enum() str.Buf uses alloc state:
 dummy = str.buf_new()
 dummy.close()
 match alias_enum():
  BoxB.B(b): b

fill_alias(out *str.Buf) uses state:
 trust { *out = str.Buf{ptr=cached.ptr len=cached.len cap=cached.cap} }

wrap_outparam() str.Buf uses alloc state:
 out = str.buf_new()
 fill_alias(&out)
 out

fill_from(src const *str.Buf, out *str.Buf):
 trust { *out = str.Buf{ptr=src.ptr len=src.len cap=src.cap} }

wrap_outparam_ptr(src const *str.Buf) str.Buf uses alloc:
 out = str.buf_new()
 fill_from(src, &out)
 out

get_alias() str.Buf uses state:
 trust { str.Buf{ptr=cached.ptr len=cached.len cap=cached.cap} }

wrap_cb(w Wrap) str.Buf uses alloc state:
 dummy = str.buf_new()
 dummy.close()
 f = w.cb
 f()

id_buf(b str.Buf) str.Buf: b

measure(s str) uint: s.len

main() uses alloc state:
 cached.push("world")
 assert(measure(maybe_cached(true)) == 5)
 assert(measure(wrap_tuple()) == 5)
 assert(measure(wrap_enum()) == 5)
 assert(measure(wrap_outparam()) == 5)
 w = Wrap{cb = get_alias}
 assert(measure(wrap_cb(w)) == 5)
 assert(measure(id_buf(get_alias())) == 5)
 assert(cached.as_str() == "world")
 cached.close()
 owner = str.buf_from("hello")
 assert(measure(maybe_ptr(&owner, true)) == 5)
 assert(measure(wrap_outparam_ptr(&owner)) == 5)
 assert(owner.as_str() == "hello")
"""

ESCAPE_REJECT_CASES = {
    "enum_view_escape": """import std/json

enum ViewE:
 S(str)
 N

check_esc(d str) ?uint uses alloc:
 v = ViewE.S(json.obj_get_str(d, "a")?)
 match v:
  ViewE.S(s): s.len
  ViewE.N: 0

main() uses alloc:
 _ = check_esc("{\\"a\\":\\"abc\\"}")
""",
    "coalesce_view_escape": """import std/str

make_buf() str.Buf uses alloc:
 str.buf_from("fallback")

opt_str(flag bool) ?str:
 if flag: return "lit"
 none

main() uses alloc:
 s = opt_str(false) ?? make_buf()
 assert(s.len == 8)
""",
    "id_str_temp_view_escape": """import std/str

make_buf() str.Buf uses alloc:
 str.buf_from("hello")

id_str(s str) str: s

main() uses alloc:
 s = id_str(make_buf())
 assert(s.len == 5)
""",
}


def require(cond: bool, msg: str) -> None:
    if not cond:
        raise RuntimeError(msg)


def run_cmd(cmd: list[str], env: dict[str, str], label: str) -> subprocess.CompletedProcess:
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=60)
    require(
        proc.returncode == 0,
        f"{label} failed (rc={proc.returncode})\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}",
    )
    return proc


def find_cc() -> str:
    for tool in ("cc", "clang", "gcc"):
        found = shutil.which(tool)
        if found:
            return found
    raise RuntimeError("no C compiler found in PATH")


def verify_c11_asan(
    compiler: Path,
    std_dir: Path,
    src: Path,
    work: Path,
    tag: str,
    cc: str,
    detect_leaks: bool,
) -> None:
    c_file = work / f"{tag}.c"
    exe = work / f"{tag}.asan"
    build_env = dict(os.environ, QQ_STD=str(std_dir), QQ_NO_CACHE="1")
    run_cmd([str(compiler), "build", "-t", "c11", str(src), "-o", str(c_file)], build_env, f"{tag} c11 build")
    run_cmd(
        [
            cc,
            "-std=c11",
            "-O1",
            "-g",
            "-fno-omit-frame-pointer",
            "-fno-strict-aliasing",
            "-ffp-contract=off",
            "-Wno-incompatible-pointer-types",
            "-fsanitize=address,undefined",
            "-fno-sanitize-recover=all",
            str(c_file),
            "-lm",
            "-lpthread",
            "-o",
            str(exe),
        ],
        dict(os.environ),
        f"{tag} cc -fsanitize=address",
    )
    asan_opts = "detect_leaks=1:abort_on_error=1" if detect_leaks else "detect_leaks=0:abort_on_error=1"
    run_cmd([str(exe)], dict(os.environ, ASAN_OPTIONS=asan_opts), f"{tag} asan run")


def verify_direct_x64(compiler: Path, std_dir: Path, src: Path, work: Path, tag: str) -> None:
    exe = work / f"{tag}.x64"
    build_env = dict(os.environ, QQ_STD=str(std_dir), QQ_NO_CACHE="1")
    run_cmd(
        [str(compiler), "build", "-t", "x86_64-linux", "--release", str(src), "-o", str(exe)],
        build_env,
        f"{tag} x86_64-linux build",
    )
    run_cmd([str(exe)], dict(os.environ), f"{tag} x86_64-linux run")


def verify_interp(compiler: Path, std_dir: Path, src: Path, tag: str) -> None:
    env = dict(os.environ, QQ_STD=str(std_dir), QQ_NO_CACHE="1")
    run_cmd([str(compiler), "run", "-t", "interp", str(src)], env, f"{tag} interp run")


def verify_escape_rejected(compiler: Path, std_dir: Path, src: Path, tag: str) -> None:
    env = dict(os.environ, QQ_STD=str(std_dir), QQ_NO_CACHE="1")
    for mode in ((), ("--safety-cfg-cutover",)):
        proc = subprocess.run(
            [str(compiler), "check", *mode, str(src)],
            env=env, capture_output=True, text=True, timeout=60,
        )
        out = proc.stdout + proc.stderr
        require(proc.returncode != 0 and "E122" in out, f"{tag} {mode} expected E122, got rc={proc.returncode}\n{out}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    args = parser.parse_args()

    stage0 = args.stage0.resolve()
    selfhost = args.selfhost.resolve()
    std_dir = args.std.resolve()
    require(not os.path.samefile(stage0, selfhost), "Stage 0 and Selfhost must be distinct executables")

    is_linux = sys.platform == "linux"
    is_linux_x64 = is_linux and platform.machine().lower() in ("x86_64", "amd64")
    run_asan = sys.platform in ("linux", "darwin")
    cc = find_cc() if run_asan else ""

    compilers = (("stage0", stage0), ("selfhost", selfhost))
    with tempfile.TemporaryDirectory(prefix="qq-issue52-") as tmp:
        work = Path(tmp)
        for case_name, source in POSITIVE_CASES.items():
            src = work / f"{case_name}.qq"
            src.write_text(source, encoding="utf-8")
            for label, compiler in compilers:
                tag = f"{case_name}_{label}"
                verify_interp(compiler, std_dir, src, tag)
                if run_asan:
                    verify_c11_asan(compiler, std_dir, src, work, tag, cc, detect_leaks=is_linux)
                if is_linux_x64 and label == "selfhost":
                    verify_direct_x64(compiler, std_dir, src, work, tag)

        neg_src = work / "negative_soundness_alias.qq"
        neg_src.write_text(NEGATIVE_SOUNDNESS_CASE, encoding="utf-8")
        for label, compiler in compilers:
            tag = f"negative_soundness_alias_{label}"
            verify_interp(compiler, std_dir, neg_src, tag)
            if run_asan:
                verify_c11_asan(compiler, std_dir, neg_src, work, tag, cc, detect_leaks=is_linux)
            if is_linux_x64 and label == "selfhost":
                verify_direct_x64(compiler, std_dir, neg_src, work, tag)

        for case_name, source in ESCAPE_REJECT_CASES.items():
            esc_src = work / f"{case_name}.qq"
            esc_src.write_text(source, encoding="utf-8")
            for label, compiler in compilers:
                verify_escape_rejected(compiler, std_dir, esc_src, f"{case_name}_{label}")

    print(
        f"PASS issue52 opt temp drop ({len(POSITIVE_CASES)} positive + 1 negative soundness + "
        f"{len(ESCAPE_REJECT_CASES)} escape reject cases, "
        f"asan={run_asan}, lsan={is_linux}, x86_64_linux={is_linux_x64})"
    )


if __name__ == "__main__":
    main()
