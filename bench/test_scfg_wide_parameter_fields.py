#!/usr/bin/env python3
"""Check incoming pointer copies across growth of a wide record's vector."""
import argparse
from collections import Counter
import json
from pathlib import Path
import tempfile

if __package__:
    from .scfg_test_args import matching_results, parse_compilers
    from .test_scfg_cutover_gate import ROOT, check
else:
    from scfg_test_args import matching_results, parse_compilers
    from test_scfg_cutover_gate import ROOT, check


def padding(end, start=1):
    return ",".join(f"p{i}" for i in range(start, end))


def source(index=63, *, before="v=&p.values[0]", result="p.values.len+*v",
           update="s.n=2", call="advance(o,s)", helper="", init="", extra="", entry="", setup=""):
    return f"""import std/vec
struct Entry: values Vec<uint>{entry}
struct Scan: n uint
struct Owner: entry *Entry, low Vec<uint>, {padding(index, 2)} uint, log Vec<uint>{extra}
{helper}advance(o *Owner,s *Scan) uses alloc:
 {update}
 o.log.push(s.n)
read(o *Owner,s *Scan) uint uses alloc:
 p=o.entry
 {before}
 {call}
 {result}
main() int uses alloc:
 use e=Entry{{}}
 e.values.push(2)
 use o=Owner{{entry=&e{init}}}
 {setup}s=Scan{{}}
 read(&o,&s) as int
"""


def cases():
    # Field 62 is the last precise bit. Check the first wide field and a second word boundary.
    for index in (62, 63, 127):
        yield f"field_{index}", source(index), []
    relay = "relay(o *Owner,s *Scan) uses alloc: advance(o,s)\n"
    yield "forward", source(helper=relay, call="relay(o,s)"), []
    lookup = """has(v const *Vec<uint>,n uint) bool:
 i=0
 while i<v.len:
  if v[i]==n: return true
  i+=1
 false
"""
    yield "lookup", source(helper=lookup, init=" log=vec.with_cap<uint>(1)",
                           update="if has(&o.log,s.n): o.log.clear()"), []
    yield "parenthesized", source(init=" log=(vec.new<uint>)()"), []
    maker = "make<T>() Vec<T> uses alloc: vec.new<T>()\n"
    yield "forwarded_init", source(init=" log=make<uint>()", helper=maker), [(13, 2, 10, 12)]
    # Check the use, binding and mutation separately. A prior invalidation stays at the original push.
    yield "prior", source(before="v=&p.values[0]\n p.values.push(1)"), [(13, 16, 10, 11)]
    reject = [(12, 2, 9, 11)]
    yield "mixed", source(update="o.entry.values.push(2)"), reject
    both = "relay(o *Owner,s *Scan) uses alloc { advance(o,s); o.low.push(2) }\n"
    yield "mixed_relay", source(helper=both, call="relay(o,s)"), [(13, 2, 10, 12)]
    yield "distinct", source(extra=", other Vec<uint>", update="o.other.push(3)"), reject
    yield "slot", source(before="v=&p", result="(*v).values.len"), [(12, 3, 9, 11)]
    yield "indirect", source(before="go=advance", call="go(o,s)", result="p.values.len"), reject
    yield "open", source().split("main()")[0], reject
    address = "address(v const *Vec<uint>) uint: v as uint\n"
    yield "observer_cast", source(helper=address, update="s.n=address(&o.log)"), [(13, 2, 10, 12)]
    for field, part in (("element", "[0]"), ("header", ".len")):
        probe = f"peek(o *Owner) uint uses mem {{ v=&o.log{part}; *v }}\n"
        yield field, source(helper=probe), [(13, 2, 10, 12)]
    yield "argument_cast", source(helper="address(s *Scan) uint: s as uint\n"), [(13, 2, 10, 12)]
    # An extern pointer rules out fixed storage for its record. A scalar leaves the proof intact.
    yield "extern_pointer", source(helper="extern observe(s *Scan) uses mem\n"), [(13, 2, 10, 12)]
    yield "extern_scalar", source(helper="extern observe(arg uint) uses mem\n"), []
    # Extern parameters can outnumber all regular function parameters.
    yield "extern_only", "struct Entry: n uint\nextern feed(a uint, b *Entry) uses mem\nmain(): _=0\n", []
    # A different field can hold a live view of the very vector that grows.
    yield "stored", source(entry=", saved const []uint", before="_=p.values.len", result="p.saved[0]",
                           setup="o.log.push(3)\n e.saved=o.log.as_const_slice()\n "), [(12, 2, 9, 11), (18, 2, 16, 18)]
    # The copied view has a local use. The original sibling loan also reaches the call.
    yield "linked", f"""import std/vec
struct Row: stored const []uint, {padding(63)} uint, data Vec<uint>
grow(r *Row) uses alloc: r.data.push(1)
inspect(r *Row) uint uses alloc:
 keep=r.stored
 grow(r)
 keep[0]
main() int uses alloc:
 use row=Row{{}}
 row.data.push(3)
 row.stored=row.data.as_const_slice()
 inspect(&row) as int
""", [(7, 2, 5, 6), (12, 2, 11, 12)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    binaries, mode = parse_compilers(parser)
    (ROOT / "target").mkdir(exist_ok=True)
    failed = 0
    with tempfile.TemporaryDirectory(prefix="scfg_wide_fields_", dir=ROOT / "target") as folder:
        for count, (name, program, expected) in enumerate(cases(), 1):
            path = Path(folder) / f"{name}.qq"
            path.write_text(program)
            results = [check(binary, path) for binary in binaries]
            first = results[0]
            rows = [json.loads(row) for row in first[2].elements()]
            sites = [(r["line"], r["col"], r.get("binding", {}).get("line"),
                      r.get("mutation", {}).get("line")) for r in rows]
            if (not matching_results(results) or first[1] or any(r["code"] != "E130" for r in rows)
                    or Counter(sites) != Counter(expected)):
                print(f"FAIL {name} expected {expected}, got {sites} and {[item[:2] for item in results]}")
                failed += 1
    print(f"Wide vector fields passed {count - failed}/{count} {mode} cases")
    return int(failed != 0)


if __name__ == "__main__":
    raise SystemExit(main())
