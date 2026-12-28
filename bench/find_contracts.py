"""Check contract expressions across signatures, documentation and query sessions."""
import os
import tempfile
from pathlib import Path

from query_session import same, session


def check_contracts(run, qqc, qq=None, expected_stderr=b""):
    specs = {
        "outside": ("x uint", "uint", "!(0 < x < 4)", "x"),
        "selected": ("x uint", "uint", "yes((x in (1, 2, 3)))", "x"),
        "coalesced": ("x ?uint", "uint", "(x ?? 4) < 5", "x ?? 4"),
        "prefix": ("xs []uint", "uint", "xs[..].len == xs.len", "xs.len"),
        "address": ("x uint", "uint", "*&x == x", "x"),
        "explicit": ("x uint", "uint", "same<uint>(x) == x", "x"),
        "aggregate": ("x uint", "uint", "Wrap{n=x}.n == x", "x"),
        "array": ("x uint", "uint", "[x, 2][0] == x", "x"),
        "checked": ("xs []uint, i uint", "uint", "(xs?[i] ?? 0) == 0", "0"),
        "tried": ("", "?bool", "(getopt()?)[0] == 'a'", "true"),
        "tried_twice": ("", "?bool", "((getslice()?)?)[0] == 'a'", "true"),
        "tried_checked": ("", "?bool", "((getopt()?)?[0] ?? 'x') == 'a'", "true"),
    }
    support = ("struct Wrap: n uint\nsame<T>(v T) T: v\nyes(v bool) bool: v\n"
               'getopt() ?str: "abc"\ngetslice() ? ?str: "abc"\n'
               'trusted(x uint) uint req x==3 ens ret==x: trust { x }\n')
    main = """main():
 assert(outside(5)==5)
 assert(selected(2)==2)
 assert(coalesced(none)==4)
 xs=[1,2,3]
 assert(prefix(xs)==3)
 assert(address(3)==3)
 assert(explicit(3)==3)
 assert(aggregate(3)==3)
 assert(array(3)==3)
 assert(checked(xs,9)==0)
 assert(tried() ?? false)
 assert(tried_twice() ?? false)
 assert(tried_checked() ?? false)
"""
    source = support + "".join(f"{name}({ps}) {ty} req {req}"
                               + (" ens !(0 < ret < 4)" if name == "outside" else "") + f": {body}\n"
                               for name, (ps, ty, req, body) in specs.items()) + main
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "contracts.qq"
        path.write_text(source)
        for flags in ((), ("--layout",)):
            mod, = run("sigs", "--no-deps", *flags, "--json", path)["modules"]
            for fn in mod["fns"]:
                if fn["name"] in specs:
                    if fn["req"] != [specs[fn["name"]][2]]:
                        raise AssertionError(fn)
                if fn["name"] == "outside":
                    if fn["ens"] != ["!(0 < ret < 4)"]:
                        raise AssertionError(fn)
        texts = [run("sigs", "--no-deps", *flags, path).splitlines()[1:]
                 for flags in ((), ("--layout",))]
        texts.append([s[5:-1] for s in run("doc", "--no-deps", path).splitlines()
                      if s.startswith("### `")])
        for signatures in texts:
            if "trusted(x) uint req x == 3 ens ret == x [trust]" not in signatures:
                raise AssertionError(signatures)
            bodies = []
            for sig in signatures:
                name = sig.partition("(")[0]
                if name in specs:
                    if " req " + specs[name][2] not in sig:
                        raise AssertionError(sig)
                    bodies.append(sig + ": " + specs[name][3] + "\n")
            if len(bodies) != len(specs):
                raise AssertionError(signatures)
            path.write_text(support + "".join(bodies) + main)
            if (output := run("run", "-t", "interp", path)) != "":
                raise AssertionError(output)
            if qqc:
                if (output := run("run", "-t", "interp", path, exe=qqc)) != "":
                    raise AssertionError(output)
            path.write_text(source)
        if qq:
            edits = (source, source.replace("0 < x < 4", "0 < x < 6"),
                     source.replace("1, 2, 3", "2, 3, 4"), source + "broken(\n", source)
            with session(qq, path.parent, path, expected_stderr=expected_stderr) as query:
                for text in edits:
                    saved = path.stat()
                    path.write_text(text)
                    os.utime(path, ns=(saved.st_atime_ns, saved.st_mtime_ns))
                    if text.endswith("broken(\n"):
                        bad = same(query, "c", "safety", "cost")
                        signatures = query("s")
                        if bad["ok"] or signatures != bad:
                            raise AssertionError((bad, signatures))
                    else:
                        same(query, "s", "c", "s", "safety", "s", "cost", "s")
