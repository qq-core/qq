"""Shared callable execution and diagnostic checks."""

import json
import os
from pathlib import Path
import subprocess
import shutil

ROOT = Path(__file__).resolve().parents[1]


def run(exe, source, *args, status=0):
    out = subprocess.run(
        [str(exe), *args, source.name],
        cwd=source.parent,
        env=dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1", TMPDIR=str(source.parent)),
        text=True,
        capture_output=True,
        timeout=25,
        check=False,
    )
    if out.returncode != status:
        raise AssertionError((exe, args, source.read_text(), out.returncode, out.stdout, out.stderr))
    return out


def diagnostics(exe, source):
    row = json.loads(run(exe, source, "check", "--json", status=1).stdout)
    if row["ok"]:
        raise AssertionError((exe, row))
    return [(e["code"], e["line"], e["col"], e["msg"]) for e in row["errors"]]


def borrowed(compilers, source):
    # Shift the ordinal of stop when a narrow source enters the larger error set.
    source.write_text("""type Both=empty|stop
type Stop=Both-empty
mut calls=0
next(n uint) uint uses state:
 calls+=1
 n
named(n uint) uint!Stop:
 if n==0: fail stop
 n+2
invoke<T>(f Fn(T) T!Both,n T) T!Both: f(n)?
recover<F>(f F,n uint) uint: f(n) !_: 41
main() uses state panic:
 step=3
 f Fn(uint) uint!Both=|n| {
  if n==0: fail empty
  if n==1: fail stop
  n+step
 }
 narrow Fn(uint) uint!Stop=named
 a=invoke(named,next(0)) catch { empty: 7; stop: 9 }
 b=f(next(0)) catch { empty: 17; stop: 19 }
 c=f(next(1)) catch { empty: 27; stop: 29 }
 assert(calls==3 && a==9 && b==17 && c==29)
 assert(recover(f,3)==6 && recover(narrow,3)==5)
 assert((invoke(|n| n+8,4) !_: 0)==12)
""", encoding="utf-8")
    for exe in compilers:
        for target in ("interp", "native"):
            run(exe, source, "run", "-t", target)
    # Success with no payload, success with an owner and failure are different outcomes.
    source.write_text("""mut seen=0
struct Item: n uint
Item.close() uses state: seen+=n
make(n uint) ?Item!skip:
 if n==0: fail skip
 if n==1: return none
 Item{n}
read(f Fn(uint) ?Item!skip,n uint) uint!skip uses state:
 result=f(n)?
 if item=result: return item.n
 10
send(f Fn(uint) void!skip uses state,n uint)!skip uses state: f(n)?
main() uses state panic:
 assert((read(make,3) !_: 99)==3 && seen==3)
 assert((read(make,0) !_: 99)==99 && seen==3)
 assert((read(make,1) !_: 99)==10 && seen==3)
 step=4
 add Fn(uint) void!skip uses state=|n| {
  if n==0: fail skip
  seen+=n+step
 }
 send(add,0) !skip: seen+=2
 send(add,1) !_: assert(false)
 assert(seen==10)
""", encoding="utf-8")
    for exe in compilers:
        for target in ("interp", "native"):
            run(exe, source, "run", "-t", target, "--release")

    for program, code in (
        ("f(cb Fn() uint!): _=cb", "E116"),
        ("f(cb Fn() uint!{}): _=cb", "E116"),
        ("f(cb Fn() uint!bad(uint)): g Fn() uint!bad(byte)=cb", "E116"),
        ("f(cb fn() uint!bad(void)): _=cb", "E116"),
        ("f(cb Fn() uint!bad(NoSuchType)): _=cb", "E102"),
        ("f(): g Fn(uint) uint!stop=|n bool| 1", "E116"),
        ("f(): g Fn() uint!stop=|| { fail other }", "E116"),
        ("f(cb Fn() uint!stop uses io) uint!stop: cb()?", "E105"),
        ("f(n uint) (Fn() uint!stop): || n", "E122"),
        ("take(cb Fn() uint!stop): _=cb\nf(cb Fn() uint!other): take(cb)", "E116"),
    ):
        source.write_text(program + "\nmain(): return\n", encoding="utf-8")
        for exe in compilers:
            errors = diagnostics(exe, source)
            if [e[0] for e in errors] != [code]:
                raise AssertionError((exe, program, errors))

    # A second target with the same parameters must not hide a fallible store.
    for save in (False, True):
        program = """apply(cb Fn(*uint) void!cancel uses state) uses state:
 n=3
 cb(&n) !_: return
main() uses state:
 cb Fn(*uint) void!cancel uses state=|p| {
  if *p==0: fail cancel
  *p=4
 }
 apply(cb)
"""
        if save:
            program = "mut saved ?*uint=none\n" + program.replace("*p=4", "saved=p")
            program += "safe(): g Fn(*uint) void=|p| { _=p }\n"
        source.write_text(program, encoding="utf-8")
        for exe in compilers:
            for mode in ((), ("--safety-cfg-cutover",)):
                got = run(exe, source, "check", "--json", *mode, status=int(save))
                errors = json.loads(got.stdout).get("errors", [])
                rows = [(e["code"], e["line"], e["col"]) for e in errors]
                if rows != ([("E122", 4, 2)] if save else []):
                    raise AssertionError((exe, mode, rows))


