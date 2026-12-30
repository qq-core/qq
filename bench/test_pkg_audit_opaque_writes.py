#!/usr/bin/env python3
"""Check provenance after opaque writes through const views and global addresses."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from pkg_audit_fixture import AuditProject
from test_pkg_audit_global_storage import _MOUNTS, _run
from test_pkg_audit_routes import ROOT, _RECEIVER_IMPORTS, packages

_ENTRY = """main() uint uses mem state:
 n=9
 p=&n
 _=a.safe(p)+b.safe(p)+c.safe(p)
 w=[a.make(),a.make(),c.make()]
 """
_AT = "if w[1].x!=7: return 71\n w[1].read(p)\n"


def _method(param, effects, body):
    return f"""iface Set: apply({param}){effects}
struct Setter: tag uint
Setter.apply({param}){effects}:
 {body}
"""


def _deep(last, params="", args="", effects=" uses mem state"):
    chain = [
        f"step{i}({params}){effects}: step{i + 1}({args})\n"
        for i in range(26)
    ]
    return "".join(chain) + f"step26({params}){effects}:\n {last}\n"


def _setter(body, args=""):
    return "h=Setter{1}\n s=(&h) as Set\n s.apply(" + args + ")\n " + body


_SET_GLOBAL = "q=address as *a.R\n *q=b.R{7}"
_ADDRESS = "address=(&w[1]) as uint\n "
_GLOBAL = "mut address uint=0\n"
_NESTED = "struct Addresses: slot uint\nmut saved Addresses=Addresses{0}\n"
_SET_NESTED = "q=saved.slot as *a.R\n *q=b.R{7}"
_SAVED = "saved=Addresses{(&w[1]) as uint}\n "
_CONST_PTR = "dst const *a.R"
_CONST_SLICE = "dst const []a.R"
_REPLACE_PTR = "q=(dst as uint) as *a.R\n *q=b.R{7}"
_REPLACE_SLICE = "q=(dst.ptr as uint) as *a.R\n *q=b.R{7}"
_IDLE = """iface Idle: tick() uses state
struct Keeper: tag uint
Keeper.tick() uses state: _=saved.slot
"""
_BETWEEN = """keeper=Keeper{1}
 idle=(&keeper) as Idle
 idle.tick()
 w[1]=a.make()
 """
_CASES = (
    ("possible old global address survives another stateful call",
     _NESTED + _IDLE + _method("", " uses mem state", _SET_NESTED), _SAVED + _BETWEEN + _setter(_AT), "abc"),
    ("interface reads a global address", _GLOBAL + _method("", " uses mem state", _SET_GLOBAL),
     _ADDRESS + _setter(_AT), "abc"),
    ("interface reads a global record with an address", _NESTED + _method("", " uses mem state", _SET_NESTED),
     _SAVED + _setter(_AT), "abc"),
    ("opaque deep function reads a global address", _GLOBAL + _deep(_SET_GLOBAL),
     _ADDRESS + "step0()\n " + _AT, "abc"),
    ("interface writes through a const pointer", _method(_CONST_PTR, " uses mem", _REPLACE_PTR),
     _setter(_AT, "&w[1]"), "abc"),
    ("interface writes through a const slice", _method(_CONST_SLICE, " uses mem", _REPLACE_SLICE),
     _setter(_AT, "w[1..2]"), "abc"),
    ("opaque deep function writes through a const pointer",
     _deep(_REPLACE_PTR, _CONST_PTR, "dst", " uses mem"), "step0(&w[1])\n " + _AT, "abc"),
    ("opaque deep function writes through a const slice",
     _deep(_REPLACE_SLICE, _CONST_SLICE, "dst", " uses mem"), "step0(w[1..2])\n " + _AT, "abc"),
    ("interface without a memory effect preserves a const pointer", _method(_CONST_PTR, "", "_=dst.x"),
     _setter("w[1].read(p)\n", "&w[1]"), "a"),
    ("state-free mem call leaves a global address alone", _GLOBAL + _method("", " uses mem", "_=tag"),
     _ADDRESS + _setter("w[1].read(p)\n"), "a"),
)


def _verify(qq, folder, case, native):
    label, declarations, body, routes = case
    p = AuditProject(folder, qq, qq)
    main = packages(p, False)
    main.write_text(_RECEIVER_IMPORTS + declarations + _ENTRY + body, encoding="utf-8")
    p.run("sync")
    if p.run("check").get("ok") is not True:
        raise AssertionError((label, "checked fixture was rejected"))
    before = p.snapshot(), main.read_bytes()
    actual = p.run("pkg-audit")
    if before != (p.snapshot(), main.read_bytes()):
        raise AssertionError((label, "package audit modified inputs"))
    _run(p, [qq, "run", "-t", "interp"], 9)
    if native:
        executable = p.base / "verified"
        _run(p, [qq, "build", "--release", "--verify-output", "-t", "x86_64-linux", "-o", executable], 0)
        _run(p, [executable], 9)
    expected = [{"package": pkg, "capability": "mem",
                 "required_by": [{"function": "helper.R.read", "file": path, "line": 4}]}
                for alias, pkg, path in _MOUNTS if alias in routes]
    print(json.dumps({"case": label, "actual": actual, "expected": expected, "exact": actual == expected},
                     sort_keys=True), flush=True)
    return actual == expected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--native", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="qq-audit-opaque-writes-") as directory:
        folder = Path(directory)
        matched = sum(_verify(args.qq.resolve(), folder / str(i), case, args.native) for i, case in enumerate(_CASES))
    if matched != len(_CASES):
        raise AssertionError(f"{matched}/{len(_CASES)} exact opaque-write cases")
    print(f"PASS {matched} checked opaque-write cases")


if __name__ == "__main__":
    main()
