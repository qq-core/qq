#!/usr/bin/env python3
"""Check scoped projection frames and optionally execute with SCFG-default compilers."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile

if __package__:
    from .cases import Case, destruction, pending
    from .cases.projection import _SLICE_PACK, _SLICE_READ
    from .safety_cfg_cutover import ROOT, check_expectation, invoke, signature
    from .scfg_cutover_report import check_fixture_paths
    from .scfg_test_args import matching_results, parse_compilers
else:
    from cases import Case, destruction, pending
    from cases.projection import _SLICE_PACK, _SLICE_READ
    from safety_cfg_cutover import ROOT, check_expectation, invoke, signature
    from scfg_cutover_report import check_fixture_paths
    from scfg_test_args import matching_results, parse_compilers


def fixtures():
    # Reuse the call, alias, loop and early-exit cases.
    for cases, name in ((destruction.CASES, "m3b_replace_field"), (pending.CASES, "m3b_replace_field_join")):
        yield next(case for case in cases if case.name == name)
    # The parent's lifetime crosses a 64-bit group boundary with its field.
    # A returned parent still needs the field flag initialized before a conditional close.
    locals_ = "".join(f" a{i}={i}\n" for i in range(64))
    yield Case("field_across_groups", "temporal", "run", "pass", f"""mut trace=0
struct Leaf: n uint
Leaf.close() uses state: trace=trace*10+n
struct Pair: a,b Leaf
change(p Pair,early bool) Pair uses state:
{locals_} if early: p.a.close()
 p.a=Leaf{{a3}}
 p
step(early bool) uses state:
 p=change(Pair{{Leaf{{1}},Leaf{{2}}}},early)
 assert(trace==1 && p.a.n==3)
main() uses state:
 step(false)
 assert(trace==123)
 trace=0
 step(true)
 assert(trace==123)
""")
    # A propagating catch after a move has no independent field to close.
    record = """struct Raw: n uint
Raw.close() uses mem: n+=1
struct Pair: a Raw, b uint
take(p Pair): trust { drop_val(&p) }
"""
    prefix = record + """mix(ok bool) uint!a|b:
 if ok: fail a
 fail b
"""
    for name, start, close, move, expected in (
        ("moved_parameter", "f(p Pair,ok bool) uint!a:\n", True, True, "pass"),
        ("moved_local", "f(ok bool) uint!a:\n p=Pair{Raw{1},0}\n" + locals_, True, True, "pass"),
        ("live_parent", "f(p Pair,ok bool) uint!a:\n", True, False, "err:E105"),
        ("live_field", "f(p Pair,ok bool) uint!a:\n", False, True, "err:E105"),
    ):
        body = start + (" trust { p.a.close() }\n" if close else "")
        body += " p.a=Raw{1}\n" + (" take(p)\n" if move else "")
        yield Case("field_catch_" + name, "cap", "check", expected, prefix + body + " mix(ok) catch { b: 0 }?\n")
    # The first syntactic write may initialize an empty field or close it in trust.
    # Take the parent so its own cleanup cannot supply a competing origin.
    record = record.replace("a Raw, b uint", "a,b Raw")
    for name, actions, site in (
        ("after_close", " trust { p.a.close() }\n p.a=Raw{1}\n p.a=Raw{2}", "8:2"),
        ("after_trust", " trust { p.a=Raw{1} }\n p.a=Raw{2}", "7:2"),
        ("other_arm", " if ok:\n  trust { p.a.close() }\n  p.a=Raw{1}\n else:\n  p.a=Raw{2}", "10:3"),
        ("sibling", " trust { p.a.close() }\n p.a=Raw{1}\n p.b=Raw{2}\n p.a=Raw{3}", "8:2"),
        ("deferred", " if ok:\n  defer { p.a=Raw{1} }\n  p.a=Raw{2}", "8:3"),
        ("reverse", " if ok:\n  defer { p.a=Raw{1} }\n  defer { p.b=Raw{2} }", "8:11"),
        ("shared_exit", " while ok:\n  defer { p.a=Raw{1} }\n  if p.b.n==1: break\n  p.b=Raw{2}\n  break", "7:11"),
    ):
        code = record + "f(p Pair,ok bool):\n" + actions + "\n take(p)\n"
        yield Case("field_origin_" + name, "cap", "check", "err:E105", code, must_contain=(f":{site}: note: implicit cleanup",))
    # Returning the aggregate excludes a parent close. The first field store
    # must only arm its flag, even though the second one does need cleanup.
    yield Case("field_rearm_twice", "temporal", "run", "pass", """mut trace=0
struct Leaf: n uint
Leaf.close() uses state: trace=trace*10+n
struct Box: item Leaf
change(x Box) Box uses state:
 x.item.close()
 x.item=Leaf{8}
 x.item=Leaf{7}
 x
step() uses state:
 x=change(Box{Leaf{1}})
 assert(trace==18 && x.item.n==7)
main() uses state:
 step()
 assert(trace==187)
