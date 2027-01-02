#!/usr/bin/env python3
"""Check closes and replacements in borrowed and owning closure bodies."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

from cases import Case
from safety_cfg_cutover import invoke
from safety_cfg_parity import ROOT, compare, run


HEADER = """struct Owner: n uint
Owner.close(): n=0
struct Record: inner Owner
retire(p *Owner): p.close()
finish(o Owner): o.close()
struct Guard: p *Owner, n uint
Guard.close(): n=0
make(p *Owner) Guard: Guard{p,1}
"""
OWNED = "cannot close a captured owner inside an owned closure"


def borrowed(name):
    return f"cannot close captured variable '{name}' inside closure"


def cases():
    replace = "cannot drop the old value automatically (mutate in place or assign directly to the owner)"
    borrowed_move = ("cannot move captured owning variable 'o' out of closure "
                     "(create the value inside the closure or transfer ownership where it is defined)")
    for prefix, literal in (("borrowed", "||"), ("owned", "move ||")):
        def case(name, init, body, *messages, call="c()"):
            source = HEADER + f"run() uses alloc:\n {init}\n c={literal} {{ {body} }}\n {call}\n"
            return prefix + "_" + name, source, messages

        owner = "o=Owner{1}"
        record = "r=Record{Owner{1}}"
        captured = borrowed("o") if literal == "||" else OWNED
        field = borrowed("r") if literal == "||" else OWNED
        if literal == "||":
            yield case("replace_owner", owner, "@o=Owner{2}", replace)
        else:
            yield case("replace_owner", owner, "o=Owner{2}")
        yield case("replace_inner", record, "@r.inner=Owner{2}", replace)
        yield case("replace_local", owner, "q=Record{Owner{o.n}}; q.inner=Owner{2}")
        yield case("uninvoked", owner, "@o.close()", captured, call="_=c")
        yield case("field", record, "@r.inner.close()", field)
        yield case("helper", record, "@retire(&r.inner); _=r.inner.n", field)
        yield case("deref", owner, "p=&o; @(*p).close()", captured if literal == "||" else
                   "cannot manually close element borrowed from 'self'")
        field_move = ("cannot move owning field out of struct. Borrow with '&' for access "
                      "or use 'mem.replace' on a live mutable field")
        yield case("by_value", owner, "finish(@o)", borrowed_move if literal == "||" else field_move)
        yield case("drop", owner, "@drop_val(&o)", captured)
        yield case("alias", owner, "p=&o; @p.close()", captured if literal == "||" else
                   "cannot manually close element borrowed from 'self'")
        yield case("trust", owner, "trust { @o.close() }; @o.close()", captured, captured)
        yield case("operand", owner, "@(trust { &o }).close()", captured)
        yield case("local", owner, "q=Owner{o.n}; q.close()")
        yield case("helper_local", owner, "q=Owner{o.n}; retire(&q)")
        yield case("guard", owner, "q=Guard{&o,1}; q.close()")
        yield case("returned_guard", owner, "q=make(&o); q.close()")
    yield "distinct", HEADER + """run():
 a=Owner{1}
 b=Owner{2}
 c=|| { @a.close(); @b.close() }
 c()
""", (borrowed("a"), borrowed("b"))
    yield "parameter", HEADER + """run():
 c Fn(Owner)=|arg| { arg.close() }
 c(Owner{1})
""", ()
    yield "self", HEADER + """Record.run():
 c=|| { @self.inner.close() }
 c()
""", (borrowed("self"),)
    yield "nested", HEADER + """run():
 o=Owner{1}
 c=|| { d=|| { @o.close() }; d() }
 c()
""", (borrowed("o"),)
    yield "erased", HEADER + """run() uses alloc:
 o=Owner{1}
 c OwnedFn()=move || { @o.close() }
 c()
""", (OWNED,)


def check(binaries, folder, name, marked, messages):
    sites = [(line, i + 1 - text[:i].count("@"))
             for line, text in enumerate(marked.splitlines(), 1)
             for i, ch in enumerate(text) if ch == "@"]
    expected = Counter(("E123", "main.qq", line, col, msg)
                       for (line, col), msg in zip(sites, messages, strict=True))
    source = marked.replace("@", "")
    (folder / "main.qq").write_text(source)
    case = Case(name, "temporal", "check", "err:E123" if expected else "pass", source)
    reports, markers = [], []
    for binary in binaries:
        report, _ = run(binary, "main.qq", not expected, cwd=folder)
        shadow = Counter((d["code"], d["primary"]["file"], d["primary"]["line"],
                          d["primary"]["col"], d["msg"]) for d in report["findings"])
        if shadow != expected:
            raise AssertionError((binary, name, shadow, expected))
        rows, marker, rc = invoke(binary, case, "main.qq", folder, ROOT, (), 120, require_solver_work=True)
        direct = Counter((d["code"], d["file"], d["line"], d["col"], d["msg"]) for d in rows)
        if not (marker["frontend_ok"] and direct == expected and rc == int(bool(expected))):
            raise AssertionError((binary, name, rows))
        reports.append(report)
        markers.append(marker)
    if name == "erased":
        # Erasure adapters can occupy different function slots in the two compilers.
        for report in reports:
            finding, = report["findings"]
            if finding["fn_id"] == 0xffff_ffff:
                raise AssertionError((name, finding))
            finding.pop("fn_id")
        if reports[0]["findings"] != reports[1]["findings"]:
            raise AssertionError(name)
    else:
        compare(*reports)
    if markers[0] != markers[1]:
        raise AssertionError((name, markers))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("-k", "--filter", default="")
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
    if binaries[0].samefile(binaries[1]):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    selected = [case for case in cases() if args.filter in case[0]]
    if not selected:
        parser.error("no matching cases")
    (ROOT / "target").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="scfg_close_", dir=ROOT / "target") as folder:
        for case in selected:
            check(binaries, Path(folder), *case)
    print(f"Captured closes passed for {len(selected)} paired cases")


if __name__ == "__main__":
    main()