def _transfers(compilers, source):
    # All three have a stateful function value. Only compatible targets affect the transferred pointer.
    for tags, target in (("bad", "read"), ("bad|empty", "read"), ("other", "plain")):
        source.write_text(f"""import std/par
import std/sync
mut count uint
read(n uint) uint!bad uses state: count+n
plain(n uint) uint!other: n
call(f fn(uint) uint!{tags}) uint: f(1) !_: return 0
main() uses alloc sync state:
 local fn(uint) uint!bad=read
 _=local
 f fn(uint) uint!{tags}={target}
 _=par.go(call,f) !thread: return
 _=par.shared(f)
 _=sync.chan<fn(uint) uint!{tags}>(1)
 _=par.spawn(move || {{ call(f) }}) !thread: return
""", encoding="utf-8")
        expected = [("E134", i, 4) for i in range(11, 15)] if target == "read" else []
        for exe in compilers:
            for mode in ((), ("--safety-cfg-cutover",)):
                out = run(exe, source, "check", "--json", *mode, status=int(bool(expected)))
                errors = json.loads(out.stdout).get("errors", [])
                rows = [(e["code"], e["line"], e["col"]) for e in errors if Path(e["file"]).name == source.name]
                if rows != expected:
                    raise AssertionError((exe, tags, mode, errors))

    # A local channel checks callback error payloads. Only worker and shared
    # boundaries check the ordinary return type.
    for ret, result, call, lines in (
        ("Ticket", "Ticket{n}", "t=f(1); t.n", range(10, 13)),
        ("uint!bad(Ticket)", "fail bad(Ticket{n})", "f(1) !_: return 0", range(10, 14)),
    ):
        source.write_text(f"""import std/par
import std/sync
mut count uint
struct Ticket: n uint
Ticket.close() uses state: count+=n
make(n uint) {ret}: {result}
call(f fn(uint) {ret}) uint uses state {{ {call} }}
main() uses alloc sync state:
 f fn(uint) {ret}=make
 _=par.go(call,f) !thread: return
 _=par.shared(f)
 _=par.spawn(move || {{ call(f) }}) !thread: return
 _=sync.chan<fn(uint) {ret}>(1)
""", encoding="utf-8")
        expected = [("E134", i, 4) for i in lines]
        for exe in compilers:
            for mode in ((), ("--safety-cfg-cutover",)):
                out = run(exe, source, "check", "--json", *mode, status=1)
                errors = json.loads(out.stdout).get("errors", [])
                rows = [(e["code"], e["line"], e["col"]) for e in errors if Path(e["file"]).name == source.name]
                if rows != expected:
                    raise AssertionError((exe, ret, mode, errors))


