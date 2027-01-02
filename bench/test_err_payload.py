#!/usr/bin/env python3
"""Check the same typed error contracts with Stage 0 and Selfhost."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
VALID = """import dep
import std/str
type Read=field(uint)|column(uint)|eof
type Data=Read-eof
type Token=field(byte)
!sample(x ?uint) uint:
 n=x else fail field(4)
 n>0 else fail column(9)
 n
read(x ?uint) uint!Data: dep.get(x) catch {eof: 0}?
tail_result(x ?uint) uint!eof: x else fail eof
tail_return(x ?uint) uint!eof: return x else fail eof
poly<T>(x T) uint!bad(T): fail bad(x)
schema<T>(x T) uint!z(T)|Read|a|a(T)|z(T)|gone(T)-gone-field: fail z(x)
!inferred<T>(x T) uint: fail bad(x)
one(x ?uint) uint:
 a=read(x) !field(e)|column(e): e
 b=poly<byte>(2) catch bad(n): n as uint
 c=poly<uint>(4) !bad(n)|bad(n): n
 a+b+c+(poly<uint>(3) !bad(n): n)
fallback(n uint) uint: n+1
recover(n uint) str!bad(str.Buf) uses alloc:
 if n==0: fail bad(str.buf_from("empty"))
 b=str.buf_from("missing")
 n==1 else fail bad(b)
 "ok"
interpolate(x ?uint,n uint) uses alloc:
 _=f"{poly<uint>(3) !bad(d):d} {read(x) catch field(e)|column(e):e}"
 _=f"{poly<uint>(2) catch bad(m):0} {poly<uint>(1) !bad(t):t:04x}"
 _=f"{read(x) catch fallback(n):x}"
"""
DEP = """get(x ?uint) uint!eof|field(uint)|column(uint):
 n=x else fail eof
 if n==1: fail field(4)
 if n==2: fail column(9)
 n
