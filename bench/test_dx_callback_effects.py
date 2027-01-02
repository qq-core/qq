#!/usr/bin/env python3
"""Check E105 callback limits, effect origins and declaration fixes in both compilers."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
# The caller and the helper both permit sync. Only the callback excludes it.
LIMIT = """import std/par
run(f Fn() bool uses alloc) bool uses alloc sync: f()
probe(o *par.OneShot<uint>) bool uses alloc sync:
 run(|| o.send(1))
"""
WIDE = LIMIT.replace("uses alloc)", "uses alloc sync)")
# The callback's I/O can be known at the argument or resolved through the helper later.
NAMED = """import std/fs
narrow(f Fn() bool) bool: f()
probe(path str) bool uses io:
 cb=|| _exists(path)
 narrow(cb)
_exists(path str) bool: fs.exists(path)
"""
# The callback type supplies the effect without a callback body to point at.
OPAQUE = """apply<F>(f *F) uint: (*f)()
borrow(f *(OwnedFn() uint uses io)) uint: apply(f)
main(): assert(true)
"""
RECEIVER = """struct Box<T>: ptr *T
Box<T>.pull() uint: (*ptr)()
wrap<F>(f *F, n uint) Box<F>:
 _ = n
 Box<F>{f}
apply<F>(f *F) uint: (*f)()
borrow(a *(OwnedFn() uint uses io), b *(OwnedFn() uint uses io)) uint:
 wrap(a, apply(b)).pull()
main(): assert(true)
extra(n uint) uint:
 cb=move || { n }
 cb()
"""
# Cleanup adds io after the callback has flowed to two different bounds.
SHARED = """struct Receipt: n uint
Receipt.close() uses io: print_u(n)
left(f Fn() uint uses alloc sync) uint uses alloc sync: f()
right(f Fn() uint uses alloc state) uint uses alloc state: f()
probe(n uint) uint uses alloc io sync state:
 cb=|| {
  r=Receipt{n}
  n
 }
 left(cb)+right(cb)
"""

# A local and a temporary contribute the same effect. Use the first written
# location in both modes, including when the initializer contains the second.
PREFIX_TIE = """probe(a {a}, b {b}):
 _, t = (a, b)
"""
CLEANUP_ORDER = """struct A: n uint
A.close() uses io: print_u(n)
struct B: n uint
B.close() uses io: print_u(n)
probe() uint:
"""


SHARED_DROP = """import std/par
import std/str

struct Arg: shared par.Shared<str.Buf>

worker(arg Arg) uint{effects}:
 arg.shared.as_ref().as_str().len
"""


def forwarded_origins(check, flags):
    # Both callbacks fit either slot. Only the forwarded slot charges the caller.
    prefix = """pick(skip,task Fn() uint uses io) uint uses ..task: 0
read_n() uint uses io: 1
other() uint uses io: 2
pure() uint: 3
"""
    miss = "function 'probe' performs undeclared effect(s): io"
    reason = "passing 'read_n' to 'pick' requires io"
    call = "pick(task=read_n,skip=other)"
    site = "_leaf() uint: " + call
    glob = ("global 'saved' initializer performs disallowed effect(s): io. "
            "Initialize the value in a function with the required effects, then pass it where needed")
    fallible = """relay(f Fn() uint!bad(uint) uses io) uint!bad(uint) uses ..f: f()?