""")
    # A projected Pack needs one hidden 32-byte owner, independent of slice depth.
    for extra, expected in ((0, "pass"), (1, "err:E117")):
        size = (1 << 30) - 32 + extra
        code = _SLICE_PACK + f"""read() uint uses alloc state:
 pad byte[{size}]
 _=pad[0]
 make(7).s[..][1..3].len
"""
        yield Case(f"slice_frame_{extra}", "temporal", "check", expected, code)
    # The selected owner survives the arm, the index and the scalar load.
    yield Case("joined_read", "temporal", "run", "pass", """mut trace=0
struct Handle: n uint,text str
Handle.close() uses state: trace=trace*10+n
make(n uint) Handle: Handle{n,"ok"}
pos() uint uses state { trace=trace*10+8; 0 }
choice(flag bool) uses state:
 assert((if flag: make(1) else: make(2)).n==(if flag: 1 else: 2))
 assert(trace==(if flag: 1 else: 2))
 trace=0
 assert((if flag: make(3) else: make(4)).text[pos()]=='o')
 assert(trace==(if flag: 83 else: 84))
 trace=0
 assert((match flag { true: make(5), false: make(6) }).n==(if flag: 5 else: 6))
 assert(trace==(if flag: 5 else: 6))
 trace=0
main() uses state:
 choice(true)
 choice(false)
 assert(make(7).text[pos()]=='o')
 assert(trace==87)
""", check_flags=("--warn-leaks",))
    # The temporary record closes after the scalar load while the borrowed bytes stay live.
    text_record = """import std/str
mut trace=0
struct Text: n uint,s str
Text.close() uses state: trace=trace*10+n
"""
    for name, value, alternate in (
        ("parameter", "s", "'b'"),
        ("conditional", 'if n==5: s elif n==6: "f" else: "g"', "'f'"),
    ):
        constructor = f"text(n uint,s str) Text: Text{{n,{value}}}\n"
        yield Case("string_field_" + name, "temporal", "run", "pass", text_record + constructor + f"""index() uint uses state {{ trace=trace*10+8; 0 }}
step(flag bool,s str) uses state:
 v=(if flag: text(5,s) else: text(6,s)).s[index()]
 assert(v==(if flag: 'b' else: {alternate}))
 assert(trace==(if flag: 85 else: 86))
main() uses alloc state:
 b=str.buf_from("borrowed-0123456789abcdefghijklmnop")
 s=b.as_str()
 step(true,s)
 trace=0
 step(false,s)
 assert(s[0]=='b')
""", check_flags=("--warn-leaks",))
    yield Case("string_field_escape", "temporal", "check", "err:E122", text_record + """text(n uint,s str) Text: Text{n,s}
escape() str uses alloc state:
 b=str.buf_from("borrowed-0123456789abcdefghijklmnop")
 text(5,b.as_str()).s
""")
    # A named arm stays live through the read and closes once at the end of its scope.
    yield Case("borrowed_arm", "temporal", "run", "pass", """mut trace=0
struct Handle: n uint,text str
Handle.close() uses state: trace=trace*10+n
make(n uint) Handle: Handle{n,"ok"}
choice(flag bool) uses state:
 keep=make(2)
 assert((if flag: make(1) else: keep).text[0]=='o')
 assert(trace==0 && keep.n==2)
main() uses state:
 choice(false)
 assert(trace==2)
""")
    # A transfer on one path must leave the other path's exit cleanup armed.
    yield Case("conditional_transfer", "temporal", "run", "pass", _SLICE_PACK + """take(x Pack) uses alloc state: x.close()
finish(p *Pack) uses alloc state: p.close()
choose(x Pack,first bool) Pack uses alloc state:
 y=make(2)
 if first: x else: y
run(flag bool) uses alloc state:
 x=make(3)
 y=make(4)
 if flag { take(x); finish(&y) }
main() uses alloc state:
 run(false)
 assert(trace==43)
 trace=0
 run(true)
 assert(trace==34)
 trace=0
 a=choose(make(1),true)
 assert(trace==2)
 a.close()
 b=choose(make(1),false)
 assert(trace==211)
 b.close()
 assert(trace==2112)
""")
    # A later argument can leave before the call takes the earlier owner.
    yield Case("pending_transfer", "temporal", "run", "pass", _SLICE_PACK + """gate(ok bool) uint!bad { ok else bad; 4 }
relay(x Pack,n uint) Pack: x
run(ok bool)!bad uses alloc state:
 x=make(7)
 y=relay(x,gate(ok)?)
 assert(trace==0)
 y.close()
main() uses alloc state:
 run(false) catch {bad: {}}
 assert(trace==7)
 trace=0
 run(true) catch {bad: assert(false)}
 assert(trace==7)
""")
    # Branch-local owners move to the result and must survive the index expression.
    yield Case("rebind", "temporal", "run", "pass", """mut trace=0
