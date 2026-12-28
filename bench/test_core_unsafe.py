#!/usr/bin/env python3
"""Replay the private slot operations on every subslice of seven distinct owners."""
import argparse
import json
from pathlib import Path
import re
import shutil
import sys
import tempfile

from direct_host import direct_runner, verified_artifact
from scfg_cutover_report import check_report
from seed_fixture import ROOT, seed_copy
from torture_output import compiler_env, diff_lines, run_cmd, std_path

SOURCE = """import std/crypto
import std/vec
import _core_unsafe as slot
import ownership_exchange
const WIDTH=7
mut drops uint[WIDTH]
struct Owner: id byte, data byte[32]
Owner.close() uses state: drops[id]++
struct Zero:
enum Phase: Seed,Branch
mut retired=0
struct EmptyOwner:
EmptyOwner.close() uses state: retired++

mark(i,j uint) byte: (i*37+j*13+11) as byte

emit(s const []Owner) uses io state:
 value=1
 for i..WIDTH:
  id=s[i].id as uint
  assert(id<WIDTH&&drops[i]==0)
  for j..32: assert(s[i].data[j]==mark(id,j))
  value=value*10+id
 print_u(value)

main() uses io alloc mem panic state sync:
 z Zero[3]
 if args_len()>1:
  x=[10,20,30]
  if arg(1)=="left": slot.swap_at(x,3,0)
  elif arg(1)=="right": slot.swap_at(x,0,3)
  elif arg(1)=="equal": slot.swap_at(x,3,3)
  elif arg(1)=="empty": slot.swap_at(x[..0],0,0)
  elif arg(1)=="zero": slot.swap_at(z,0,3)
  elif arg(1)=="replace": ownership_exchange.out_of_bounds()
  elif arg(1)=="enum-left"||arg(1)=="enum-right"||arg(1)=="enum-equal":
   v=vec.with_cap<Phase>(2)
   v.push(.Seed)
   v.swap(if arg(1)=="enum-right": 0 else: 1,if arg(1)=="enum-left": 0 else: 1)
  return
 ownership_exchange.check()
 _check_wipe()
 slot.swap_at(z,0,2)
 slot.rotate_right(z)
 slot.reverse(z)
 unbacked=slot.storage<EmptyOwner>(7)
 assert((unbacked as uint)==0)
 slot.retire(&unbacked,2,7)
 assert(retired==5&&(unbacked as uint)==0)
 assert(Owner.size==33&&Zero.size==0)
 v=vec.with_cap<Owner>(WIDTH)
 for i..WIDTH:
  x=Owner{id=i as byte}
  for j..32: x.data[j]=mark(i,j)
  v.push(x)
 for lo..WIDTH+1:
  for n..WIDTH-lo+1:
   hi=lo+n
   for i..n:
    for j..n:
     slot.swap_at(v[lo..hi],i,j)
     emit(v[..])
   slot.rotate_right(v[lo..hi])
   emit(v[..])
   slot.reverse(v[lo..hi])
   emit(v[..])
 v.close()
 for i..WIDTH: assert(drops[i]==1)
 puts("closed")

struct WipeRecord: tag byte,value u64,tail byte

_check_wipe() uses panic:
 bytes byte[43]
 widths uint[7]=[0,1,7,8,9,17,33]
 for off..8:
  for n in widths:
   for i..bytes.len: bytes[i]=(i+1) as byte
   crypto.ct_zero_slice(bytes[off..off+n])
   for i..bytes.len:
    want=if i>=off&&i<off+n: 0 else: (i+1) as byte
    assert(bytes[i]==want)
 rows WipeRecord[2]=[WipeRecord{tag=1 value=2 tail=3},WipeRecord{tag=4 value=5 tail=6}]
 crypto.ct_zero_val(&rows[0])
 assert(rows[0].tag==0&&rows[0].value==0&&rows[0].tail==0)
 assert(rows[1].tag==4&&rows[1].value==5&&rows[1].tail==6)
 z Zero[2]
 crypto.ct_zero_slice(z[..]);crypto.ct_zero_val(&z[0])
"""
CONFLICTS = """import std/mem
import std/opt
import std/str
import std/vec

vec_replace() uses alloc:
 v=vec.new<str.Buf>()
 v.push(str.buf_from("before"))
 p=v.at(0) else return
 _=v.replace(0,str.buf_from("after"))
 _=p.len

opt_take() uses alloc:
 slot ?str.Buf=str.buf_from("before")
 p=opt.as_ref(&slot) else return
 _=opt.take(&slot)
 _=p.len

opt_replace() uses alloc:
 slot ?str.Buf=str.buf_from("before")
 p=opt.as_ref(&slot) else return
 _=opt.replace(&slot,str.buf_from("after"))
 _=p.len

aliased_swap() uses alloc:
 owner=str.buf_from("live")
 p=&owner
 mem.swap(p,p)
"""
STALE = """import std/mem
import std/str
main() uses alloc:
 s=str.buf_from("one")
 view=s.as_str()
 _=mem.replace(&s,str.buf_new())
 _=view.len

left() uses alloc:
 owner=str.buf_from("left")
 a=owner.as_str()
 b="right"
 mem.swap(&a,&b)
 owner.clear()
 _=b.len

right() uses alloc:
 owner=str.buf_from("right")
 a="left"
 b=owner.as_str()
 mem.swap(&a,&b)
 owner.clear()
 _=a.len
"""
DIRECT_TARGETS = ("x86_64-linux", "aarch64-linux", "riscv64-linux")
INVALID = ("left", "right", "equal", "empty", "zero", "replace", "enum-left", "enum-right", "enum-equal")
BOUNDS = re.compile(r"qq(?:c \[interp\]: trapped with code| trap) (?:0x0?5|5)\b")