read_f() uint!bad(uint) uses io: fail bad(6)
allowed() uint!bad(uint) uses io: relay(read_f)?
probe() uint!bad(uint): relay(read_f)?"""
    cases = (
        ("probe() uint: " + call, 5, miss, 5, 25, reason, ["probe"]),
        (site + "\n_relay() uint: _leaf()\nmut saved=_relay()", 7, glob, 5, 25, reason, ["_relay", "_leaf"]),
        ("""probe(b bool) uint:
 pick(other,if b {
  _=pick(other,pure)
  pure
 } else: read_n)""", 5, miss, 9, 10, reason, ["probe"]),
        (fallible, 8, miss, 8, 31, "passing 'read_f' to 'relay' requires io", ["probe"]),
        ("_quiet() uint: read_n()\nprobe() uint: pick(other,_quiet)",
         6, miss, 5, 16, "calling 'read_n' requires io", ["probe", "_quiet"]),
        ("probe() uint: pick(other,|| read_n())", 5, miss, 5, 29, "calling 'read_n' requires io", ["probe", "closure"]),
    )
    origins = []
    for body, line, message, at, col, text, chain in cases:
        row = check(prefix + body + "\n", (line, 1, message, at, col, text), flags=flags)
        if row["origin"]["chain"] != chain:
            raise AssertionError(row)
        origins.append(row)
    check(prefix + "probe() uint: pick(other,pure)\n", flags=flags)
    return origins


def visitor_effects(check, flags):
    for api, args, result, call in (
        ("str.split_each", "s", "", " str.split_each(text,',',visit)"),
        ("str.lines_each", "s", "", " str.lines_each(text,visit)"),
        ("json.obj_each", "k,v", " bool", " _=json.obj_each(text,visit)"),
    ):
        module = api.split(".")[0]
        tail = " true" if result else " _=s"
        source = (f"import std/{module}\nimport std/time\nvisit({args} str){result} uses io:\n"
                  f" _=time.now()\n{tail}\nwalk(text str):\n{call}\n")
        check(source.replace("walk(text str):", "walk(text str) uses io:"), flags=flags)
        check(source.replace(" uses io", "").replace(" _=time.now()\n", ""), flags=flags)
        check(source, (6, 1, "function 'walk' performs undeclared effect(s): io",
                       7, call.index("visit") + 1, f"passing 'visit' to '{api}' requires io"), flags=flags)


def global_cleanup_effects(check, flags):
    types = "struct M: n uint\nM.close() uses alloc sync: _ = n\n"
    cases = (
        ("mut g uint = M{1}.n\n", 3, (3, 14), "calling 'M.close'", "alloc sync", []),
        ("struct Wrap: m M\nmut g uint = Wrap{M{1}}.m.n\n", 4, (4, 14), "of 'Wrap'", "alloc sync", []),
        ("_value() uint: M{1}.n\nmut g uint = _value()\n", 4, (3, 16), "calling 'M.close'", "alloc sync", ["_value"]),
        ("struct I: n uint\nI.close() uses io: print_u(n)\nmut g uint = M{1}.n + I{2}.n\n",
         5, (5, 14), "calling 'M.close'", "alloc io sync", []),
    )
    origins = []
    for body, line, (origin_line, col), reason, effects, chain in cases:
        msg = (f"global 'g' initializer performs disallowed effect(s): {effects}. "
               "Initialize the value in a function with the required effects, then pass it where needed")
        error = check(types + body,
                      (line, 1, msg, origin_line, col, f"implicit cleanup {reason} requires alloc sync"), flags=flags)
        if error["origin"]["chain"] != chain:
            raise AssertionError(error)
        origins.append(error)
    check(types + "main() uses alloc sync: assert(M{1}.n == 1)\n", flags=flags)
    return origins


def run(driver, folder, *, selfhost=False):
    def diagnostics(source, flags):
        (folder / "main.qq").write_text(source, encoding="utf-8")
        result = subprocess.run([driver, "check", "--json", *flags, "main.qq"], cwd=folder, text=True,
                                env={"QQ_STD": str(ROOT / "std"), "QQ_NO_CACHE": "1"},
                                capture_output=True, timeout=30)
        row = json.loads(result.stdout)
        errors = row.get("errors", [])
        if (result.returncode, row["ok"]) != (int(bool(errors)), not errors):
            raise AssertionError((driver, row))
        return errors

    def check(source, expected=None, *, flags=(), code="E105", has_fix=None):
        errors = diagnostics(source, flags)
        if len(errors) != int(expected is not None):
            raise AssertionError((driver, errors))
        if expected is None:
            return
        error, = errors
        if error["code"] != code:
            raise AssertionError((driver, error))
        if code != "E105":
            if (error["line"], error["col"]) != expected or "origin" in error:
                raise AssertionError((driver, error))
            return
        origin = error["origin"]
        detail = (error["line"], error["col"], error["msg"], origin["line"], origin["col"], origin["reason"])
        if detail != expected or (error["file"], origin["file"]) != ("main.qq", "main.qq"):
            raise AssertionError((driver, error))
        if has_fix is None:
            has_fix = error["msg"].startswith("function ")
        if ("fix" in error) != has_fix:
            raise AssertionError((driver, error))
        return error

    check(LIMIT, (4, 6, "closure performs undeclared effect(s): sync (callback permits only alloc)",
                  4, 9, "calling 'par.OneShot.send' requires sync"))
    check(WIDE)
    check(WIDE.replace(" sync:\n run", ":\n run"),
          (3, 1, "function 'probe' performs undeclared effect(s): sync", 4, 2, "calling 'run' requires sync"))
    check(SHARED, (6, 5, "closure performs undeclared effect(s): io (callback permits only alloc)",
                   7, 3, "implicit cleanup calling 'Receipt.close' requires io"))
    check(SHARED.replace("uses alloc state)", "uses state)"),
          (6, 5, "closure performs undeclared effect(s): io (callback permits no enforced effects)",
           7, 3, "implicit cleanup calling 'Receipt.close' requires io"))

    msg = "closure performs undeclared effect(s): io (callback permits no enforced effects)"
    reason = "calling 'fs.exists' requires io"
    direct = NAMED.replace("cb=|| _exists(path)", "cb=|| fs.exists(path)").rsplit("_exists(", 1)[0]
    def local_callable(source):
        return source.replace("narrow(f Fn() bool) bool: f()\n", "").replace(
            " cb=", " narrow=|f Fn() bool| f()\n cb=")

    indirect = local_callable(NAMED)
    io_msg = "function 'borrow' performs undeclared effect(s): io"
    mem_msg = "function 'borrow' performs undeclared effect(s): mem"
    mem_trust = OPAQUE.replace("uses io", "uses mem").replace(
        ": apply(f)\n", ":\n _ = trust { apply(f) }\n apply(f)\n")
    vec_source = """import std/vec as v
