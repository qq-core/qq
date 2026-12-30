#!/usr/bin/env python3
"""Keep evaluated global writes shared between checked package mounts."""

import argparse
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from pkg_audit_fixture import AuditProject
from test_pkg_audit_routes import HELPER, ROOT, _RECEIVER_IMPORTS, packages

_HEADER = _RECEIVER_IMPORTS + """struct Wrap: item a.R
main() uint uses mem state:
 n=9
 p=&n
 _=a.safe(p)+b.safe(p)+c.safe(p)
 """
_GLOBALS = """mut saved R=R{41}
store(item R) uses state:
 saved=item
fetch() R uses state: saved
"""
_CASES = (
    ("qualified assignment", "", "", """b.saved=c.R{7}
 if a.saved.x!=7: return 23
 Wrap{a.saved}.item.read(p)
""", "c"),
    ("same setter called twice", "", "", """b.store(c.R{7})
 if a.fetch().x!=7: return 23
 a.saved=b.R{8}
 if b.fetch().x!=8: return 24
 b.store(c.R{7})
 if a.fetch().x!=7: return 25
 Wrap{a.fetch()}.item.read(p)
""", "c"),
    ("same getter sees the next write", "", "", """b.saved=b.R{7}
 first=a.fetch()
 if first.x!=7: return 23
 b.saved=c.R{8}
 second=a.fetch()
 if second.x!=8: return 24
 Wrap{second}.item.read(p)
""", "c"),
    ("checked globals have distinct storage", "mut spare R=R{42}\n", "", """b.saved=c.R{7}
 b.spare=a.R{8}
 if a.saved.x!=7: return 23
 if a.spare.x!=8: return 24
 Wrap{a.saved}.item.read(p)
""", "c"),
    ("branches join the writes that reach their successor", "", "", """b.saved=b.R{7}
 if *p==9: a.saved=c.R{8}
 else: a.saved=b.R{7}
 if b.saved.x!=8: return 23
 Wrap{a.saved}.item.read(p)
""", "bc"),
    ("callee writes a projected global address", """struct Box: item R
mut boxed Box=Box{R{41}}
""", "put(to *a.R,value a.R): *to=value\n", """put(&b.boxed.item,c.R{7})
 if a.boxed.item.x!=7: return 23
 Wrap{a.boxed.item}.item.read(p)
""", "c"),
    ("a returned global address survives its local frame", "address() *R uses state: &saved\n",
     "put(to *a.R,value a.R): *to=value\n", """at=b.address()
 spare=a.R{8}
 put(&spare,b.R{9})
 put(at,c.R{7})
 if a.saved.x!=7: return 23
 if spare.x!=9: return 24
 Wrap{a.saved}.item.read(p)
""", "c"),
    ("a handler reads the deferred failed state", "", """type Write=stop
put(value a.R,mode uint) uint!Write uses state:
 if mode==9:
  defer {b.saved=value}
  a.saved=b.R{3}
  fail stop
 a.saved=a.R{8}
 11
""", """a.saved=b.R{5}
 put(c.R{7},*p) catch {
  stop: if a.saved.x==7: Wrap{a.saved}.item.read(p) else: 23
 }
""", "c"),
    ("a loop carries the store into the next read", "", "", """b.saved=a.R{1}
 for _..1: a.saved=c.R{7}
 if b.saved.x!=7: return 23
 a.saved.read(p)
""", "c"),
    ("an opaque recursive edge weakens the global value", "", """replace(n uint) uses state:
 if n==0:
  b.saved=c.R{7}
  return
 replace(n-1)
""", """b.saved=a.R{1}
 replace(1)
 if a.saved.x!=7: return 23
 Wrap{a.saved}.item.read(p)
""", "abc"),
)
_MOUNTS = (("a", "bridge", "leaf/helper.qq"), ("b", "leaf", "helper.qq"), ("c", "outer", "bridge/leaf/helper.qq"))


def _run(project, args, code):
    result = subprocess.run(args, cwd=project.app, env=project.config, capture_output=True, text=True, timeout=30)
    if (result.returncode, result.stdout, result.stderr) != (code, "", ""):
        raise AssertionError((args, result))


def _verify(qq, folder, label, declarations, functions, body, mounts, native):
    project = AuditProject(folder, qq, qq)
    main = packages(project, False)
    helper = folder / "outer/bridge/leaf/helper.qq"
    helper.write_text(HELPER + _GLOBALS + declarations, encoding="utf-8")
    main.write_text(_HEADER.replace("struct Wrap:", functions + "struct Wrap:") + body, encoding="utf-8")
    project.run("sync")
    status = project.run("check")
    if status.get("ok") is not True:
        raise AssertionError((label, status))
    before = project.snapshot(), main.read_bytes(), helper.read_bytes()
    actual = project.run("pkg-audit")
    if before != (project.snapshot(), main.read_bytes(), helper.read_bytes()):
        raise AssertionError((label, "package audit modified inputs"))
    _run(project, [qq, "run", "-t", "interp"], 9)
    if native:
        executable = project.base / "verified"
        _run(project, [qq, "build", "--release", "--verify-output", "-t", "x86_64-linux", "-o", executable], 0)
        _run(project, [executable], 9)
    expected = [{"package": package, "capability": "mem",
                 "required_by": [{"function": "helper.R.read", "file": path, "line": 4}]}
                for alias, package, path in _MOUNTS if alias in mounts]
    return {"case": label, "expected": expected, "actual": actual, "interpreter": 9,
            "verified_native": 9 if native else None, "exact": actual == expected}


def _grant_free(qq, folder, native):
    project = AuditProject(folder, qq, qq)
    main = packages(project, False)
    helper = folder / "outer/bridge/leaf/helper.qq"
    helper.write_text("struct R: x uint\n" + _GLOBALS + "safe(p *uint) uint: *p\n", encoding="utf-8")
    main.write_text(_HEADER.replace("uses mem state:", "uses state:") + """b.store(c.R{7})
 if a.fetch().x!=7: return 23
 b.safe(p)
""", encoding="utf-8")
    project.doc.write_text(project.doc.read_text().split("[allow-unsafe]", 1)[0], encoding="utf-8")
    project.run("sync")
    before = project.snapshot(), main.read_bytes(), helper.read_bytes()
    if project.run("check").get("ok") is not True or project.run("pkg-audit") != []:
        raise AssertionError("typed pointer control with no capability grants")
    if before != (project.snapshot(), main.read_bytes(), helper.read_bytes()):
        raise AssertionError("package audit modified inputs")
    _run(project, [qq, "run", "-t", "interp"], 9)
    if native:
        executable = project.base / "verified"
        _run(project, [qq, "build", "--release", "--verify-output", "-t", "x86_64-linux", "-o", executable], 0)
        _run(project, [executable], 9)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--native", action="store_true")
    args = parser.parse_args()
    qq = args.qq.resolve()
    with TemporaryDirectory(prefix="qq-audit-global-") as directory:
        folder = Path(directory)
        rows = [_verify(qq, folder / str(i), *case, args.native) for i, case in enumerate(_CASES)]
        _grant_free(qq, folder / "no-grants", args.native)
    for row in rows:
        print(json.dumps(row, sort_keys=True), flush=True)
    if any(not row["exact"] for row in rows):
        raise AssertionError("wrong package audit provenance for a checked global")
    print("PASS checked global storage provenance and grant-free typed pointers")


if __name__ == "__main__":
    main()
