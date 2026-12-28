"""Inspect direct ELF values through both the editor protocol and the target ABI."""

import argparse
import shutil
import tempfile
from pathlib import Path

from direct_host import direct_runner
from test_dap import ROOT, session
from test_dap_dwarf import run, run_gdb

# The highest one-byte tag must stay unsigned in the debugger.
VARIANTS = "\n ".join(",".join(f"V{i + j}" for j in range(16)) for i in range(0, 256, 16))

# Use enough parameters to cross the register boundary on all three targets.
# The pair needs seven bytes of padding. The enum contains a signed field and
# a string, and the map retains a tombstone after the second key is removed.
PROGRAM = r"""import std/map
import std/vec

struct Pair: mark byte,number uint
struct Zero: data byte[0]
enum Gap: Data(Zero,uint,Zero,str),Empty
struct Node: samples half[3],next ?const *Node
enum Wide:
 VARIANTS
enum Shade: Red,Green,Blue
enum Item: Empty,Pair(int,str),Other(uint)
struct Box: vals vec.Vec<uint>,sl const []uint,tag Item,count uint,qqm_count uint

probe(label str,nums const []uint,chosen ?uint,point Pair,tint Shade,token Item,absent ?uint,seed uint,tail str,last const []uint) uint uses alloc:
 text="hi\x00qq ☃"
 v=vec.from<uint>([17,19,21])
 view=v[1..]
 items=vec.from<Pair>([Pair{65,13},Pair{66,29}])
 colors=vec.from<Shade>([Shade.Red,Shade.Blue])
 m=map.new_fast<str,uint>()
 m.set("alpha",42)
 m.set("dead",99)
 _=m.remove("dead")
 got=m.get("alpha")
 missed=m.get("dead")
 local=Pair{65,123456}
 blue=Shade.Blue
 item=Item.Pair(-7,"leaf")
 empty=Item.Empty
 data byte[2]=[97,98]
 mutable=data[..]
 leaf=Node{[11,13,17],none}
 first=Node{[19,23,29],&leaf}
 wide=Wide.V255(-42)
 z Zero
 gap=Gap.Data(z,23,z,"tail")
 strings=map.str_new_fast()
 strings.set("abc",55)
 numbers=map.u64_new_fast()
 numbers.set(11,70)
 seq=vec.from<Gap>([Gap.Empty,Gap.Data(z,29,z,"nested")])
 window=seq[..]
 grid=vec.new<vec.Vec<uint>>()
 grid.push(vec.from<uint>([10,11]))
 grid.push(vec.from<uint>([20,21]))
 pieces=vec.new<const []uint>()
 pieces.push(view)
 bx=Box{vec.from<uint>([3,4]),view,item,11,22}
 opt_vec ?vec.Vec<uint> =vec.from<uint>([51,52])
 opt_item ?Item=item
 ready=seed+1
 assert(ready==7)
 assert(window.len==2)
 assert(grid[1][0]==20&&pieces[0][1]==21&&bx.vals[1]==4&&bx.sl[1]==21)
 assert(bx.qqm_count==22&&opt_vec!=none&&opt_item!=none)
 assert(items[1].number==29&&colors[1]==Shade.Blue)
 assert(mutable[1]==98&&first.next!=none)
 match wide { .V255(n): assert(n==-42), _: assert(false) }
 match gap { .Data(_,v,_,s): assert(v==23&&s=="tail"), _: assert(false) }
 assert(label.len==4&&nums[2]==73&&point.mark==90&&point.number==98)
 assert(tail.len==5&&last[0]==71&&tint==Shade.Green&&absent==none&&chosen!=none)
 assert(blue==Shade.Blue&&view[1]==21&&text.len==9&&got!=none&&missed==none&&local.mark==65)
 match token { .Pair(x,s): assert(x==-41&&s=="bulk"), _: assert(false) }
 match item { .Pair(y,t): assert(y==-7&&t=="leaf"), _: assert(false) }
 match empty { .Empty: assert(true), _: assert(false) }
 (chosen??0)+(got??0)+ready

main() uses io alloc:
 values=vec.from<uint>([67,71,73])
 result=probe("root",values[..],51,Pair{90,98},Shade.Green,Item.Pair(-41,"bulk"),none,args_len()+5,"tail!",values[1..])
 print_u(result)
""".replace("VARIANTS", VARIANTS + "(int)")
STOP = PROGRAM.splitlines().index(" assert(ready==7)") + 1


def inspect(client, top):
    def variables(item):
        ref = item["variablesReference"]
        rows = client.request("variables", variablesReference=ref)["variables"]
        return {row["name"]: row for row in rows}

    found = {}
    for scope in client.request("scopes", frameId=top["id"])["scopes"]:
        if scope["name"].lower() in ("locals", "arguments"):
            found.update(variables(scope))
    return found, variables