make() v.Vec<uint>: _items()
_items() v.Vec<uint>: [5]
empty() v.Vec<uint>: []
fixed() uint[1]: [5]
"""
    vec_msg = "function 'make' performs undeclared effect(s): alloc"
    literal = "allocating Vec literal requires alloc"
    global_vec = "import std/vec as v\nmut items v.Vec<uint> = [5]\n"
    global_msg = ("global 'items' initializer performs disallowed effect(s): alloc. "
                  "Initialize the value in a function with the required effects, then pass it where needed")
    cleanup_msg = "function 'probe' performs undeclared effect(s): io"
    worker_msg = "function 'worker' performs undeclared effect(s): "
    arg_cleanup = "implicit cleanup of 'Arg' requires "
    separate_drop = SHARED_DROP.replace(
        "worker(arg Arg) uint{effects}:\n",
        "struct Receipt: n uint\nReceipt.close() uses io: print_u(n)\n\n"
        "worker(arg Arg, r Receipt) uint{effects}:\n _ = r.n\n",
    )
    origins = []
    # Ordinary unpack plans can put two different cleanup calls at one span.
    for body in (" _, b = (A{1}, B{2})\n", " _, a = (B{2}, A{1})\n"):
        source = CLEANUP_ORDER.replace("probe() uint:", "probe():") + body
        origins.append(check(source, (5, 1, cleanup_msg, 6, 2, "implicit cleanup calling 'A.close' requires io")))
    short, long = "?OwnedFn()", "?OwnedFn() uint"
    alloc_msg = "function 'probe' performs undeclared effect(s): alloc"
    for a, b in ((short, long), (long, short)):
        origins.append(check(PREFIX_TIE.format(a=a, b=b),
                             (1, 1, alloc_msg, 2, 2, f"implicit cleanup of '{short}' requires alloc")))
    for flags in ((), ("--safety-cfg-cutover",)):
        if selfhost:
            # The inferred callback only acquires its effect when cleanup is inserted.
            source = """struct Item: mark uint
