#!/usr/bin/env python3
"""Check private slot operations and typed OS entropy writes."""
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

SOURCE = """import std/crypto;import std/str;import std/vec;import std/mem
import _core_unsafe as slot
import ownership_exchange
const WIDTH=7
mut drops uint[WIDTH]
struct Owner: id byte, data byte[32]
Owner.close() uses state: drops[id]++
struct Zero:
enum Phase: Seed,Branch
mut retired=0
struct EmptyOwner: _align uint[0]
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

_check_cstr() uses alloc mem panic:
 src=str.buf_from("abcd")
 missing=slot.copy_cstr<str.Buf>(0 as const *byte,8)
 empty=slot.copy_cstr<str.Buf>(src.ptr+src.len,0)
 nul=slot.copy_cstr<str.Buf>("\\0x".ptr,2)
 full=slot.copy_cstr<str.Buf>(src.ptr,src.len)
 short=slot.copy_cstr<str.Buf>(src.ptr,2)
 src.close()
 part=slot.copy_cstr<str.Buf>("y\\0z".ptr,3)
 assert(missing.len==0&&empty.len==0&&nul.len==0&&part.as_str()=="y")
 full.push("e")
 views=vec.from<str>(["",full.as_str(),"",short.as_str()])
 views.retain(|p|(*p).len!=0)
 assert(views.len==2&&views[0]=="abcde"&&views[1]=="ab")

// Zero-sized owners can reach the count limit without exhausting storage.
_check_capacity(overflow bool) uses alloc state:
 before=retired
 v=vec.new<EmptyOwner>()
 v.push(EmptyOwner{})
 v.reserve(~0-1)
 assert(v.len==1&&v.cap==~0&&retired==before)
 if overflow: v.reserve(~0)
 v.close()
 assert(retired==before+1)

// Zero-sized elements let every append path reach the count limit without allocating.
_check_append(mode str) uses alloc:
 z Zero[1]
 n=~0-4
 v=vec.filled<Zero>(n,Zero{})
 v.push(Zero{})
 v.extend_from_within(n-1,n+1)
 v.extend_slice(z)
 v.extend_slice(z[..0])
 v.extend_from_within(~0,~0)
 assert(v.len==~0&&v.cap==~0)
 if mode=="append": v.extend_slice(z)
 if mode=="push": v.push(Zero{})
 if mode=="within": v.extend_from_within(0,1)

_permute_empty() uses state:
 z=[EmptyOwner{},EmptyOwner{},EmptyOwner{}]
 slot.swap_at(z,0,2)
 slot.swap_at(z,1,1)
 slot.rotate_right(z)
 slot.rotate_left(z)
 slot.reverse(z)
 assert(retired==0)

main() uses io alloc mem panic state sync:
 z Zero[3]
 if args_len()>1:
  x=[10,20,30]
  if arg(1)=="left": slot.swap_at(x,3,0)
  elif arg(1)=="right": slot.swap_at(x,0,3)
  elif arg(1)=="equal": slot.swap_at(x,3,3)
  elif arg(1)=="empty": slot.swap_at(x[..0],0,0)
  elif arg(1)=="owner-left"||arg(1)=="owner-right"||arg(1)=="owner-equal":
   // Index one is inside the array but outside the live slice.
   owners Owner[2]
   slot.swap_at(owners[..1],if arg(1)=="owner-right": 0 else: 1,if arg(1)=="owner-left": 0 else: 1)
  elif arg(1)=="zero-left": slot.swap_at(z,3,0)
  elif arg(1)=="zero-right": slot.swap_at(z,0,3)
  elif arg(1)=="zero-equal": slot.swap_at(z,3,3)
  elif arg(1)=="copy-src": mem.copy_within(z,0,2,2)
  elif arg(1)=="copy-wrap": mem.copy_within(z,~0,0,2)
  elif arg(1)=="copy-empty": mem.copy_within(z,4,4,0)
  elif arg(1)=="replace": ownership_exchange.out_of_bounds()
  elif arg(1)=="capacity": _check_capacity(true)
  elif arg(1)=="append"||arg(1)=="push"||arg(1)=="within": _check_append(arg(1))
  elif arg(1)=="enum-left"||arg(1)=="enum-right"||arg(1)=="enum-equal":
   v=vec.with_cap<Phase>(2)
   v.push(.Seed)
   v.swap(if arg(1)=="enum-right": 0 else: 1,if arg(1)=="enum-left": 0 else: 1)
  return
 mem.copy_within(z,3,3,0)
 ownership_exchange.check()
 _check_cstr()
 _check_wipe()
 _permute_empty()
 assert(retired==3)
 retired=0
 assert(Owner.size==33&&Zero.size==0&&EmptyOwner.size==0&&EmptyOwner.align==uint.align)
 unbacked=slot.storage<EmptyOwner>(7)
 assert((slot.storage<EmptyOwner>(0) as uint)==0&&(unbacked as uint)==EmptyOwner.align)
 slot.retire(&unbacked,2,7)
 assert(retired==5&&(unbacked as uint)==0)
 _check_capacity(false)
 _check_append("")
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
   slot.rotate_left(v[lo..hi])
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
RETAIN = "import std/vec\nselect(v *vec.Vec<str>): v.retain(|p|(*p).len!=0)\n"
PLAIN_SLOTS = """import std/mem;import std/opt
import _core_unsafe as core
struct Done:
struct Marker: _align uint[0]
Marker.close() {}
inc(x uint) uint: x+1
twice(x uint) uint: x*2
main() uses panic:
 a fn(uint) uint=inc;b fn(uint) uint=twice;mem.swap(&a,&b)
 slot ?fn(uint) uint=mem.replace(&a,b)
 prev=opt.replace(&slot,a) else trap()
 last=opt.take(&slot) else trap()
 assert(prev(5)==10&&last(5)==6&&slot==none)
 v=[prev,last,prev]
 core.swap_at(v,0,1)
 core.reverse(v)
 assert(v[0](5)==10&&v[1](5)==10&&v[2](5)==6)
 z=[Marker{},Marker{},Marker{}]
 core.swap_at(z,0,2)
 core.rotate_right(z)
 core.rotate_left(z)
 core.reverse(z)
 empty Done[3]
 mem.copy_within(empty,1,0,2)
 done ?Done=none
 assert(opt.replace(&done,Done{})==none&&opt.take(&done)!=none&&done==none)