def model():
    owners = list("0123456")
    for lo in range(len(owners) + 1):
        for hi in range(lo, len(owners) + 1):
            for i in range(lo, hi):
                for j in range(lo, hi):
                    owners[i], owners[j] = owners[j], owners[i]
                    yield "".join(owners)
            part = owners[lo:hi]
            owners[lo:hi] = part[-1:] + part[:-1]
            yield "".join(owners)
            owners[lo:hi] = reversed(owners[lo:hi])
            yield "".join(owners)


def check_exchange(tmp, compiler):
    lines = [i for i, line in enumerate(STALE.splitlines(), 1) if line.startswith(" _=") and line.endswith(".len")]
    conflicts = [
        ("E132" if line.startswith(" mem.swap(") else "E130", i)
        for i, line in enumerate(CONFLICTS.splitlines(), 1)
        if line.startswith((" _=p.len", " mem.swap("))
    ]
    (tmp / "conflicts.qq").write_text(CONFLICTS, encoding="utf-8")
    cases = (("ownership_exchange.qq", []), ("stale.qq", [("E130", i) for i in lines]),
             ("conflicts.qq", sorted(conflicts)))
    for name, expected in cases:
        cmd = [str(compiler), "check", "--no-cache", "--json", "--library", "--safety-cfg-cutover", name]
        rc, out, err, expired = run_cmd(cmd, 60, tmp)
        if expired or err:
            raise ValueError(f"{cmd} timeout={expired}\n{err}")
        diagnostics = check_report(json.loads(out), rc, require_solver_work=True)
        actual = sorted((d["code"], d["line"]) for d in diagnostics)
        if actual != expected or any(Path(d["file"]).name != name for d in diagnostics):
            raise ValueError(f"{cmd} unexpected diagnostics {diagnostics}")
    print(f"PASS {compiler.name} SCFG ownership exchange and stale view rejection")