"""

OWNER = """mut log=0
struct M: id uint
M.close() uses state: log+=id
give() uint!bad(M): fail bad(M{1})
"""
RELAY = OWNER + """relay(send bool) uint!left(M)|right(M):
 give() catch bad(v): {
  if send: fail left(v)
"""
VALID += RELAY + "  fail right(v)\n }\n"

# Each regression checks the responsible phase and source line.
INVALID = [
    ("E105", 5, OWNER + "read() uint: give() catch bad(v): v.id"),
    ("E105", 5, RELAY + "  v.id\n }"),
    ("E130", 9, """import std/str
give() uint!bad(str.Buf) uses alloc: fail bad(str.buf_from("text"))
read() uint uses alloc:
 view=""
 _=give() catch bad(v): {
  view=v.as_str()
  0
 }
 view.len"""),
    ("E010", 1, "read() uint!bad(uint,byte): fail bad(0)"),
    ("E010", 2, "type A=x(uint)|y\ntype B=A-x(uint)"),
    ("E010", 2, "!f() uint: fail bad(7)\ng() uint: f() !bad(n"),
    ("E018", 2, "!read(x ?uint) uint:\n n=x else bad(4)\n n"),
    ("E104", 2, "type A=bad(byte)|eof\nread() uint!A-bad: fail bad(1)"),
    ("E116", 1, "read() uint!bad(uint): fail bad"),
    ("E116", 2, "type A=bad(byte)|eof\ntype B=bad(uint)|stop\ntype Both=A|B"),
    ("E116", 2, "f() uint!bad(byte): fail bad(1)\ng() uint!bad(uint): f()?"),
    ("E116", 2, "f() uint!x(uint)|y(byte): fail x(1)\ng() uint: f() !x(n)|y(n): n"),
    ("E116", 2, "struct Row: text str\nread(s str) uint!bad(Row): fail bad(Row{s})"),
    ("E116", 1, "!read(s str) uint: fail bad(s)"),
    ("E116", 2, "type A=bad\ntype B=bad(uint)\ntype C=A|B"),
    ("E116", 5, "import std/vec\n!read(s str) uint uses alloc:\n v=vec.new<str>()\n v.push(s)\n fail bad(v)"),
    ("E105", 5, "mut log=0\nstruct M: id uint\nM.close() uses state: log+=id\n_give() void!bad(M): fail bad(M{1})\nread(): _=_give()"),
    ("E130", 7, "import std/vec\nf() uint!bad(uint) uses alloc:\n v=vec.new<uint>()\n v.push(42)\n s=v.as_slice()\n v.close()\n fail bad(s[0])"),
    ("E123", 6, "import std/vec\nf() uint!bad(Vec<uint>) uses alloc:\n v=vec.new<uint>()\n v.push(42)\n v.close()\n fail bad(v)"),
    ("E123", 6, "import std/vec\nf(x uint) uint!bad(Vec<uint>) uses alloc:\n v=vec.new<uint>()\n v.push(42)\n v.close()\n x>0 else fail bad(v)\n x"),
    ("E123", 6, "import std/vec\nf() uint!bad(Vec<uint>) uses alloc:\n v=vec.new<uint>()\n v.push(1)\n defer v.close()\n fail bad(v)"),
    ("E122", 5, "import std/str\nf(ok bool) str!bad(str.Buf) uses alloc:\n b=str.buf_from(\"text\")\n ok else fail bad(b)\n b"),
    ("E130", 8, """mut count=0
struct Item: n uint
Item.close() uses state: count+=n
read(a Item[1]) Item[1]!bad(Item[1]): fail bad(a)
main() uses state:
 p=&count
 size=(read([Item{2}]) catch bad(a): a).len
 assert(*p==size)"""),
]


def run(compiler, *args, status=0):
    p = subprocess.run([compiler, *args], text=True, capture_output=True, timeout=20)
    assert p.returncode == status, (compiler, args, p.returncode, p.stdout[:300], p.stderr[:300])
    return p.stdout


def bare_aliases(case, compilers):
    # A public alias can subtract a tag from a private alias without any payload declarations.
    case.write_text("type _All=missing|range\ntype Lookup=_All-range\n"
                    "read() uint!Lookup: fail missing\npkg probe() uint!_All: fail range\n")

    def inspect(exe, *flags, private=False):
        raw = run(exe, "sigs", "--json", "--no-deps", "--lines", *flags, case)
        mod, = json.loads(raw, object_pairs_hook=unique_keys)["modules"]
        aliases = mod.get("err_aliases", [])
        tags = {"Lookup": ["missing"]}
        funcs = {"read": tags["Lookup"]}
        if private:
            tags["_All"] = ["missing", "range"]
            funcs["probe"] = tags["_All"]
        assert {a["name"]: a["tags"] for a in aliases} == tags, mod
        assert all("err_payloads" not in a for a in aliases), aliases
        assert {f["name"]: f["errs"] for f in mod["fns"]} == funcs, mod
        if exe == compilers[-1]:
            lines = {"_All": 1, "Lookup": 2}
            assert all(a["line"] == lines[a["name"]] for a in aliases), aliases

    for exe in compilers:
        inspect(exe, "--layout")
    inspect(compilers[-1], "--pub")
    inspect(compilers[-1], private=True)


def alias_recovery(case, compilers):
    message = "'type' only names error sets. Write the type inline or define a struct"
    case.write_text("type Pair = (uint, str.Buf)\ntype Good = data((uint, byte))\ntype Ptr = ?*Pair\n")
    for compiler in compilers:
        errors = json.loads(run(compiler, "check", "--json", case, status=1))["errors"]
        rows = [(e["code"], e["line"], e["col"], e["msg"]) for e in errors]
        if rows != [("E011", 1, 13, message), ("E011", 3, 12, message)]:
            raise AssertionError((compiler, rows))

    case.write_text("type Read = bad(uint)\nsource() Read: 0\nother() Missing: 0\n")
    for compiler in compilers:
        errors = json.loads(run(compiler, "check", "--json", case, status=1))["errors"]
        rows = [(e["code"], e["line"], e["msg"]) for e in errors]
        if rows != [
            ("E102", 2, "'Read' names an error set. Write '!Read' after the return type"),
            ("E102", 3, "unknown type 'Missing'"),
        ]:
            raise AssertionError((compiler, rows))


def payload_binding_names(case, compilers):
    binding = "write only the payload type here. Bind the name in the catch arm"
    cases = (
        ("read() uint!bad(value uint): fail bad(7)\nhandled() uint: read() catch bad(value): value\n",
         1, 17, binding, "value "),
        ("type Fault=bad(data: (uint, byte))|missing\nread() uint!Fault: fail bad((7, 2 as byte))\n",
         1, 16, binding, "data: "),
        ("type Fault=bad(value (uint, byte))|missing\n", 1, 16, binding, "value "),
        ("type Fault=bad(value [2]uint)|missing\n", 1, 16, binding, "value "),
        ("type A=bad(uint)|missing\ntype B=A-bad(other uint)\n",
         2, 13, "subtract the bare error tag without its payload type", None),
        ("type E=peer.Fault(other uint)\n",
         1, 18, "qualified error aliases do not take a payload type", None),
    )
    for program, line, col, message, remove in cases:
        case.write_text(program)
        for compiler in compilers:
            report = run(compiler, "check", "--json", case, status=1)
            error, = json.loads(report)["errors"]
            assert (error["code"], error["line"], error["col"], error["msg"]) == ("E010", line, col, message), error
        if remove:
            case.write_text(program.replace(remove, "", 1))
            for compiler in compilers:
                run(compiler, "check", case)
    case.write_text("type Fault=read(Fn () uint)|own(OwnedFn () uint)|many(uint[2])\n")
    for compiler in compilers:
        run(compiler, "check", case)
    case.write_text("type Fault=bad(value\n$ uint)\n")
    for compiler in compilers:
        report = run(compiler, "check", "--json", case, status=1)
        errors = json.loads(report)["errors"]
        positions = [(e["code"], e["line"], e["col"]) for e in errors[:2]]
        assert positions == [("E006", 2, 1), ("E010", 2, 3)], errors
        assert all(e["msg"] != binding for e in errors), errors


def tag_calls(case, compilers):
    case.write_text(
        "type Read = short(uint)|eof\n"
        "parse() uint!Read: short(1)\n"
        "last() uint!Read: eof()\n"
        "plain() uint: short(1)\n"
        "partial() uint!Read-eof: eof()\n"
        "helper() Read: short(2)\n"
        "shadow<Read>() Read: short(1)\n"
        "main() uint: shadow<Missing>()\n"
        "nested() uint!bad(?Missing): bad(1)\n"
    )
    expected = [
        (2, 20, "undefined function 'short'. Raise this error with the statement 'fail short(value)'"),
        (3, 19, "undefined function 'eof'. Raise this error with the statement 'fail eof'"),
        (4, 15, "undefined function 'short'"),
        (5, 26, "undefined function 'eof'"),
        (6, 16, "undefined function 'short'. Raise this error with the statement 'fail short(value)'"),
        (7, 22, "undefined function 'short'"),
        (9, 30, "undefined function 'bad'"),
    ]
    for compiler in compilers:
        errors = json.loads(run(compiler, "check", "--json", case, status=1))["errors"]
        rows = [(e["line"], e["col"], e["msg"]) for e in errors if e["code"] == "E108"]
        if sorted(rows) != expected:
            raise AssertionError((compiler, errors))


def unique_keys(pairs):
    result = dict(pairs)
    assert len(result) == len(pairs), pairs
    return result


def nominal_conflicts(case, compilers):
    (case.parent / "schema.qq").write_text("struct Packet<T>: value T\n")
    header = "import schema\nstruct Code: n uint\n"
    for payload, value, actual, previous in (
        ("Code", "Code{17}", "rival.Code", "source.Code"),
        ("schema.Packet<Code>", "schema.Packet<Code>{Code{17}}",
         "schema.Packet<rival.Code>", "schema.Packet<source.Code>"),
    ):
        for name in ("source", "rival"):
            (case.parent / f"{name}.qq").write_text(
                header + f"type Read=missing|bad({payload})\nfetch() uint!Read: fail bad({value})\n"
            )
        prefix = "import source as api\nimport rival\ntype Public=api.Read-missing\n"
        case.write_text(prefix + "forward() uint!Public: api.fetch() catch {missing: 0}?\n")
        for compiler in compilers:
            sigs = run(compiler, "sigs", "--json", "--layout", "--no-deps", case)
            module, = json.loads(sigs)["modules"]
            alias, = module["err_aliases"]
            fn, = module["fns"]
            short = payload.replace("schema.", "")
            assert (alias["name"], alias["tags"], alias["err_payloads"]) == ("Public", ["bad"], {"bad": short}), alias
            assert (fn["name"], fn["errs"], fn["err_payloads"]) == ("forward", ["bad"], {"bad": short}), fn
        case.write_text(prefix + "forward() uint!Public: rival.fetch() catch {missing: 0}?\n")
        for compiler in compilers:
            bad, = json.loads(run(compiler, "check", "--json", case, status=1))["errors"]
            assert (bad["code"], bad["line"], bad["col"]) == ("E116", 4, 24), bad
            assert bad["msg"].startswith(f"error 'bad({actual})' conflicts with 'bad({previous})' at "), bad
            assert "source.qq:3. Use a different tag or remap the error in a handler" in bad["msg"], bad


def stack_edges(case, compilers):
    # The only path from main to the recursion is the failure value.
    for body in ("fail bad(walk(n))", "n==0 else fail bad(walk(n))\n n"):
        case.write_text("walk(n uint) uint:\n if n==0: return n\n walk(n-1)\n"
                        f"read(n uint) uint!bad(uint):\n {body}\n"
                        "main() uint: read(3) catch bad(v): v\n")
        for compiler in compilers:
            report = run(compiler, "check", "--json", "--stack-limit", "1024", case, status=1)
            error, = json.loads(report)["errors"]
            assert (error["code"], error["line"], error["col"]) == ("E136", 1, 1), error
            assert "recursion cycle 'walk -> walk'" in error["msg"], error

    # The close method is reachable only when the error is discarded.
    prefix = ("struct M: id uint\nM.close(): recur()\nread() uint!bad(M)|eof: fail bad(M{0})\n")
    for expr in ("read()", "read() catch _: 0", "read() catch eof: 0"):
        case.write_text(prefix + f"recur(): _={expr}\nmain(): recur()\n")
        for compiler in compilers:
            report = run(compiler, "check", "--json", "--stack-limit", "256", case, status=1)
            error, = json.loads(report)["errors"]
            assert error["code"] == "E136" and "recursion cycle" in error["msg"], error


def host_edges(case, compilers):
    # A discarded payload can close before the handler reads a borrowed global.
    body = OWNER.replace("!bad(M):", "!bad(M)|other:") + "main() uses state:\n p=&log\n _=give()"
    for tail, invalid in (
        ("\n _=*p", True),
        (" catch {other: 0, _: *p}", True),
        (" catch {other: *p, _: 0}", False),
        (" catch {bad: return, other: 0}\n _=*p", False),
    ):
        case.write_text(body + tail + "\n")
        for compiler in compilers:
            raw = run(compiler, "check", "--json", case, status=int(invalid))
            if invalid:
                error, = json.loads(raw)["errors"]
                assert error["code"] == "E130" and "log" in error["msg"], error

    for program, code in (
        (OWNER + "mut n=give() catch bad(m): m.id", "E105"),
        (OWNER + "main() uint!bad(M): give()?", "E105"),
        ("read() uint!bad(uint): fail bad(42)\nmut n=read()?", "E112"),
        ("mut n=if true { fail bad(42) } else { 0 }", "E112"),
    ):
        case.write_text(program + "\n")
        for compiler in compilers:
            raw = run(compiler, "check", "--json", case, status=1)
            assert json.loads(raw)["errors"][0]["code"] == code, raw


def catch_projection(case, compilers):
    # A selected payload moves to the projection. A named fallback must stay live.
    case.write_text("""import std/str
mut trace=0
struct Mark: n uint
Mark.close() uses state: trace=trace*10+n
choose(n uint) Mark!bad(Mark):
 if n>1: fail bad(Mark{n})
 Mark{n}
relay(n uint) Mark!bad(Mark): choose(n)?
maybe(n uint) ?Mark!bad(Mark):
 if n==0: return none
 if n==2: fail bad(Mark{n})
 Mark{n}
peek(n uint) ?uint uses state: (maybe(n) catch bad(m): m as ?Mark)?.n
items(n uint) Mark[1]!bad(Mark[1]):
 if n==2: fail bad([Mark{n}])
 [Mark{n}]
read(n uint) str.Buf!msg(str.Buf) uses alloc:
 if n==2: fail msg(str.buf_from("two"))
 str.buf_from("ok")
main() uses alloc state:
 for i in [1,2]:
  value=(relay(i) catch bad(m): (if m.n==i: m else: Mark{4}) as Mark).n
  length=(read(i) catch msg(b): b).len
  assert(value==i&&length==i+1)
 assert(trace==12)
 a=[Mark{5}]
 for i in [1,2,3]:
  count=(if i<3: (items(i) catch bad(m): m) else: a).len
  assert(count==1)
 assert(trace==1212&&a[0].n==5)
 n=(choose(6) catch bad(m): (choose(7) catch bad(z): m)).n
 assert(n==6&&trace==121276)
 trace=0
 for i in [0,1,2]: assert((peek(i) ?? 0)==i)
 assert(trace==12)
""")
    for compiler in compilers:
        report = json.loads(run(compiler, "check", "--warn-leaks", "--json", case))
        assert not report.get("warnings"), report
        run(compiler, "run", "-t", "interp", "--warn-leaks", case)


def empty_errors(case, compilers):
    case.write_text("""type Read = missing | bad(byte)
plain(x uint) uint: x
open(x uint) uint!: x
closed(x uint) uint!Read-Read: x
generic<T>(x T) T!bad(T)-bad: x
""")
    want = {"plain": None, "open": ["*"], "closed": [], "generic": []}
    for compiler in compilers:
        for flags in ((), ("--no-deps",)):
            raw = run(compiler, "sigs", "--json", *flags, case)
            mod, = json.loads(raw, object_pairs_hook=unique_keys)["modules"]
            fns = mod["fns"]
            if ({f["name"]: f.get("errs") for f in fns} != want
                    or any("err_payloads" in f for f in fns)):
                raise AssertionError((compiler, flags, fns))


def callback_literals(case, compilers):
    source = """narrow(cb fn(uint) uint!bad(byte)) uint: cb(0) catch { bad(b): b as uint }
empty(cb Fn(uint) uint!bad(?byte)) uint: cb(0) catch { bad(n): (n ?? 8) as uint }
own(cb OwnedFn(uint) uint!bad(byte)) uint uses alloc: cb(0) catch { bad(b): b as uint }
main() uses alloc:
 assert(narrow(|x| { if x==0: fail bad(7) else: x })==7)
 assert(empty(|x| { if x==0: fail bad(none) else: x })==8)
 assert(own(move |x| { if x==0: fail bad(9) else: x })==9)
"""
    case.write_text(source)
    for compiler in compilers:
        run(compiler, "run", "-t", "interp", "--warn-leaks", case)
    case.write_text(source.replace("bad(9)", "bad(300)"))
    for compiler in compilers:
        error, = json.loads(run(compiler, "check", "--json", case, status=1))["errors"]
        if error["code"] != "E116" or "300 out of range for 'byte'" not in error["msg"]:
            raise AssertionError(error)


def check(*compilers):
    if not __debug__:
        raise SystemExit("test_err_payload.py requires Python assertions")
    with tempfile.TemporaryDirectory(prefix="qq_errors_") as root:
        case = Path(root) / "main.qq"
        callback_literals(case, compilers)
        empty_errors(case, compilers)
        bare_aliases(case, compilers)
        alias_recovery(case, compilers)
        payload_binding_names(case, compilers)
        tag_calls(case, compilers)
        stack_edges(case, compilers)
        (case.parent / "dep.qq").write_text(DEP)
        case.write_text(VALID)
        for compiler in compilers:
            raw = run(compiler, "sigs", "--json", "--layout", "--no-deps", case)
            data = json.loads(raw, object_pairs_hook=unique_keys)["modules"][0]
            tags = {item["name"]: item.get("err_payloads") for item in data["err_aliases"] + data["fns"]}
            assert tags["Data"] == tags["sample"] == tags["read"] == {"column": "uint", "field": "uint"}, tags
            assert tags["Token"] == {"field": "byte"} and tags["poly"] == {"bad": "T"}, tags
            # Uninstantiated templates retain alias names and the first declaration of each tag.
            errs = {item["name"]: item.get("errs") for item in data["fns"]}
            assert errs["schema"] == ["Read", "a", "z"] and tags["schema"] == {"z": "T"}, data
            assert errs["inferred"] == ["*"] and tags["inferred"] is None, data
            lines = run(compiler, "sigs", "--no-deps", case).splitlines()
            assert "schema<T>(x T) uint!z(T)|Read|a|a(T)|z(T)|gone(T)-gone-field" in lines, lines
            assert "inferred<T>(x T) uint!" in lines, lines
        for style in ("--canon", "--pretty", "--dense"):
            case.write_text(VALID)
            formatted = run(compilers[-1], "fmt", style, case)
            case.write_text(formatted)
            assert formatted == run(compilers[-1], "fmt", style, case)
            for compiler in compilers:
                run(compiler, "check", case)
        (case.parent / "peer.qq").write_text("struct Code: n uint\n")
        case.write_text("type E=bad(peer.Code)\nonly_fn() uint!bad(peer.Code): 0\n")
        for compiler in compilers:
            run(compiler, "check", case)
        # An unused template has no ABI. Instantiate one with an owner and infer another from a failure.
        case.write_text("""import std/str
type State=bad(uint)|missing-bad
_dead<T>(x T) uint!bad(T): 7
!_unused<T>(x T) uint: fail bad(x)
relay<T>(x T) uint!bad(T): fail bad(x)
!infer<T>(x T) uint: fail bad(x)
main() uses alloc:
 n=relay(str.buf_from("copy")) catch bad(b): b.len
 assert(n==4)
test "inferred payload":
 n=infer<byte>(42) catch bad(b): b as uint
 assert(n==42)
""")
        for compiler in compilers:
            run(compiler, "run", "-t", "interp", "--warn-leaks", case)
            report = json.loads(run(compiler, "test", "-t", "interp", "--json", case))
            assert (report["total"], report["passed"]) == (1, 1), report
        catch_projection(case, compilers)
        host_edges(case, compilers)
        nominal_conflicts(case, compilers)
        for code, line, src in INVALID:
            case.write_text(src + "\n")
            previous = None
            for compiler in compilers:
                errors = json.loads(run(compiler, "check", "--json", case, status=1))["errors"]
                diag = [(e["code"], e["line"], e["col"], e["msg"]) for e in errors]
                assert diag[0][:2] == (code, line), (compiler, src, diag)
                assert previous is None or previous == diag, (src, previous, diag)
                previous = diag
    print(f"Typed error signatures, formatter and {len(INVALID)} diagnostics agree")


if __name__ == "__main__":
    check(*(sys.argv[1:] or (ROOT / "target/release/qqc", ROOT / "bin/qq")))