"""
# Moving a Token preserves ownership. Only discarding one requires its close effect.
EFFECTS = """import std/mem
import std/opt
import std/vec
struct Token: id uint
Token.close() uses mem {}
swap(a,b *Token): mem.swap(a,b)
field(p *Token,x Token) Token: mem.replace(p,x)
element(v *vec.Vec<Token>,i uint,x Token) Token: v.replace(i,x)
take(p *?Token) ?Token: opt.take(p)
install(p *?Token,x Token) ?Token: opt.replace(p,x)
drop_set(v *vec.Vec<Token>,i uint,x Token) uses mem: v.set(i,x)
drop_tail(v *vec.Vec<Token>) uses mem: v.truncate(0)
drop_element(v *vec.Vec<Token>,i uint,x Token) uses mem: _=v.replace(i,x)
drop_field(p *Token,x Token) uses mem: _=mem.replace(p,x)
drop_take(p *?Token) uses mem: _=opt.take(p)
drop_install(p *?Token,x Token) uses mem: _=opt.replace(p,x)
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
RETURNED = """import std/mem
import std/str

from_slot() uses alloc:
 use owner=str.buf_from("a")
 slot=owner.as_str()
 saved=mem.replace(&slot,"b")
 owner.clear()
 _=saved.len

into_slot() uses alloc:
 use owner=str.buf_from("a")
 slot="b"
 _=mem.replace(&slot,owner.as_str())
 owner.clear()
 _=slot.len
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
ENTROPY_PROBES = """import _core_unsafe as core