def pointers(compilers, source):
    _transfers(compilers, source)
    # Both instances have the same source expressions. Their argument and result layouts differ.
    source.write_text("""type Both=empty|stop
read(s const []uint) uint!stop: fail stop
hold(cb fn([]uint) uint!stop): _=cb
identity<T>(x T) T: x
reject<T>(x T) T!stop: fail stop
factory<T>(bad bool) (fn(T) T!Both):
 if bad: return reject<T>
 identity<T>
apply<T>(cb fn(T) T!Both,x T) T!Both: cb(x)?
main() uses panic:
 source fn(const []uint) uint!stop=read
 hold(source)
 ok=factory<uint>(false)
 failer=factory<bool>(true)
 err=factory<uint>(true)
 value=apply(ok,9) !_: 0
 status=failer(false) catch { empty: false; stop: true }
 n=err(9) catch { empty: 1; stop: 2 }
 other=apply(|n| { if n==0: fail empty; n+4 },0) catch { empty: 3; stop: 4 }
 assert(value==9 && status && n==2 && other==3)
""", encoding="utf-8")
    for exe in compilers:
        for target in ("interp", "native"):
            run(exe, source, "run", "-t", target, "--release")

        if clang := shutil.which("clang"):
            c = source.with_suffix(".c")
            run(exe, source, "build", "-t", "c11", "-o", str(c))
            subprocess.run([clang, "-std=c11", "-Werror=incompatible-function-pointer-types",
                            "-Werror=cast-function-type-strict",
                            "-fsyntax-only", str(c)], check=True, timeout=25)

    # Effects refer to the original target even when a result adapter is required.
    source.write_text("""mut seen=0
advance(n uint) uint!odd uses state { seen+=n; seen }
main():
 f fn(uint) uint!odd=advance
 _=f(3) !_: 0
""", encoding="utf-8")
    for exe in compilers:
        row = json.loads(run(exe, source, "check", "--json", status=1).stdout)
        error, = row["errors"]
        origin = error["origin"]
        if error["code"] != "E105" or (origin["line"], origin["col"]) != (4, 22):
            raise AssertionError(row)
        if origin["reason"] != "taking 'advance' as a function pointer requires state":
            raise AssertionError(row)

    for program in (
        'extern "consume" consume(cb fn(uint) uint!bad) uint',
        'struct Packet: cb fn(uint) uint!bad\nextern "consume" consume(p *Packet)',
        'f(): cb fn(uint) uint!bad=|n| { fail other }',
        'pass(cb fn(uint) uint!a): _=cb\nwrong(cb fn(uint) uint!b): pass(cb)',
    ):
        source.write_text(program + "\nmain(): return\n", encoding="utf-8")
        for exe in compilers:
            errors = diagnostics(exe, source)
            if [e[0] for e in errors] != ["E116"]:
                raise AssertionError((exe, program, errors))


def typed(compilers, source):
    # Raw and borrowed calls widen the error set. Two tags share an owning payload.
    source.write_text("""mut log=0
struct Ticket: id uint
Ticket.close() uses state: log=log*10+id
type Wide=anchor(byte)|left(Ticket)|right(Ticket)|stop
type Narrow=Wide-anchor
make(n uint) ?Ticket!Narrow:
 if n==0: return none
 if n==1: fail left(Ticket{n})
 if n==2: fail right(Ticket{n})
 if n==3: fail stop
 Ticket{n}
run(cb Fn(uint) ?Ticket!Wide,n uint) uint uses state:
 t=cb(n) catch {
  anchor: { return 99 }
  left(a): { return a.id+10 }
  right(b): { return b.id+20 }
  stop: { return 30 }
 }
 if live=t: return live.id
 0
inc(n uint) uint!bad(uint):
 if n>0: fail bad(n+20)
 n+9
recover(cb Fn(uint) uint!bad(uint),n uint) uint: cb(n) catch { bad(v): v }
exercise() uses alloc state panic:
 ptr fn(uint) uint!bad(uint)=inc
 use_cb OwnedFn(uint) uint!bad(uint)=move |n| { ptr(n)? }
 assert(recover(|n| use_cb(n)?,0)==9 && recover(|n| use_cb(n)?,1)==21)
 raw fn(uint) ?Ticket!Wide=make
 owned OwnedFn(uint) ?Ticket!Wide=move |n| { raw(n)? }
 assert(run(make,1)==11 && log==1)
 assert(run(|n| raw(n)?,2)==22 && log==12)
 assert(run(|n| owned(n)?,3)==30 && log==12)
 assert(run(|n| owned(n)?,0)==0 && log==12)
 assert(run(|n| owned(n)?,4)==4 && log==124)
 assert(run(|n| owned(n)?,2)==22 && log==1242)
main() uses alloc state panic:
 exercise()
 assert(log==1242)
""", encoding="utf-8")
    for exe in compilers:
        run(exe, source, "check", "--safety-cfg-cutover")
        for target in ("interp", "native"):
            run(exe, source, "run", "-t", target, "--release", "--warn-leaks")

    for kind in ("fn", "Fn", "OwnedFn"):
        # T appears only in the error payload. Both borrowed and owning slots supply it.
        source.write_text(f"""struct Record: n uint
take<T>(cb {kind}() uint!bad(T)) uses alloc: _=cb
forward(cb {kind}() uint!bad(Record)) uses alloc: take(cb)
""", encoding="utf-8")
        for exe in compilers:
            run(exe, source, "check")

        source.write_text(f"""struct A: value uint
struct B: value uint
take(cb {kind}() uint!bad(A)) uses alloc: _=cb
reject(cb {kind}() uint!bad(B)) uses alloc: take(cb)
""", encoding="utf-8")
        results = [diagnostics(exe, source) for exe in compilers]
        if results[0] != results[1] or [e[0] for e in results[0]] != ["E116"]:
            raise AssertionError((kind, results))

    _named_payload_inference(compilers, source)


