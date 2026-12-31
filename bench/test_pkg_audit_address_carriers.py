#!/usr/bin/env python3
"""Check package origins through typed storage that carries a byte address."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from pkg_audit_fixture import AuditProject
from test_pkg_audit_global_storage import _grant_free, _verify
from test_pkg_audit_places import _case
from test_pkg_audit_routes import ROOT, _RECEIVER_IMPORTS, check_receiver, packages


_CASES = (
    ("empty subview with a runtime start", "", "", """w=[a.make(),b.make(),b.make(),b.make()]
 s=w[*p%4..3]
 empty=s[0..0]
 q=empty.ptr
 (*q).read(p)
""", "ab"),
    ("empty subview at a nonzero offset", "", "", """w=[a.make(),b.make(),b.make(),b.make()]
 s=w[*p%2..3]
 empty=s[1..1]
 q=empty.ptr
 (*q).read(p)
""", "b"),
    ("empty subview with a fixed start", "", "", """w=[a.make(),b.make(),c.make(),c.make()]
 s=w[1..*p%4]
 empty=s[0..0]
 q=empty.ptr
 (*q).read(p)
""", "b"),
    ("array return keeps a byte address", "", "encode(at *a.R) uint[2] uses mem: [0,at as uint]\n", """w=b.make()
 slots=encode(&w)
 q=slots[1] as *a.R
 (*q).read(p)
""", "b"),
    ("nested array return keeps a byte address", "",
     "encode(at *a.R) uint[2][2] uses mem: [[0,0],[0,at as uint]]\n", """w=b.make()
 slots=encode(&w)
 q=slots[1][1] as *a.R
 (*q).read(p)
""", "b"),
    ("global slots retain distinct addresses", "", """mut slots uint[2]=[0,0]
mut objects a.R[2]=[a.R{1},a.R{2}]
""", """objects[0]=a.make()
 objects[1]=b.make()
 slots[0]=(&objects[0]) as uint
 slots[1]=(&objects[1]) as uint
 q=slots[1] as *a.R
 (*q).read(p)
""", "b"),
)


# All three imports share a module. The caller can reach only the selected
# mounts through a typed word, or any mount after an untyped buffer write.
_BUILTINS = (
    ("volatile_store(&addr,next)", "addr", "b"),
    ("atomic_store(&addr,next)", "addr", "b"),
    ("old=atomic_xchg(&addr,next)", "old", "a"),
    ("_=atomic_xchg(&addr,next)", "addr", "b"),
    ("old=atomic_cas(&addr,addr,next)", "old", "a"),
    ("_=atomic_cas(&addr,addr,next)", "addr", "ab"),
    ("_=atomic_add(&addr,8)", "addr", "b"),
    ("old=atomic_add(&addr,8)", "old", "a"),
    ("addr=next\n _=atomic_sub(&addr,8)", "addr", "a"),
    ("_=read_fd(0,&addr as *byte,0)", "addr", "a"),
    ("_=read_fd(0,&addr as *byte,8)", "addr", "abc"),
    ("_=read_fd(0,&addr as *byte,1)", "addr", "abc"),
    ("_=pread_fd(0,&addr as *byte,8,0)", "addr", "abc"),
    ("_=sys_random(&addr as *byte,8)", "addr", "abc"),
    ("_=write_fd(1,&addr as *byte,8)", "addr", "a"),
    ("_=sys_reactor(0,0,&addr,1,0)", "addr", "abc"),
    ("_=sys_udp(0,&next as *byte,&addr,1,0)", "addr", "abc"),
    ("_=sys_udp(0,&addr as *byte,&next,1,0)", "addr", "abc"),
    ("_=poll_fds(&n as *int,&addr,&next,1,0)", "addr", "a"),
    ("_=poll_fds(&n as *int,&next,&addr,1,0)", "addr", "abc"),
    ("words=[addr,0,0]\n _=file_stat(0,&words)", "words[0]", "abc"),
    ('words=[addr,0,0]\n _=path_stat(".", &words)', "words[0]", "abc"),
    ("", "atomic_load(&addr)", "a"),
    ("", "volatile_load(&addr)", "a"),
)


def _builtin_writes(qq, folder):
    project = AuditProject(folder, qq, qq)
    main = packages(project, False)
    for i, (operation, result, mounts) in enumerate(_BUILTINS):
        source = _RECEIVER_IMPORTS + f"""main() uint uses mem sync mmio io net:
 n=9
 p=&n
 _=a.safe(p)+b.safe(p)+c.safe(p)
 items=[a.make(),b.make(),c.make()]
 addr=(&items[0]) as uint
 next=(&items[1]) as uint
 _=next
 {operation}
 q={result} as *a.R
 (*q).read(p)
"""
        _case(project, main, source, mounts, sync=i == 0)
        if i == 0:
            manifest = project.doc.read_text()
            project.doc.write_text(manifest.replace('leaf=["all"]\n', ""))
            project.run("check", fail=("leaf", "[allow-unsafe]"))
            check_receiver(project, source, mounts)
            project.doc.write_text(manifest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--native", action="store_true")
    args = parser.parse_args()
    qq = args.qq.resolve()
    with TemporaryDirectory(prefix="qq-audit-address-") as directory:
        work = Path(directory)
        rows = [_verify(qq, work / str(i), *case, args.native) for i, case in enumerate(_CASES)]
        _grant_free(qq, work / "no-grants", args.native)
        _builtin_writes(qq, work / "builtins")
    for row in rows:
        print(json.dumps(row, sort_keys=True), flush=True)
    if any(not row["exact"] for row in rows):
        raise AssertionError("incorrect provenance for a checked address carrier")
    print(f"PASS {len(rows)} address carriers, {len(_BUILTINS)} builtins and grant-free typed pointers")


if __name__ == "__main__":
    main()