struct Pair: before,first,second,after uint
struct Quartet: before,first uint,rest uint[3],after uint
const FIRST=0x0807_0605_0403_0201
const SECOND=0x100f_0e0d_0c0b_0a09

probe_pair(ok bool) uses io:
 pair=Pair{11 31 32 13}
 assert(core.seed<uint[2],uint>(&pair.first,&pair.second)==ok)
 assert(pair.before==11&&pair.after==13)
 if ok: assert(pair.first==FIRST&&pair.second==SECOND)
 else: assert(pair.first==31&&pair.second==32)

probe_quartet(ok bool) uses io:
 q=Quartet{17 1 [2,3,4] 19}
 assert(core.seed<uint[4],uint[3]>(&q.first,&q.rest)==ok)
 assert(q.before==17&&q.after==19)
 if ok:
  assert(q.first==FIRST&&q.rest[0]==SECOND&&q.rest[1]==0x1817_1615_1413_1211&&q.rest[2]==0x201f_1e1d_1c1b_1a19)
 else: assert(q.first==1&&q.rest[0]==2&&q.rest[1]==3&&q.rest[2]==4)

"""
PROBE_SEED = """probe_seed(ok bool) uses io:
 failed=false
 s=rand.seed_os() !rand {failed=true;rand.Rng{}}
 assert(failed!=ok)
 if ok:
  assert(s.s[0]==0x0807_0605_0403_0201&&s.s[1]==0x100f_0e0d_0c0b_0a09)
  assert(s.s[2]==0x1817_1615_1413_1211&&s.s[3]==0x201f_1e1d_1c1b_1a19)

"""
ENTROPY = """import std/map
import std/owned_map
import std/rand
""" + ENTROPY_PROBES + PROBE_SEED + """main() !rand uses io alloc:
 probe_pair(true)
 probe_pair(false)
 probe_quartet(false)
 probe_seed(true)
 zero=rand.seed_os()?
 assert(zero.s[0]==1&&zero.s[1]==0&&zero.s[2]==0&&zero.s[3]==0)
 a=map.u64_new_random()?
 b=map.str_new_random()?
 c=map.new_random<uint,uint>()?
 d=owned_map.new_random<uint>()?
 assert(a.seed==FIRST&&a.k1==SECOND&&b.seed==FIRST&&b.k1==SECOND&&c.seed==FIRST&&c.k1==SECOND)
 d.set("key",42)
 assert(d.get("key")==42)
 probe_seed(false)
 failed=false;_=map.u64_new_random() !rand {failed=true};assert(failed)
 failed=false;_=map.str_new_random() !rand {failed=true};assert(failed)
 failed=false;_=map.new_random<uint,uint>() !rand {failed=true};assert(failed)
 failed=false;_=owned_map.new_random<uint>() !rand {failed=true};assert(failed)
 puts("entropy ok")
"""
ENTROPY_PROVIDER = """#include <stddef.h>
#include <stdlib.h>

static const size_t widths[] = {16, 16, 32, 32, 32, 16, 16, 16, 16, 32, 16, 16, 16, 16};
static size_t call;

static void check_count(void) {
    if (call != sizeof(widths) / sizeof(widths[0])) abort();
}

int __wrap_getentropy(void *dst, size_t size) {
    if (call == 0 && atexit(check_count) != 0) abort();
    if (call >= sizeof(widths) / sizeof(widths[0]) || size != widths[call]) abort();
    const size_t i = call++;
    const int fail = i == 1 || i == 2 || i >= 9;
    unsigned char *bytes = dst;
    for (size_t j = 0; j < (fail ? size - 7 : size); ++j) bytes[j] = i == 4 ? 0 : (unsigned char)(j + 1);
    return fail ? -1 : 0;
}
"""
WASM_PROVIDER = """const {readFileSync} = require("node:fs")
const assert = require("node:assert/strict")

