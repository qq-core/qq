"""Check the values exposed to native debug adapters at a qq source breakpoint."""

import argparse
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = r"""import std/map
import std/vec

enum Item: Empty,Pair(int,str),Other(uint)
enum Paint_Code: Blank,Blue_Green
enum Paint: Code_Blue_Green,Blank
enum Box_Item<T>: Filled_With(T),Empty
struct Record: ptr,len,cap uint
struct Zero: data byte[0]
enum Gap: Data(Zero,uint,Zero,str),Empty

ready() uses io:
 puts("ready")

main() uses io alloc:
 text="hi\x00qq ☃"
 v=vec.from<uint>([17,19,21])
 view=v[1..]
 m=map.new<str,uint>()
 m.set("alpha",42)
 m.set("dead",99)
 _=m.remove("dead")
 got=m.get("alpha")
 missed=m.get("dead")
 item=Item.Pair(-7,"leaf")
 empty=Item.Empty
 z Zero
 gap=Gap.Data(z,23,z,"tail")
 blue=Paint_Code.Blue_Green
 green=Paint.Code_Blue_Green
 box=Box_Item<Paint_Code>.Filled_With(blue)
 strings=map.str_new()
 strings.set("abc",55)
 numbers=map.u64_new()
 numbers.set(11,70)
 record=Record{10,20,30}
 records=vec.new<Record>()
 records.push(record)
 many=vec.filled<uint>(300,12)
 ready()
 assert(view[1]==21&&got!=none&&missed==none)
"""

# Use the debugger APIs queried by the adapters. Both expose lazy children.
GDB = """
import json, gdb
def label(v):
    printer = gdb.default_visualizer(v)
    return printer.to_string() if printer else str(v)

rows = []
for sym in gdb.selected_frame().block():
    if sym.is_variable and sym.name and not sym.name.startswith(("qqt_", "qq_here")):
        value = gdb.parse_and_eval(sym.name)
        printer = gdb.default_visualizer(value)
        children = list(printer.children()) if hasattr(printer, "children") else []
        rows.append([label(value), len(children), [[name, label(v)] for name, v in children[:4]]])
print("VALUES " + json.dumps(rows))
"""

LLDB = """
import json, lldb
rows = []
for value in lldb.frame.GetVariables(False, True, False, True):
    if value.GetName() and not value.GetName().startswith(("qqt_", "qq_here")):
        n = value.GetNumChildren()
        children = [value.GetChildAtIndex(i) for i in range(min(n, 4))]
        rows.append([value.GetSummary(), n, [[v.GetName(), v.GetSummary() or v.GetValue()] for v in children]])
print("VALUES " + json.dumps(rows))
"""


def run(cmd):
    proc = subprocess.run(
        cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60, cwd=ROOT, check=False
    )
    if proc.returncode:
        raise SystemExit(proc.stdout)
    return proc.stdout


def check(debugger, exe, printers, site):
    if debugger == "gdb":
        cmd = ["gdb", "-nx", "-q", "-batch", "-iex", "set debuginfod enabled off"]
        cmd += ["-iex", f"source {printers / 'qq_gdb.py'}", exe]
        cmd += ["-ex", f"break {site}", "-ex", "run", "-ex", "up", "-ex", f"python exec({GDB!r})"]
    else:
        cmd = ["lldb", "--no-lldbinit", "-b", "-O", "settings set symbols.enable-external-lookup false"]
        cmd += ["-O", f'command script import "{printers / "qq_lldb.py"}"', exe]
        cmd += ["-o", "settings set target.disable-aslr false", "-o", f"b {site}", "-o", "run"]
        cmd += ["-o", "up", "-o", f"script exec({LLDB!r})"]
    output = run(cmd)
    data = next((line[7:] for line in output.splitlines() if line.startswith("VALUES ")), None)
    if not data:
        raise SystemExit(output)
    rows = json.loads(data)

    def expect(prefix, children=None, count=None):
        children = children or {}
        n = count if count is not None else len(children)
        for label, size, pairs in rows:
            if label and label.startswith(prefix) and n == size and children.items() <= dict(pairs).items():
                return
        raise AssertionError(f"{debugger} missing {prefix} {children} in {rows}")

    expect(r'"hi\u0000qq ☃"')
    expect("Vec<uint> (len 3,", {"[0]": "17", "[1]": "19", "[2]": "21"})
    expect("[]uint (len 2)", {"[0]": "19", "[1]": "21"})
    expect("Map (len 1,", {'["alpha"]': "42"})
    expect("StrMap (len 1,", {'["abc"]': "55"})
    expect("U64Map (len 1,", {"[11]": "70"})
    expect("some(42)", {"value": "42"})
    expect("none")
    expect('Item.Pair(-7, "leaf")', {"[0]": "-7", "[1]": '"leaf"'})
    expect("Item.Empty")
    expect('Gap.Data([1]=23, [3]="tail")', {"[1]": "23", "[3]": '"tail"'})
    expect("Paint_Code.Blue_Green")
    expect("Paint.Code_Blue_Green")
    expect("Box_Item.Filled_With(Paint_Code.Blue_Green)", {"[0]": "Paint_Code.Blue_Green"})
    expect("{ptr, len, cap}", {"ptr": "10", "len": "20", "cap": "30"})
    expect("Vec<…> (len 1,", {"[0]": "{ptr, len, cap}"})
    expect("Vec<uint> (len 300,", {"[0]": "12"}, 256)
    print(f"PASS {debugger} native qq summaries and children")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", default=ROOT / "bin/qq")
    parser.add_argument("--debugger", choices=("lldb", "gdb"))
    args = parser.parse_args()
    debuggers = [args.debugger] if args.debugger else [d for d in ("gdb", "lldb") if shutil.which(d)]
    if not debuggers:
        raise SystemExit("Install GDB or LLDB with Python support.")
    with tempfile.TemporaryDirectory() as temp:
        src = Path(temp) / "printer_values.qq"
        src.write_text(PROGRAM, encoding="utf-8")
        exe = Path(temp) / "values"
        run([args.qq, "build", "-g", "-O0", "-t", "native", "-o", exe, src])
        printers = Path(temp) / "printer files"
        printers.mkdir()
        for name in ("qq_debug.py", "qq_lldb.py", "qq_gdb.py"):
            shutil.copyfile(ROOT / "editors/vscode" / name, printers / name)
        line = PROGRAM.splitlines().index(' puts("ready")') + 1
        site = f"{src.name}:{line}"
        for debugger in debuggers:
            check(debugger, exe, printers, site)


if __name__ == "__main__":
    main()