def editor(opts, source):
    with session(opts, source.parent) as client:
        thread, top = client.stop_at(source.name, source, STOP, direct=True)
        found, children = inspect(client, top)

        def check(name, summary, fields=None):
            assert name in found and found[name]["value"].startswith(summary), (name, found)
            if fields:
                actual = {k: v["value"] for k, v in children(found[name]).items()}
                assert fields.items() <= actual.items(), (name, actual)

        check("label", '"root"')
        check("tail", '"tail!"')
        check("text", r'"hi\u0000qq ☃"')
        check("nums", "[]uint (len 3)", {"[2]": "73"})
        check("last", "[]uint (len 2)", {"[0]": "71"})
        check("chosen", "some(51)", {"value": "51"})
        check("absent", "none")
        check("point", "{mark, number}", {"number": "98"})
        check("local", "{mark, number}", {"number": "123456"})
        check("v", "Vec<uint> (len 3,", {"[0]": "17"})
        check("view", "[]uint (len 2)", {"[1]": "21"})
        check("m", "Map (len 1,", {'["alpha"]': "42"})
        check("got", "some(42)", {"value": "42"})
        check("missed", "none")
        check("tint", "Shade.Green")
        check("blue", "Shade.Blue")
        check("token", 'Item.Pair(-41, "bulk")', {"[0]": "-41", "[1]": '"bulk"'})
        check("item", 'Item.Pair(-7, "leaf")', {"[0]": "-7", "[1]": '"leaf"'})
        check("empty", "Item.Empty")
        check("wide", "Wide.V255(-42)", {"[0]": "-42"})
        check("gap", 'Gap.Data([1]=23, [3]="tail")', {"[1]": "23", "[3]": '"tail"'})
        check("mutable", '"ab"')
        assert found["mutable"]["type"] != found["text"]["type"]

        # VS Code copies evaluateName verbatim when adding an expanded row to Watch.
        # GDB can omit that optional field. LLDB also needs the full parent path
        # on each nested record field and the correct index for nonzero elements.
        pair = children(found["items"])["[1]"]
        nested = children(children(found["seq"])["[1]"])
        sliced = children(children(found["window"])["[1]"])
        for expression, row in {
            "v[1]": children(found["v"])["[1]"],
            "view[1]": children(found["view"])["[1]"],
            "items[1]": pair,
            "items[1].number": children(pair)["number"],
            "colors[1]": children(found["colors"])["[1]"],
            "item.v1.f1": children(found["item"])["[1]"],
            "wide.v255.f0": children(found["wide"])["[0]"],
            "gap.v0.f1": children(found["gap"])["[1]"],
            "gap.v0.f3": children(found["gap"])["[3]"],
            "seq.qqm_ptr[1].v0.f1": nested["[1]"],
            "window.ptr[1].v0.f3": sliced["[3]"],
            "grid.qqm_ptr[1].qqm_ptr[0]": children(children(found["grid"])["[1]"])["[0]"],
            "pieces.qqm_ptr[0].ptr[1]": children(children(found["pieces"])["[0]"])["[1]"],
        }.items():
            if opts.adapter == "lldb" or "evaluateName" in row:
                assert row.get("evaluateName") == expression, row
                assert client.watch(top, row["evaluateName"]) == row["value"], row
        # Native storage cannot refer to a synthetic parent by its displayed
        # name. The C field bx.qqm_count even aliases a different value (11).
        box = children(found["bx"])
        for row, expected in (
            (box["qqm_count"], "22"),
            (children(box["vals"])["[1]"], "4"),
            (children(box["sl"])["[1]"], "21"),
            (children(box["tag"])["[0]"], "-7"),
            (children(children(found["opt_vec"])["value"])["[0]"], "51"),
            (children(children(found["opt_item"])["value"])["[0]"], "-7"),
        ):
            assert row["value"] == expected and "evaluateName" not in row, row
        # A displayed key cannot be used as an offset into the hash table.
        for name, key, value in (("m", '["alpha"]', "42"), ("strings", '["abc"]', "55"), ("numbers", "[11]", "70")):
            row = children(found[name])[key]
            assert row["value"] == value and "evaluateName" not in row, row
        client.finish(thread)


def target(qq, source, arch):
    exe = source.with_name(arch)
    run(qq, "build", "-g", "-O0", "-t", arch + "-linux", "--verify-output", "-o", exe, source)
    if shutil.which("llvm-dwarfdump"):
        run("llvm-dwarfdump", "--verify", exe)
    runner = direct_runner(arch + "-linux", ROOT)
    assert runner is not None, arch
    assert run(*runner, exe) == "100\n"
    # An edit through the optional's DWARF member must reach the final load.
    values = {
        "nums.ptr[2]": 73,
        "point.qqm_number": 98,
        "last.ptr[0]": 71,
        "token.v1.f0": -41,
        "v.qqm_ptr[1]": 19,
        "view.ptr[1]": 21,
        "local.qqm_number": 123456,
        "m.qqm_len": 1,
        "got.v": 42,
        "missed.ok": 0,
        "first.qqm_next.v->qqm_samples[2]": 17,
        "wide.v255.f0": -42,
        "gap.v0.f1": 23,
        "gap.v0.f3.len": 4,
    }
    commands = [f'printf "value {expr} = %ld\\n", (long)({expr})' for expr in values]
    commands.extend(["set variable got.v=17", "continue"])
    log = run_gdb(exe, runner, [f"break {source.name}:{STOP}"], commands, "75\n")
    for expr, number in values.items():
        assert f"value {expr} = {number}\n" in log, log
    print("PASS", arch, "compound layouts and live edit")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--adapter", choices=["gdb", "lldb", "auto"], default="auto")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--qemu-gdb", action="store_true")
    opts = parser.parse_args()
    opts.qq = opts.qq.resolve()
    with tempfile.TemporaryDirectory(prefix="qq values ") as td:
        source = Path(td) / "main.qq"
        source.write_text(PROGRAM, encoding="utf-8")
        editor(opts, source)
        print("PASS", opts.adapter, "direct summaries and children")
        if opts.qemu_gdb:
            for arch in ("x86_64", "aarch64", "riscv64"):
                target(opts.qq, source, arch)


if __name__ == "__main__":
    main()