const [file, ...probes] = process.argv.slice(2)
const moduleBytes = new WebAssembly.Module(readFileSync(file))
for (const probe of probes) {
  const n = probe === "probe_pair" ? 16 : 32
  for (const ok of [true, false]) {
    let bytes
    const fill = (p, len, error) => {
      assert.equal(bytes, undefined)
      assert.equal(p % 8, 0)
      assert.equal(len, n)
      bytes = new Uint8Array(instance.exports.memory.buffer, p, len)
      bytes.subarray(0, ok ? n : n - 7).set(Array.from({length: ok ? n : n - 7}, (_, j) => j + 1))
      return ok ? 0 : error
    }
    const unexpected = () => assert.fail("unexpected host call")
    const instance = new WebAssembly.Instance(moduleBytes, {
      env: {sys_random: (p, n) => fill(p, n, -1), trap: unexpected},
      wasi_snapshot_preview1: {
        random_get: (p, n) => fill(p, n, 29),
        fd_write: unexpected,
        proc_exit: unexpected,
      },
    })
    instance.exports[probe](Number(ok))
    assert(bytes?.every(value => value === 0), `${probe} left staging bytes after ${ok ? "success" : "failure"}`)
  }
}
"""
INVALID_ENTROPY = """import _core_unsafe as core
main() uses io:
 a=1;b=2
 _=core.seed<bool[16],uint>(&a,&b)
 c byte[8]
 _=core.seed<uint[2],byte[8]>(&a,&c)