def _named_payload_inference(compilers, source):
    source.write_text("""import std/str

mut _drops uint=0
struct Owned: text str.Buf
Owned.close() uses alloc state:
 _drops+=1
 text.close()

relay_owned<T>(cb Fn() uint!late(T) uses alloc) uint!bad(T) uses alloc:
 cb() catch {late(v): fail bad(v)}

struct Ticket: id uint
struct Frame<T>: value T
declared() uint!bad(Ticket): fail bad(Ticket{23})
scoped<T>(n byte,cb Fn() uint!stop|bad(T)) uint:
 cb() catch {
  stop: 0
  bad(v): v.id+uint(n)
 }
pointer<T>(cb fn() uint!bad(T)) uint: cb() catch { bad(v): v.id }
nested<T>(cb fn() uint!bad(Frame<T>)) uint: cb() catch { bad(v): uint(v.value)+T.size }
lift<T>(cb Fn() uint!late(T)) uint!bad(T): cb() catch { late(v): fail bad(v) }
anchored<T>(arg T,cb Fn() uint!bad(T)) uint:
 _=arg
 cb() catch { bad(v): v.id }
main() uses alloc state panic:
 length=relay_owned(cb=owned_later) catch bad(v): v.text.as_str().len
 assert(length==5&&_drops==1)
 value=relay_owned(owned_later) catch _: 47
 assert(value==47&&_drops==2)
 assert(scoped(cb=declared,n=byte(1))==24)
 assert(scoped(cb=mid,n=byte(2))==25)
 assert(pointer(later)==23 && nested(generic<byte>)==32)
 assert(anchored(Ticket{23},empty)==5)
mid() uint!: lift(leaf)?
leaf() uint!: fail late(Ticket{23})
later() uint: fail bad(Ticket{23})
generic<T>() uint!: fail bad(Frame<T>{31 as T})
empty() uint!: 5
owned_later() uint! uses alloc: fail late(Owned{str.buf_from("typed")})
""", encoding="utf-8")
    for exe in compilers:
        for profile in ((), ("--release",)):
            for target in ("interp", "native"):
                result = run(exe, source, "run", "-t", target, "--warn-leaks", *profile)
                if result.returncode or result.stdout or result.stderr:
                    raise ValueError((exe, target, result.returncode, result.stdout, result.stderr))
        result = run(exe, source, "check", "--safety-cfg-cutover")
        if result.returncode:
            raise ValueError((exe, result.returncode, result.stdout, result.stderr))

    cycle = """struct Ticket: id uint
relay<T>(cb Fn(uint) uint!bad(T), n uint) uint!bad(T):
 cb(n) catch { bad(v): { _=v.id; fail bad(v) } }
main() uses panic:
 value=first(1) catch { bad(v): v.id }
 assert(value==23)
first(n uint) uint!: relay(second,n)?
second(n uint) uint!:
 if n==0: fail bad(Ticket{23})
 relay(first,n-1)?
"""
    competing = """struct Ticket: id uint
small(n byte) uint: uint(n)
relay<A,B>(cb Fn(uint) uint!bad(A)|other(B),n uint) uint!bad(A)|other(B):
 cb(n) catch:
  bad(v):
   _=v.id
   fail bad(v)
  other(v):
   _=small(v)
   fail other(v)
main() uses panic:
 value=first(1) catch { bad(v): v.id; other(v): small(v) }
 marker=first(2) catch { bad(v): v.id; other(v): small(v) }
 assert(value==23&&marker==1)
"""
    first = """first(n uint) uint!:
 if n==2: fail other(byte(1))
 relay(second,n)?
"""
    second = """second(n uint)!:
 if n==0: fail bad(Ticket{23})
 relay(first,n-1)?
"""
    # An explicit helper inherits the provisional payload types until both rows settle.
    helper = """struct Ticket: id uint
small(n byte) uint: uint(n)
echo<T>(v T) T: v
relay<A,B>(cb Fn(uint) uint!bad(A)|other(B),n uint) uint!:
 cb(n) catch:
  bad(v):
   _=v.id
   fail bad(echo<A>(v))
  other(v):
   _=small(v)
   fail other(echo<B>(v))
main() uses panic:
 value=first(1) catch { bad(v): v.id; other(v): small(v) }
 marker=first(2) catch { bad(v): v.id; other(v): small(v) }
 assert(value==23&&marker==1)
"""
    early_first = """first(n uint) uint!:
 if n!=2: return relay(second,n)?
 fail other(byte(1))
"""
    early_second = """second(n uint)!:
 if n!=0: return relay(first,n-1)?
 fail bad(Ticket{23})
"""
    # An outer call must wait even when a receiver type is already known.
    nested = """struct Ticket: id uint
struct Reader<A>: seed A
decode<P>(f Fn() uint!late(P)) ?P:
 _=f() !late(v): return v
 none
Reader<A>.read<P>(f Fn() uint!late(P)) ?P:
 _=f() !late(v): return v
 none
item_id<X>(v ?X) uint:
 item=v else return 0
 item.id
main() uses panic:
 reader=Reader<byte>{3}
 assert(item_id(decode(later))==23)
 assert(item_id(reader.read(later))==23)
later() uint!: fail late(Ticket{23})
"""
    # The payload provider can also need its ordinary return type inferred.
    for program in (
        nested,
        cycle,
        cycle.replace("second(n uint) uint!", "second(n uint)!"),
        competing + first + second,
        competing + second + first,
        competing.replace("<A,B>", "<A>").replace("other(B)", "other(byte)") + first + second,
        competing.replace("<A,B>", "<A>").replace("other(B)", "other(byte)") + second + first,
        helper + early_first + early_second,
        helper + early_second + early_first,
    ):
        source.write_text(program, encoding="utf-8")
        for exe in compilers:
            run(exe, source, "check", "--safety-cfg-cutover")
            for target in ("interp", "native"):
                result = run(exe, source, "run", "-t", target, "--warn-leaks")
                if result.stdout or result.stderr:
                    raise ValueError((exe, target, result.stdout, result.stderr))

    source.write_text("""struct Ticket: id uint
struct Receipt: id uint
use_cb<T>(arg T,cb Fn() uint!bad(T)) uint:
 _=arg
 cb() catch { bad(v): v.id }
probe() uint: use_cb(Ticket{23},later)
later() uint!: fail bad(Receipt{23})
""", encoding="utf-8")
    for exe in compilers:
        errors = diagnostics(exe, source)
        want = [("E116", 6, 33, "callback errors are outside the declared error set")]
        if errors != want:
            raise ValueError((exe, errors))

    for declaration, body, message in (
        ("short() uint!bad(byte): fail bad(byte(1))", "take<fn() uint>(short)", "cannot convert fallible function"),
        ("short() uint!bad(byte): fail bad(byte(1))", "cb=short\n take<fn() uint>(cb)", "argument 1 of 'take'"),
        ("short() uint!: 1", "take(short)", "cannot convert fallible function"),
    ):
        source.write_text(f"take<T>(cb T): _=cb\nprobe():\n {body}\n{declaration}\n", encoding="utf-8")
        for exe in compilers:
            errors = diagnostics(exe, source)
            if [e[0] for e in errors] != ["E116"] or message not in errors[0][3]:
                raise ValueError((exe, errors))
