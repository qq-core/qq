#!/usr/bin/env python3
"""Check spaced record constructors and statement boundaries."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]

SPACED = (
    ("assignments", """import model
struct Node: a uint
struct Box<T>: v T
main() uint:
 a = Node { a: 13 }
 b Node = Node { a=14 }
 c = Box<Box<uint>> { v: Box<uint>{17} }
 d = model.Box<model.Box<uint>> { v: model.Box<uint>{26} }
 e =
  Node { a: 58 }
 if a.a!=13 || b.a!=14 || c.v.v!=17 || d.v.v!=26: return 1
 if e.a!=58: return 2
 0
""", 0),
    ("returns", """struct Node: a uint
explicit() Node: return Node { a: 15 }
implicit() Node: Node { a: 16 }
branch(flag bool) Node: if flag: Node { a: 21 } else: Node { a: 22 }
main() uint:
 if explicit().a!=15 || implicit().a!=16: return 1
 if branch(true).a!=21 || branch(false).a!=22: return 2
 0
""", 0),
    ("grouped_first", """struct Node: a uint
consume(left Node, right Node) uint: left.a+right.a
main() uint:
 a, b = (Node { a: 3 }, Node{4})
 if a.a!=3 || b.a!=4: return 1
 other = Node{7}
 consume((Node { a: 25 }) other)
""", 32),
    ("handlers", """struct Node: a uint
miss() Node!oops: fail oops
main() uint:
 direct = miss() !oops: Node { a: 70 }
 keyword = miss() catch oops: Node { a: 71 }
 if direct.a!=70 || keyword.a!=71: return 1
 result = miss() !oops: (Node { a: 44 })
 tail = Node { a: 15 }
 result.a+tail.a
""", 59),
    ("formatted_value", """struct Node: a uint
main() uint uses alloc:
 if f"{Node { a: 31 }.a:x}" == "1f": return 57
 1
""", 57),
    ("formatted_inline_handler", """struct Node: a uint
miss() uint!oops: fail oops
main() uint uses alloc:
 if f"{miss() !oops: Node { a: 14 }.a}" == "14": return 38
 1
""", 38),
    ("formatted_keyword_handler", """struct Node: a uint
miss() uint!oops: fail oops
main() uint uses alloc:
 if f"{miss() catch oops: Node { a: 14 }.a}" == "14": return 39
 1
""", 39),
)

CONTROLS = (
    ("braced_statements", """struct Node: a ?uint
struct Box: a uint
struct Mark: a uint
pick(Node Node) ?Node { return Node { none } }
pick_next(Node Node) ?Node {
 return Node
 { none }
}
continued(Node Node) Node {
 x =
  Node .{ a: (x.a ?? 0)+49 }
}
tail(Box uint) Box { x = Box .{ a: 29 } }
update(p *uint, Mark uint) Box uses mem { *p = Mark .{ a: 36 } }
miss() Node!oops: fail oops
inline(Node Node) ?Node { return miss() !oops: Node { none } }
keyword(Node Node) ?Node { return miss() catch oops: Node { none } }
field(n ?Node) uint:
 node = n else return 0
 node.a ?? 0
main() uint uses mem:
 if field(pick(Node{34}))!=34 || field(pick_next(Node{35}))!=35: return 1
 if field(continued(Node{14}))!=63 || tail(3).a!=29: return 2
 saved = 0
 result = update(&saved, 4)
 if saved!=4 || result.a!=36: return 3
 if field(inline(Node{44}))!=44 || field(keyword(Node{45}))!=45: return 4
 0
""", 0),
    ("optional_separators", """struct Node: a uint
struct Pair: l, r Node
consume(amount uint, n Node) uint: amount+n.a
call_fn(read Fn() uint, n Node) uint: read()+n.a
rest(Value Node) (uint,Node,Node): (1, Value .{ a: 43 })
miss() uint!oops: fail oops
main() uint:
 Amount = 12
 Flag = true
 if consume(Amount .{ a: 13 })!=25: return 1
 if consume(if Flag: Amount else: Amount .{ a: 41 })!=53: return 2
 if call_fn(||: Amount .{ a: 42 })!=54: return 3
 Value = Node{12}
 items Node[2] = [Value .{ a: 18 }]
 if items[0].a!=12 || items[1].a!=18: return 4
 p = Pair{Value .{ a: 19 }}
 if p.l.a!=12 || p.r.a!=19: return 5
 one, l, r = rest(Node{7})
 if one!=1 || l.a!=7 || r.a!=43: return 6
 if consume(miss() !oops: Amount .{ a: 49 })!=61: return 7
 if consume(miss() catch oops: Amount .{ a: 50 })!=62: return 8
 0
""", 0),
    ("headers", """enum Mode: on, off
coalesce(x ?bool, Flag bool) bool:
 answer = false
 if x ?? return Flag { answer=true }
 answer
main() uint:
 Flag = true
 value = 0
 if Flag { value=18 }
 if value!=18: return 1
 bound ?bool = true
 if seen = bound { if seen { value=20 } }
 if value!=20: return 2
 while Flag {
  value=23
  break
 }
 if value!=23: return 3
 while value<24 inv Flag { value=24 }
 if value!=24: return 4
 Limit = 4
 sum = 0
 for i..Limit { sum=sum+i }
 if sum!=6: return 5
 for i in 0..Limit if Flag { sum=sum+i }
 if sum!=12: return 6
 Chosen = Mode.on
 answer = match Chosen { on: 21, off: 1 }
 if answer!=21 || !coalesce(true,true): return 7
 match Chosen { on: return 0, off: return 8, _: return 9 }
""", 0),
    ("formatted_match", """enum Mode: on, off
main() uint uses alloc:
 Flag = Mode.on
 if f"{match Flag { on: 31, off: 3 }:x}" == "1f": return 56
 1
""", 56),
)

NEXT_LINE = """struct Node: a uint
main() uint:
 n = (Node
 { a: 77 })
 n.a
"""


def run(exe: Path, source: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(exe), *args, source.name], cwd=source.parent,
        env=dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1"),
        capture_output=True, text=True, timeout=25, check=False,
    )


def expect_program(exe: Path, source: Path, expected: int) -> None:
    check = run(exe, source, "check", "--json")
    assert check.returncode == 0 and json.loads(check.stdout)["ok"], (exe, source.name, check)
    result = run(exe, source, "run", "-t", "interp")
    assert (result.returncode, result.stdout, result.stderr) == (expected, "", ""), (exe, source.name, result)


def expect_newline_error(exe: Path, source: Path) -> None:
    result = run(exe, source, "check", "--json")
    assert result.returncode == 1 and result.stdout, (exe, source.name, result)
    row = json.loads(result.stdout)
    assert not row["ok"] and row["errors"], (exe, source.name, row)
    first = row["errors"][0]
    assert (first["code"], first["line"], first["col"]) == ("E010", 4, 2), (exe, source.name, row)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-record-spacing-") as raw:
        root = Path(raw)
        (root / "model.qq").write_text("pub struct Box<T>: v T\n", encoding="utf-8")
        newline = root / "next_line.qq"
        newline.write_text(NEXT_LINE, encoding="utf-8")
        for name, text, expected in (*SPACED, *CONTROLS):
            source = root / (name + ".qq")
            source.write_text(text, encoding="utf-8")
            for exe in (args.qqc.resolve(), args.qq.resolve()):
                expect_program(exe, source, expected)
        for exe in (args.qqc.resolve(), args.qq.resolve()):
            expect_newline_error(exe, newline)
    print("PASS record spacing and brace disambiguation in Stage 0 and Selfhost")


if __name__ == "__main__":
    main()