Item.close() uses io: print_u(mark)
_relay<G>(g G) uint: g()
_run<F>(f F) uint: _relay(f)
mut result=if true:
 n=7
 _run(|| {item=Item{n}; n})
else: 0
"""
            late = ("global 'result' initializer performs disallowed effect(s): io. "
                    "Initialize the value in a function with the required effects, then pass it where needed")
            drop_reason = "implicit cleanup calling 'Item.close' requires io"
            error = check(source, (5, 1, late, 7, 11, drop_reason), flags=flags)
            if error["origin"].get("chain") != ["closure"]:
                raise AssertionError(error)
            check(source.replace("uint: g()", "uint: 7"), flags=flags)
            # A direct call and a callback can both gain the same effect as an earlier builtin.
            mixed = source.replace(" n=7", " print_u(7)\n n=_add(7)") + "_add(n uint) uint:\n item=Item{n}\n n\n"
            check(mixed, (5, 1, late, 6, 2, "calling builtin 'print_u' requires io"), flags=flags)
            if not flags:
                # The initializer violates the freestanding rule once even when cleanup adds another effect.
                alloc = source.replace(" n=7", " n=early()") + "early() uint uses alloc: 7\n"
                rows = [e for e in diagnostics(alloc, ("--freestanding",)) if e["line"] == 5]
                if [e["code"] for e in rows] != ["E105", "E135", "E105"] or rows[-1]["msg"] != late:
                    raise AssertionError(rows)
        origins.extend(global_cleanup_effects(check, flags))
        origins.extend(forwarded_origins(check, flags))
        visitor_effects(check, flags)
        for source, effects, line, missing, required, fix in (
            (SHARED_DROP, "", 6, "alloc sync", "alloc sync", " uses alloc sync"),
            (SHARED_DROP, " uses alloc", 6, "sync", "sync", " sync"),
            (separate_drop, "", 9, "alloc io sync", "alloc sync", " uses alloc io sync"),
        ):
            error = check(source.format(effects=effects), (line, 1, worker_msg + missing,
                          line, 8, arg_cleanup + required), flags=flags)
            if error["fix"]["new"] != fix:
                raise AssertionError((driver, error))
            origins.append(error)
        check(SHARED_DROP.format(effects=" uses alloc sync"), flags=flags)
        for body, col, method in (
            (" b = B{2}\n A{1}.n\n", 2, "B.close"),
            (" x = A{1}.n\n b = B{2}\n x\n", 6, "A.close"),
            (" b = B{A{1}.n}\n b.n\n", 2, "B.close"),
        ):
            source = CLEANUP_ORDER + body
            origins.append(check(source, (5, 1, cleanup_msg, 6, col, f"implicit cleanup calling '{method}' requires io"), flags=flags))
            check(source.replace("probe() uint:", "probe() uint uses io:"), flags=flags)
        origins += [
            check(vec_source, (2, 1, vec_msg, 3, 23, literal), flags=flags),
            check(vec_source.replace("[5]\nempty", "v.with_cap<uint>(1)\nempty"),
                  (2, 1, vec_msg, 3, 23, "calling 'vec.with_cap' requires alloc"), flags=flags),
            check(global_vec, (2, 1, global_msg, 2, 25, literal), flags=flags),
            check(OPAQUE, (2, 1, io_msg, 2, 43, "calling 'apply' requires io"), flags=flags),
            check(OPAQUE.replace("apply", "_apply"),
                  (2, 1, io_msg, 2, 43, "calling '_apply' requires io"), flags=flags),
            check(mem_trust, (2, 1, mem_msg, 4, 2, "calling 'apply' requires mem"), flags=flags, has_fix=False),
            check(RECEIVER, (7, 1, io_msg, 8, 2, "calling 'Box.pull' requires io"), flags=flags),
        ]
        check(mem_trust.replace(" _ = trust { apply(f) }\n apply(f)", " trust { apply(f) }"), flags=flags)
        check(NAMED, (5, 9, msg, 6, 25, reason), flags=flags)
        check(indirect, (5, 9, msg, 6, 25, reason), flags=flags)
        check(local_callable(direct), (5, 9, msg, 4, 8, reason), flags=flags)
        check(indirect.replace("cb=|| _exists(path)", "cb Fn() bool uses io = || true"),
              (5, 9), flags=flags, code="E116")
        check(direct, (5, 9, msg, 4, 8, reason), flags=flags)
        check(NAMED.replace("f Fn() bool) bool: f()", "f Fn(uint) bool) bool: f(1)"),
              (5, 9), flags=flags, code="E116")
        check(NAMED.replace(" cb=|| _exists(path)", " exists=_exists(path)\n cb=|| exists"), flags=flags)
    return origins


def check_effect_fix_payload(stage0, selfhost, folder):
    source = 'say() uses io: puts("hi")\nplain(): _ = say\nmore() uses alloc: _ = say\nwide(\n x uint\n):\n _ = say\n'
    path = folder / "main.qq"
    path.write_text(source, encoding="utf-8")

    def fixes(driver):
        result = subprocess.run([driver, "check", "--json", "main.qq"], cwd=folder, text=True,
                                env={"QQ_STD": str(ROOT / "std"), "QQ_NO_CACHE": "1"},
                                capture_output=True, timeout=30)
        row = json.loads(result.stdout)
        errors = row.get("errors", [])
        if result.returncode != 1 or len(errors) != 3:
            raise AssertionError((driver, row))
        return [error["fix"] for error in errors]

    stage0_fixes = fixes(stage0)
    selfhost_fixes = fixes(selfhost)
    if stage0_fixes != selfhost_fixes:
        raise AssertionError((stage0_fixes, selfhost_fixes))
    if [(fix["line"], fix["new"]) for fix in selfhost_fixes] != [(2, " uses io"), (3, " io"), (6, " uses io")]:
        raise AssertionError(selfhost_fixes)
    if any(fix["old"] != "" or fix["p"][0] != fix["p"][1] for fix in selfhost_fixes):
        raise AssertionError(selfhost_fixes)


def check_forwarded_signature(compilers, folder):
    path = folder / "main.qq"
    path.write_text("""apply(cb Fn() uint uses io net) uint uses ..cb: cb()
