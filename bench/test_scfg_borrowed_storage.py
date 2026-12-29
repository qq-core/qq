#!/usr/bin/env python3
"""Check borrowed storage across indexed closes and structural cleanup."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

from test_scfg_cutover_gate import ROOT, check
from scfg_test_args import matching_results, parse_compilers


def structural_cases():
    # The cleanup helper visits an owning field alongside a borrowed context.
    head = """import std/vec
struct Context: value uint
Context.close(): value=0
struct Live: context *Context,owned Context
Live.close():
 owned.close()
"""
    tail = """struct Base: rows Rows
struct Wrapper: live Live,base Base
Wrapper.close() uses alloc mem:
 drop_val(&base)
 live.close()
attached(c *Context) Live: Live{context=c}
wrap(c *Context) Wrapper: Wrapper{live=attached(c)}
run() uses alloc mem:
 c=Context{}
 defer c.close()
 use w=wrap(&c)
"""
    # Rows and the common vector consume two slots. The final vector in
    # the 62nd node must reuse a completed visit at the exact limit.
    for count in (62, 63):
        nodes = "".join(f"struct Node{i}: items vec.Vec<uint>\n" for i in range(count))
        fields = "".join(f" row{i} Node{i}\n" for i in range(count))
        source = head + nodes + "struct Rows:\n" + fields + tail
        yield f"shared_vector_{count}", source, 0 if count == 62 else source.count("\n")
    groups = "struct Group: a,b,c,d,e,f,g vec.Vec<uint>\nstruct Rows: a,b,c,d,e,f,g,h Group\n"
    source = head + groups + tail
    yield "shared_group", source, 0
    close = source.replace(" owned.close()", " context.close()\n owned.close()")
    yield "close_context", close, close.count("\n")
    cycle = head + "struct Link: next *Link\n" + groups.rstrip() + ",link *Link\n" + tail
    cycle = cycle.replace("wrap(c *Context)", "wrap(c *Context,p *Link)").replace(
        "Wrapper{live=attached(c)}", "Wrapper{live=attached(c) base=Base{rows=Rows{link=p}}}"
    ).replace("run()", "run(p *Link)").replace("wrap(&c)", "wrap(&c,p)")
    yield "recursive_link", cycle, cycle.count("\n")


def cases():
    yield from structural_cases()
    head = """struct Item: n uint
Item.close(): n=0
struct Group: items Item[2]
Group.close(): items[0].close()
struct Box: child,other Group
run(b,next *Box):
 b.child.items[0].close()
"""
    yield "parent", head + " b.child.close()\n", 8
    yield "sibling", head + " b.other.close()\n", 0
    yield "duplicate", head + " b.child.items[0].close()\n", 8
    yield "different_index", head + " b.child.items[1].close()\n", 0
    yield "different_parameter", head + " next.child.close()\n", 0
    yield "rebind", head + " b=next\n b.child.close()\n", 0
    alias = head.replace(" b.child.items[0].close()", " p=&b.child.items[0]\n p.close()")
    yield "alias_parent", alias + " b.child.close()\n", 8
    yield "alias_sibling", alias + " b.other.close()\n", 8
    yield "alias_drop", alias.replace(" p.close()", " drop_val(p)"), 8
    drop = head.replace("b.child.items[0].close()", "drop_val(&b.child.items[0])")
    yield "drop_parent", drop + " b.child.close()\n", 8
    yield "drop_sibling", drop + " b.other.close()\n", 0
    # Wide siblings must remain distinct from the nested array owner.
    inner = ",".join(f"pad{i}" for i in range(31))
    outer = ",".join(f"pad{i}" for i in range(61))
    wide = head.replace("struct Box: child,other Group",
                        f"struct Child: {inner} uint, group Group\nstruct Box: child Child, {outer} uint, other Group")
    wide = wide.replace("b.child.items", "b.child.group.items")
    yield "wide_parent", wide + " b.child.group.close()\n", 9
    yield "wide_sibling", wide + " b.other.close()\n", 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    compilers, mode = parse_compilers(parser)
    (ROOT / "target").mkdir(exist_ok=True)
    count = 0
    with tempfile.TemporaryDirectory(prefix="scfg_storage_", dir=ROOT / "target") as folder:
        for name, source, line in cases():
            path = Path(folder) / (name + ".qq")
            path.write_text(source)
            results = [check(binary, path) for binary in compilers]
            first = results[0]
            if not matching_results(results):
                raise AssertionError((name, results))
            local, other, _ = first
            expected = Counter([("E123", line, 2)] if line else [])
            if other or local != expected:
                raise AssertionError((name, first, expected))
            count += 1
    print(f"Borrowed storage passed {count} {mode} cases")


if __name__ == "__main__":
    main()