struct Mark: n uint
Mark.close() uses state: trace=trace*10+n
outer(c bool) uses state:
 a=Mark{3}
 b=Mark{4}
 v=(if c { a=Mark{5}; a } else { b=Mark{6}; b }).n+2
 assert(trace==if c: 3 else: 4)
 assert(v==if c: 7 else: 8)
conditional(c bool) uses state:
 a=Mark{1}
 if c: a.close()
 a=Mark{2}
 assert(trace==1)
main() uses state:
 outer(true)
 assert(trace==345)
 trace=0
 outer(false)
 assert(trace==463)
 trace=0
 conditional(false)
 assert(trace==12)
 trace=0
 conditional(true)
 assert(trace==12)
""", check_flags=("--warn-leaks",))
    yield Case("local_tail", "temporal", "run", "pass", """mut trace=0
struct Mark: n uint,text str
Mark.close() uses state: trace=trace*10+n
at() uint uses state {trace=trace*10+8;0}
main() uses state:
 for left in [true,false]:
  trace=0
  v=(if left { a=Mark{5,"x"}; a } else { b=Mark{6,"y"}; b }).text[at()]
  assert(trace==if left: 85 else: 86)
  assert(v==if left: 'x' else: 'y')
  trace=0
  n=(match left {true: {a=Mark{3,"x"};a},false: {b=Mark{4,"y"};b}}).n+2
  assert(n==trace+2)
""", check_flags=("--warn-leaks",))
    yield Case("slice_read", "temporal", "run", "pass", _SLICE_READ, check_flags=("--warn-leaks",))
    yield Case("slice_order", "temporal", "run", "pass", _SLICE_PACK + """pair() uses alloc state:
 named=make(1)
 assert(named.s[..].len==4 && trace==0)
 assert(make(2).s[..]==make(3).s[..] && trace==32)
 explicit=make(4)
 explicit.close()
 assert(trace==324)
main() uses alloc state:
 pair()
 assert(trace==3241)
""")


def effect_origins():
    resource = """struct R: s str
R.close() uses io: print_u(1)
"""
    getter = resource + "get(s str) R: R{s}\n"
    code = getter + 'pick(b bool) str: (if b: get("a") else: get("b")).s\n'
    yield (Case("joined_if_origin", "temporal", "check", "err:E105", code),
           (4, 20, "implicit cleanup calling 'R.close' requires io"))

    code = resource + """struct Wrap: r R
get(s str) Wrap: Wrap{R{s}}
pick(b bool) str: (match b { true: get("a"), false: get("b") }).r.s
"""
    yield (Case("joined_match_origin", "temporal", "check", "err:E105", code),
           (5, 20, "implicit cleanup of 'Wrap' requires io"))

    code = getter + """gate(b bool) bool uses io:
 print_u(2)
 b
pick(b bool) str: (if gate(b): get("a") else: get("b")).s
"""
    yield (Case("joined_written_effect", "temporal", "check", "err:E105", code),
           (7, 23, "calling 'gate' requires io"))


def execute(binary, direct, source):
    # The cutover flag is check-only. Build and run with the caller's default mode.
    def run(*args):
        subprocess.run(args, cwd=source.parent, check=True, timeout=60,
                       env=dict(os.environ, QQ_STD=str(ROOT / "std"), ASAN_OPTIONS="detect_leaks=1", UBSAN_OPTIONS="halt_on_error=1"))

    run(binary, "build", "-t", "c11", "-o", "out.c", source)
    run("clang", "-std=c11", "-O1", "-g", "-fno-omit-frame-pointer", "-fsanitize=address,undefined",
        "out.c", "-lm", "-pthread", "-o", "program")
    run("./program")
    if direct:
        run(binary, "build", "--release", "-t", "x86_64-linux", "-o", "direct", source)
        run("./direct")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", action="store_true", help="run sanitized C11 and native Linux x64 with the supplied compilers' default builds")
    args = argparse.Namespace()
    binaries, _ = parse_compilers(parser, namespace=args)
    with tempfile.TemporaryDirectory() as folder:
        cases = [(case, None) for case in fixtures()]
        cases.extend(effect_origins())
        for case, expected_origin in cases:
            source = Path(folder) / (case.name + ".qq")
            source.write_text(case.code, encoding="utf-8")
            results = []
            for binary in binaries:
                rows, _, status = invoke(binary, case, source, source.parent, ROOT, case.check_flags, 30, True)
                check_fixture_paths(rows, source, source.parent)
                check_expectation(case, rows, status)
                if expected_origin is not None:
                    row, = rows
                    origin = row["origin"]
                    actual = (origin["line"], origin["col"], origin["reason"])
                    if actual != expected_origin:
                        raise AssertionError((case.name, binary, expected_origin, actual))
                results.append(signature(rows, source.parent))
                if args.runtime and case.kind == "run":
                    execute(binary, binary == binaries[-1], source)
            if not matching_results(results):
                raise AssertionError((case.name, results))
            print(case.name, "passed")


if __name__ == "__main__":
    main()