ignore(a,b Fn() uint uses io net) uint uses alloc ..a ..b: 0
plain() uint uses io: 9
pure() uint: 0
""", encoding="utf-8")
    expected = {"apply": ["..cb"], "ignore": ["alloc", "..a", "..b"], "plain": ["io"], "pure": []}

    def sigs(driver, *flags):
        result = subprocess.run([driver, "sigs", *flags, path.name], cwd=folder, text=True,
                                env={"QQ_STD": str(ROOT / "std"), "QQ_NO_CACHE": "1"},
                                capture_output=True, timeout=30)
        if result.returncode or result.stderr:
            raise AssertionError((driver, flags, result))
        return result.stdout

    for driver in compilers:
        text = {line.split("(", 1)[0]: line for line in sigs(driver).splitlines() if "(" in line}
        doc = json.loads(sigs(driver, "--json"))
        fns = {fn["name"]: fn for module in doc["modules"] for fn in module.get("fns", [])}
        for name, effects in expected.items():
            actual = fns[name].get("effects", fns[name].get("uses", []))
            if actual != effects:
                raise AssertionError((driver, name, effects, actual))
            line = text[name]
            if effects and not line.endswith(" uses " + " ".join(effects)) or not effects and line != "pure() uint":
                raise AssertionError((driver, name, effects, line))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-callback-effects-") as td:
        stage0 = run(args.qqc.resolve(), Path(td))
        selfhost = run(args.qq.resolve(), Path(td), selfhost=True)
        if stage0 != selfhost:
            raise AssertionError((stage0, selfhost))
        check_effect_fix_payload(args.qqc.resolve(), args.qq.resolve(), Path(td))
        check_forwarded_signature((args.qqc.resolve(), args.qq.resolve()), Path(td))
    print("PASS callback effect limits, origins and fix payloads in both compilers")


if __name__ == "__main__":
    main()