"""
SANITIZER_FLAGS = ("-std=c11", "-O2", "-g", "-fno-omit-frame-pointer", "-fno-strict-aliasing",
                   "-fsanitize=address,undefined", "-fno-sanitize-recover=all")
DIRECT_TARGETS = ("x86_64-linux", "aarch64-linux", "riscv64-linux")
INVALID = ("left", "right", "equal", "empty", "replace", "owner-left", "owner-right", "owner-equal",
           "zero-left", "zero-right", "zero-equal", "copy-src", "copy-wrap", "copy-empty",
           "enum-left", "enum-right", "enum-equal")
TRAP = re.compile(r"qq(?:c \[interp\]: trapped with code| trap) (0x[0-9a-f]{1,2}|[1-9][0-9]?)\b")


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
            part = owners[lo:hi]
            owners[lo:hi] = part[1:] + part[:1]
            yield "".join(owners)


def check_exchange(tmp, compiler):
    lines = [i for i, line in enumerate(STALE.splitlines(), 1) if line.startswith(" _=") and line.endswith(".len")]
    conflicts = [
        ("E132" if line.startswith(" mem.swap(") else "E130", i)
        for i, line in enumerate(CONFLICTS.splitlines(), 1)
        if line.startswith((" _=p.len", " mem.swap("))
    ]
    (tmp / "conflicts.qq").write_text(CONFLICTS, encoding="utf-8")
    (tmp / "returned.qq").write_text(RETURNED, encoding="utf-8")
    reads = [i for i, line in enumerate(RETURNED.splitlines(), 1) if line.endswith(".len")]
    cases = (("ownership_exchange.qq", []), ("stale.qq", [("E130", i) for i in lines]),
             ("conflicts.qq", sorted(conflicts)), ("returned.qq", [("E130", i) for i in reads]))
    drops = [("E105", i) for i, line in enumerate(EFFECTS.splitlines(), 1) if line.startswith("drop_")]
    for layout, source in (("stored", EFFECTS), ("empty", EFFECTS.replace(" id uint", ""))):
        ok, missing = f"{layout}_ok.qq", f"{layout}.qq"
        (tmp / ok).write_text(source, encoding="utf-8")
        (tmp / missing).write_text(source.replace(" uses mem:", ":"), encoding="utf-8")
        cases += ((ok, []), (missing, drops))
    for name, expected in cases:
        cmd = [str(compiler), "check", "--no-cache", "--json", "--library", "--safety-cfg-cutover", name]
        rc, out, err, expired = run_cmd(cmd, 60, tmp)
        if expired or err:
            raise ValueError(f"{cmd} timeout={expired}\n{err}")
        diagnostics = check_report(json.loads(out), rc, require_solver_work=True)
        if name == "returned.qq":
            # An extra diagnostic at a transfer or forwarding declaration cannot stand in for either read.
            transfers = {(name, i) for i, line in enumerate(RETURNED.splitlines(), 1) if "mem.replace(" in line}
            for module in ("mem.qq", "_core_unsafe.qq"):
                source = (Path(std_path()) / module).read_text(encoding="utf-8")
                transfers.update((module, i) for i, line in enumerate(source.splitlines(), 1)
                                 if line.startswith(("replace<T>(", "pkg replace<T>(")))
            diagnostics = [d for d in diagnostics if d["code"] != "E130" or
                           (Path(d["file"]).name, d["line"]) not in transfers]
        if expected == drops and any(d["level"] != "error" or not d["msg"].endswith(": mem") for d in diagnostics):
            raise ValueError(f"{cmd} expected errors for undeclared mem {diagnostics}")
        actual = sorted((d["code"], d["line"]) for d in diagnostics)
        if actual != expected or any(Path(d["file"]).name != name for d in diagnostics):
            raise ValueError(f"{cmd} unexpected diagnostics {diagnostics}")
    print(f"PASS {compiler.name} SCFG ownership exchange and stale view rejection")


def sanitizer_env():
    leaks = int(sys.platform == "linux")
    return dict(compiler_env(),
                ASAN_OPTIONS=f"detect_stack_use_after_return=1:abort_on_error=1:detect_leaks={leaks}",
                UBSAN_OPTIONS="halt_on_error=1:print_stacktrace=1")


def check_entropy(tmp, compiler, clang):
    (tmp / "entropy.qq").write_text(ENTROPY, encoding="utf-8")
    (tmp / "provider.c").write_text(ENTROPY_PROVIDER, encoding="utf-8")
    (tmp / "bad-entropy.qq").write_text(INVALID_ENTROPY, encoding="utf-8")

    reject = [compiler, "check", "--no-cache", "--json", "--safety-cfg-cutover", "bad-entropy.qq"]
    rc, out, err, expired = run_cmd(list(map(str, reject)), 60, tmp)
    if rc != 1 or err or expired:
        raise ValueError(f"{reject} exit={rc} timeout={expired}\n{out}{err}")
    errors = json.loads(out)["errors"]
    expected = [("E116", "OS word entropy requires a pair or quartet of uint words")] * 2
    if [(e["code"], e["msg"]) for e in errors] != expected:
        raise ValueError(f"unexpected entropy layout diagnostics {errors}")

    commands = (
        ([compiler, "check", "--no-cache", "--safety-cfg-cutover", "entropy.qq"], "", None),
        ([compiler, "build", "--release", "-t", "c11", "-o", "entropy.c", "entropy.qq"], "", None),
        ([clang, *SANITIZER_FLAGS, "-Wl,--wrap=getentropy", "entropy.c", "provider.c", "-lm", "-pthread",
          "-o", "entropy"], "", None),
        ([tmp / "entropy"], "entropy ok\n", sanitizer_env()),
    )
    for cmd, expected, settings in commands:
        rc, out, err, expired = run_cmd(list(map(str, cmd)), 60, tmp, settings)
        if rc != 0 or out != expected or err or expired:
            raise ValueError(f"{cmd} exit={rc} timeout={expired}\n{out}{err}")
    print(f"PASS {compiler.name} C11 ASan+UBSan seed layout and partial provider failure")


def check_entropy_staging(tmp, compiler, node):
    probes = ("probe_pair", "probe_quartet", "probe_seed")
    code = "import std/rand\n" + ENTROPY_PROBES + PROBE_SEED + "main() {}\n"
    (tmp / "staging.qq").write_text(code, encoding="utf-8")
    (tmp / "staging.cjs").write_text(WASM_PROVIDER, encoding="utf-8")
    exports = [word for probe in probes for word in ("--export", probe)]
    for target in ("wasm32", "wasm32-wasi"):
        artifact = tmp / f"staging-{target}.wasm"
        receipt = artifact.with_suffix(".json")
        commands = (
            [compiler, "build", "--release", "--verify-output", "--receipt", receipt, "-t", target,
             *exports, "-o", artifact, "staging.qq"],
            [node, "staging.cjs", artifact, *probes],
        )
        for cmd in commands:
            rc, out, err, expired = run_cmd(list(map(str, cmd)), 60, tmp)
            if rc != 0 or out or err or expired:
                raise ValueError(f"{cmd} exit={rc} timeout={expired}\n{out}{err}")
        verified_artifact(receipt.read_bytes(), artifact, target, release=True)
        print(f"PASS {compiler.name} {target} entropy staging after success and partial writes")


def replay(tmp, compiler, target, expected, strict=False, clang=None, runner=None):
    def run(cmd, code=None, settings=None):
        rc, out, err, expired = run_cmd(list(map(str, cmd)), 60, tmp, settings)
        if code is not None:
            if target == "wasm32-wasi":
                trap = err == f"qq trap 0x{code:08x}\n"
            else:
                match = TRAP.match(err)
                trap = match and int(match[1], 0) == code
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
        run([clang, *SANITIZER_FLAGS, source, "-lm", "-pthread", "-o", exe])
        settings = sanitizer_env()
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
        run([*program, mode], code=0x05, settings=settings)
    overflow = ("capacity", "append", "push", "within")
    for mode in overflow:
        run([*program, mode], code=0x12, settings=settings)
    count = len(out.splitlines()) - 1
    lane = "C11 ASan+UBSan" if target == "c11" else target
    print(f"PASS {compiler.name} {lane} {count} permutations, "
          f"{len(INVALID)} bounds traps, {len(overflow)} overflow traps")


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
        for name, source in (("main", SOURCE), ("stale", STALE), ("plain", PLAIN_SLOTS), ("retain", RETAIN)):
            (tmp / f"{name}.qq").write_text(source, encoding="utf-8")
        seed, qq = seed_copy(tmp, args.qqc.resolve()), args.qq.resolve()
        for flags in (("safety", "--json", "plain.qq"), ("safety", "--json", "retain.qq"),
                      ("run", "-t", "interp", "--strict-borrows", "plain.qq")):
            rc, out, err, expired = run_cmd([str(qq), *flags], 60, tmp)
            if rc or err or expired or (flags[0] == "safety" and json.loads(out)["reachable_trust_count"] != 0):
                raise ValueError(f"plain slots {flags} exit={rc} timeout={expired}\n{out}{err}")
        for compiler in (seed, qq):
            check_exchange(tmp, compiler)
            replay(tmp, compiler, "interp", expected, strict=compiler == qq)
            replay(tmp, compiler, "native", expected)
            if clang is not None:
                replay(tmp, compiler, "c11", expected, clang=clang)
                if sys.platform == "linux":
                    check_entropy(tmp, compiler, clang)
        if node := shutil.which("node"):
            check_entropy_staging(tmp, qq, node)
        for target in DIRECT_TARGETS:
            runner = direct_runner(target, ROOT)
            if runner is not None:
                replay(tmp, qq, target, expected, runner=runner)
        if wasmtime is not None:
            replay(tmp, qq, "wasm32-wasi", expected, runner=(Path(wasmtime).resolve(), "run"))


if __name__ == "__main__":
    main()