def replay(tmp, compiler, target, expected, strict=False, clang=None, runner=None):
    def run(cmd, bounds=False, settings=None):
        rc, out, err, expired = run_cmd(list(map(str, cmd)), 60, tmp, settings)
        if bounds:
            trap = err == "qq trap 0x00000005\n" if target == "wasm32-wasi" else BOUNDS.match(err)
            ok = rc == 1 and not out and trap
            if settings is not None:
                ok = ok and len(err.splitlines()) == 1
        else:
            ok = rc == 0 and not err
        if expired or not ok:
            raise ValueError(f"{cmd} exit={rc} timeout={expired}\n{out}{err}")
        return out

    flags = ("--release", "--warn-leaks", "-t", target)
    settings = None
    if target == "interp":
        extra = ["--strict-borrows"] if strict else []
        program = [compiler, "run", *flags, *extra, "main.qq", "--"]
    elif target == "c11":
        source = tmp / f"{compiler.name}.c"
        exe = tmp / f"{compiler.name}-sanitized"
        run([compiler, "build", *flags, "-o", source, "main.qq"])
        run([clang, "-std=c11", "-O2", "-g", "-fno-omit-frame-pointer", "-fno-strict-aliasing",
             "-fsanitize=address,undefined", "-fno-sanitize-recover=all", source, "-lm", "-pthread", "-o", exe])
        leaks = int(sys.platform == "linux")
        settings = dict(compiler_env(),
                        ASAN_OPTIONS=f"detect_stack_use_after_return=1:abort_on_error=1:detect_leaks={leaks}",
                        UBSAN_OPTIONS="halt_on_error=1:print_stacktrace=1")
        program = [exe]
    else:
        exe = tmp / f"{compiler.name}-{target}"
        direct = []
        if runner is not None:
            receipt = tmp / f"{target}.json"
            direct = ["--verify-output", "--receipt", receipt]
        if run([compiler, "build", *flags, *direct, "-o", exe, "main.qq"]):
            raise ValueError(f"unexpected compiler output for {target}")
        if runner is not None:
            verified_artifact(receipt.read_bytes(), exe, target, release=True)
        program = [*(runner or ()), exe]
    out = run(program, settings=settings)
    if out != expected:
        raise ValueError("\n".join(diff_lines("model", str(program), expected, out)))
    for mode in INVALID:
        run([*program, mode], bounds=True, settings=settings)
    count = len(out.splitlines()) - 1
    lane = "C11 ASan+UBSan" if target == "c11" else target
    print(f"PASS {compiler.name} {lane} {count} permutations and {len(INVALID)} bounds traps")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--sanitize", action="store_true", help="Run Clang ASan and UBSan on both C11 outputs")
    parser.add_argument("--wasmtime", type=Path, help="Run WASI with this executable, defaulting to PATH lookup")
    args = parser.parse_args()
    wasmtime = shutil.which(str(args.wasmtime.resolve()) if args.wasmtime else "wasmtime")
    if args.wasmtime and wasmtime is None:
        parser.error("--wasmtime requires an executable")
    clang = shutil.which("clang") if args.sanitize else None
    if args.sanitize and clang is None:
        parser.error("--sanitize requires Clang")
    expected = "".join(f"1{state}\n" for state in model()) + "closed\n"
    with tempfile.TemporaryDirectory(prefix="qq_slots_") as work:
        tmp = Path(work)
        # Give the fixture package visibility without changing the source or its exports.
        shutil.copyfile(Path(std_path()) / "_core_unsafe.qq", tmp / "_core_unsafe.qq")
        shutil.copyfile(ROOT / "bench/ownership_exchange.qq", tmp / "ownership_exchange.qq")
        (tmp / "main.qq").write_text(SOURCE, encoding="utf-8")
        (tmp / "stale.qq").write_text(STALE, encoding="utf-8")
        seed, qq = seed_copy(tmp, args.qqc.resolve()), args.qq.resolve()
        for compiler in (seed, qq):
            check_exchange(tmp, compiler)
            replay(tmp, compiler, "interp", expected, strict=compiler == qq)
            replay(tmp, compiler, "native", expected)
            if clang is not None:
                replay(tmp, compiler, "c11", expected, clang=clang)
        for target in DIRECT_TARGETS:
            runner = direct_runner(target, ROOT)
            if runner is not None:
                replay(tmp, qq, target, expected, runner=runner)
        if wasmtime is not None:
            replay(tmp, qq, "wasm32-wasi", expected, runner=(Path(wasmtime).resolve(), "run"))


if __name__ == "__main__":
    main()
