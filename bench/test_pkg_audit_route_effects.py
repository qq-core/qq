#!/usr/bin/env python3
"""Check package origins after address projections and calls that can write."""

import argparse
from pathlib import Path
import tempfile

from pkg_audit_fixture import AuditProject
from test_pkg_audit_routes import ROOT, _RECEIVER_IMPORTS, check_receiver, packages

ENTRY = """main() uint uses mem alloc state:
 x=9
 p=&x
 _=a.safe(p)+b.safe(p)+c.safe(p)
 """
ARRAY = "w=[a.make(),a.make(),c.make()]\n "
PTR_CASES = (
    ("slice origin at a nonzero offset", "", ARRAY + "v=w[1..]\n q=v.ptr\n *q=b.make()\n w[1]", "b"),
    ("slice origin leaves its prefix intact", "", ARRAY + "v=w[1..]\n q=v.ptr\n *q=b.make()\n w[0]", "a"),
    ("pointer cursor at the backing array end", "",
     ARRAY + "q=w[3..].ptr\n *(q-sizeof(w[2]))=b.make()\n w[2]", "b"),
    ("pointer cursor at an interior empty slice", "", ARRAY + "q=w[1..1].ptr\n *q=b.make()\n w[1]", "b"),
    ("array pointer advances by an element", "", ARRAY + "q=w.ptr\n q[1]=b.make()\n w[1]", "b"),
    ("array pointer crosses a checked helper", "replace(dst *a.R): *dst=b.make()\n",
     ARRAY + "replace(w.ptr)\n w[0]", "b"),
    ("variable slice start selects both possible slots", "",
     ARRAY + "v=w[*p%2..]\n q=v.ptr\n *q=b.make()\n w[1]", "ab"),
)
LINK = "struct Link: dst *a.R, scalar uint\nextern receive(h const *Link) uses mem\n"
RO_LINK = "struct Link: dst const *a.R, scalar uint\nextern receive(h const *Link) uses mem\n"
NESTED_POINTER = "extern receive(pp const **a.R) uses mem\n"
INT_POINTER = "extern receive(address uint) uses mem\n"
OPAQUE_CASES = (
    ("read-only outer handle contains a writable pointer", LINK,
     ARRAY + "h=Link{&w[1],1}\n receive(&h)\n w[1]", "abc"),
    ("alias inside a handle leaves the next slot intact", LINK,
     ARRAY + "h=Link{&w[1],1}\n receive(&h)\n w[2]", "c"),
    ("read-only inner pointer preserves the route", RO_LINK,
     ARRAY + "h=Link{&w[1],1}\n receive(&h)\n w[1]", "a"),
    ("read-only slot contains a writable pointer", NESTED_POINTER,
     ARRAY + "q=&w[1]\n receive(&q)\n w[1]", "abc"),
    ("integer argument can carry a local address", INT_POINTER,
     ARRAY + "receive((&w[1]) as uint)\n w[1]", "abc"),
    ("integer address does not affect a different slot", INT_POINTER,
     ARRAY + "receive((&w[1]) as uint)\n w[2]", "c"),
)
BUILTIN_CASES = (
    ("store preserves the exact replacement", "", ARRAY + "store(&w[1],b.make())\n w[1]", "b"),
    ("load preserves the exact stored route", "", ARRAY + "load(&w[2])", "c"),
    ("copy between equal-size record locations", "",
     ARRAY + "replacement=b.make()\n memcpy(&w[1],&replacement,sizeof(replacement))\n w[1]", "b"),
    ("copy leaves the rest of the array unchanged", "",
     ARRAY + "replacement=b.make()\n memcpy(&w[1],&replacement,sizeof(replacement))\n w[2]", "c"),
)
RECURSE = """recurse(cb Fn() uint,n uint) uint:
 if n==0: return cb()
 recurse(cb,n-1)
"""
IFACE_WRITE = """iface Set: apply()
struct Setter: dst *a.R
Setter.apply(): *dst=b.make()
"""
IFACE_READ = """iface Read: value() uint uses mem
struct Reader: item a.R
Reader.value() uint uses mem:
 number=9
 item.read(&number)
read(r Read) uint uses mem: r.value()
mut root Reader
"""
FALLBACK_CASES = (
    ("recursive call can invoke a closure capture", RECURSE,
     ARRAY + "q=&w[1]\n cb=|| {*q=b.make();0}\n _=recurse(cb,*p)\n w[1].read(p)", "abc"),
    ("interface call can write through its receiver", IFACE_WRITE,
     ARRAY + "h=Setter{&w[1]}\n s=(&h) as Set\n s.apply()\n w[1].read(p)", "abc"),
    ("worklist method can read a receiver from another package", IFACE_READ,
     "root=Reader{b.make()}\n read(&root as Read)", "abc"),
)


def verify(project, names):
    main = packages(project, False)
    cases = [(*case[:2], case[2] + ".read(p)", case[3]) for case in (*PTR_CASES, *OPAQUE_CASES, *BUILTIN_CASES)]
    cases.extend(FALLBACK_CASES)
    problems = []
    chosen = [case for case in cases if not names or any(n in case[0] for n in names)]
    if not chosen:
        raise AssertionError(names)
    for i, (label, declarations, body, routes) in enumerate(chosen):
        source = _RECEIVER_IMPORTS + declarations + ENTRY + body + "\n"
        main.write_text(source, encoding="utf-8")
        if i == 0:
            project.run("sync")
        try:
            project.run("check")
            check_receiver(project, source, routes)
        except AssertionError as exc:
            problems.append((label, exc))
    for label, exc in problems:
        print(f"{label}\n{exc}")
    if problems:
        raise AssertionError(f"{len(problems)}/{len(chosen)} route cases differed")
    print(f"PASS {len(chosen)} package route effect cases")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("filters", nargs="*")
    args = parser.parse_args()
    qq = args.qq.resolve()
    with tempfile.TemporaryDirectory(prefix="qq-audit-route-effects-") as folder:
        verify(AuditProject(Path(folder), qq, qq), args.filters)
