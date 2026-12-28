#!/usr/bin/env python3
"""Check that a partial close reaches the right owner and survives only until repair."""
import argparse
from collections import Counter
import json
from pathlib import Path
import tempfile

from cases import build_cases
from test_scfg_cutover_gate import ROOT, check


def cases():
    matrix = {case.name: case.code for case in build_cases()}
    # Pin the source of the cleanup, the original binding and the field close.
    for name, line, col, owner, close in (
        ("with_cleanup_local", 6, 2, 6, 8),
        ("m3a_closed_field_use", 7, 2, 7, 8),
        ("m3a_closed_field_move", 9, 8, 7, 8),
        ("m3a_projected_alias_use", 6, 2, 6, 8),
        ("audit_explicit_close_partial_implicit", 12, 2, 12, 13),
        ("audit_explicit_close_partial_use", 12, 2, 12, 13),
        ("audit_explicit_close_partial_move", 14, 7, 12, 13),
        ("audit_explicit_close_partial_capture", 14, 4, 12, 13),
        ("m3b_partial_aggregate", 10, 2, 10, 11),
        ("m3b_field_partial_close", 15, 2, 13, 14),
        ("m3b_field_early_exit", 12, 2, 12, 13),
        ("m3b_field_replace_parent", 12, 2, 12, 13),
        ("m3b_field_replace_unpack", 12, 2, 12, 13),
    ):
        yield name, matrix[name], [(line, col, owner, close)]
    parameter = """struct Handle: n uint
Handle.close(): _=n
struct Conn: a,b Handle
close_handle(h *Handle): h.close()
worker(arg Conn):
 close_handle(&arg.a)
"""
    yield "forwarded_parameter_close", parameter, [(5, 1, 5, 6)]
    yield "forwarded_parameter_return", parameter + " return\n", [(7, 2, 7, 6)]
    named = parameter.replace("close_handle(h *Handle): h.close()", "close_handle(n uint,h *Handle) { _=n; h.close() }")
    yield "forwarded_parameter_named", named.replace("close_handle(&arg.a)", "close_handle(h=&arg.a,n=1)"), [(5, 1, 5, 6)]
    yield "forwarded_parameter_pointer", parameter.replace("arg Conn", "arg *Conn"), []
    yield "forwarded_parameter_read", parameter.replace("h.close()", "_=h.n"), []
    yield "forwarded_parameter_caller_restores", parameter + " arg.a=Handle{2}\n", []
    yield "forwarded_parameter_helper_restores", parameter.replace(": h.close()", " { h.close(); *h=Handle{2} }"), []
    # An address supplied to a writer does not by itself arm the caller's cleanup.
    yield "m3b_assignment_disarm", matrix["m3b_assignment_disarm"], []
    head = """struct Leaf: n uint
Leaf.close(): n=0
struct Pair: a,b Leaf
struct Box: p Pair, borrowed *Leaf
probe(ext *Leaf,flag bool):
 x=Box{Pair{Leaf{1},Leaf{2}},ext}
"""
    yield "borrowed_sibling", head + " x.borrowed.close()\n", []
    pair = head.split(" x=Box")[0] + " x=Pair{Leaf{1},Leaf{2}}\n"
    yield "deferred_repair", pair + " defer { x.a=Leaf{3} }\n x.a.close()\n", []
    yield "alias_repair", pair + " q=&x.a\n q.close()\n x.a=Leaf{3}\n", []
    yield "second_child", pair + " x.a.close()\n x.b.close()\n x.a=Leaf{3}\n", [(6, 2, 6, 8)]
    yield "branch_repair", pair + " if flag: x.a.close()\n x.a=Leaf{3}\n", []
    yield "uninitialized_owner", head.split("struct Box:")[0] + """probe():
 x Pair
 x.a=Leaf{1}
 x.b=Leaf{2}
 x.a.close()
""", [(5, 2, 5, 8)]
    vacant = head.split("struct Box:")[0] + "probe(flag bool):\n x Pair\n"
    yield "empty_slot", vacant + " _=&x.a\n x.a.close()\n", []
    yield "write_through_pointer", vacant + " p=&x\n p.a=Leaf{1}\n x.a.close()\n", [(5, 2, 5, 8)]
    yield "conditional_write", vacant + " if flag: x.b=Leaf{1}\n x.a.close()\n", [(5, 2, 5, 7)]
    repair = pair.replace("probe(", "reset(p *Leaf) { p.close(); *p=Leaf{3} }\nprobe(")
    yield "helper_restore", repair + " reset(&x.a)\n", []
    pads = ",".join(f"n{i}" for i in range(63))
    wide = f"""struct Leaf: n uint
Leaf.close(): n=0
struct Wide: {pads} uint, link *Leaf, own Leaf
probe(ext *Leaf):
 x=Wide{{link=ext,own=Leaf{{1}}}}
"""
    yield "wide_borrow", wide + " x.link.close()\n", []
    yield "wide_owner", wide + " x.own.close()\n", [(5, 2, 5, 6)]
    yield "separate_owners", head + """ y=Pair{Leaf{3},Leaf{4}}
 x.p.a.close()
 y.b.close()
""", [(6, 2, 6, 8), (7, 2, 7, 9)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, required=True)
    parser.add_argument("--selfhost", type=Path, required=True)
    args = parser.parse_args()
    compilers = args.stage0.resolve(), args.selfhost.resolve()
    if compilers[0].samefile(compilers[1]):
        parser.error("provide distinct Stage 0 and Selfhost binaries")
    (ROOT / "target").mkdir(exist_ok=True)
    count = 0
    with tempfile.TemporaryDirectory(prefix="scfg_partial_", dir=ROOT / "target") as folder:
        for name, code, sites in cases():
            path = Path(folder) / (name + ".qq")
            path.write_text(code)
            first, second = (check(binary, path) for binary in compilers)
            assert first == second, (name, first, second)
            local, other, signature = first
            expected = Counter(("E123", line, col) for line, col, _, _ in sites)
            assert not other and local == expected, (name, first, expected)
            rows = [json.loads(row) for row in signature.elements()]
            actual = Counter((d["line"], d["col"], d["binding"]["line"], d["mutation"]["line"]) for d in rows)
            assert actual == Counter(sites), (name, actual, sites)
            if name == "with_cleanup_local":
                assert rows[0]["msg"] == "cannot implicitly close 'x' with a closed field", rows
            count += 1
    print(f"Partial cleanup passed {count} paired cases")


if __name__ == "__main__":
    main()
