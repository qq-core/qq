"""Exercise cast operands and function-style byte views in both compilers."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


SOURCE = """letters(first byte) byte[3]: [first, 'b', 'c']
plus(n uint) uint: n+1
through_binding(str fn(uint) uint) uint: str(4)
convert<T>(x uint) T: T(x)
wrap<T>() T: T(noop())
size<T>(x byte[3]) uint: T(x).len
shadow<T>(T fn(uint) uint) uint: T(4)
noop() {}
struct Item: value uint
iface Meter: read() uint
Item.read() uint: value
measure(x ?Meter) uint:
 if m=x: return m.read()
 0
missing<T>() ?T: none as ?T
item_default(v ?Item=none as ?Item) bool: v==none
through_inference() uint: later() as uint

main() int:
 data=letters('a')
 text=str(data)
 mutable=bytes(letters('z'))
 mutable[1]='x'
 assert(text=="abc" && str(mutable)=="zxc")
 assert(str(letters('q'))=="qbc")
 assert(through_binding(plus)==5)
 assert(convert<byte>(97)=='a' && shadow<str>(plus)==5)
 assert((convert<?uint>(13) ?? 0)==13 && wrap<?void>()!=none)
 assert(size<str>(data)==3 && size<bytes>(data)==3)
 _=noop() as void
 _=void(noop())
 assert((noop() as ?void)!=none)
 assert((none as ?bool)==none && (none as ?void)==none)
 assert((none as ?Item)==none && missing<Item>()==none)
 assert(item_default() && !item_default(Item{7}))
 item=Item{7}
 assert(measure((&item) as ?Meter)==7 && measure(none as ?Meter)==0)
 ptr=none as ?*uint
 assert(ptr==none)
 empty ?uint=none
 assert((none as ? ?uint)==none)
 if wrapped=empty as ? ?uint: assert(wrapped==none)
 else: assert(false)
 assert(through_inference()==13)
 0
later(): 13
"""

VOID_CASES = (
    ("postfix", "main() uint uses mem: noop() as uint\n", "uint", "noop()"),
    ("scalar", "main() uint uses mem: uint(noop())\n", "uint", "noop()"),
    ("str", "main() uint uses mem: str(noop()).len\n", "str", "noop()"),
    ("bytes", "main() uint uses mem: bytes(noop()).len\n", "bytes", "noop()"),
    ("optional", "main() uint uses mem: (noop() as ?uint) ?? 13\n", "?uint", "noop()"),
    ("conditional", "main() uint uses mem: uint(if true: noop() else: noop())\n", "uint", "if true"),
    ("forward_void", "main() uint: first() as uint\nfirst(): later()\nlater() {}\n", "uint", "first()"),
    ("generic", "convert<T>(v T) T uses mem: noop() as T\nmain() uint uses mem: convert(3)\n", "uint", "noop()"),
    ("parameter", "convert<T>() T uses mem: T(noop())\nmain() uint uses mem: convert<uint>()\n", "uint", "noop()"),
    ("terminal", "id(x uint) uint: x\nmain() uint uses io mem: id(exit(31) as uint)\n", "uint", "exit(31)"),
)

EFFECT_CASE = "touch() uses io: print_u(1)\nmain() uint: touch() as uint\n"


def run(exe, source, *argv):
    return subprocess.run(
        [exe, *argv, source], cwd=source.parent, capture_output=True, text=True, timeout=60,
        env=dict(os.environ, QQ_NO_CACHE="1", QQ_STD=str(Path(__file__).resolve().parents[1] / "std")),
    )


def expect_equal(actual, expected, context):
    if actual != expected:
        raise SystemExit(f"{context!r} expected {expected!r}, got {actual!r}")


def check_diagnostics(exe, source, mode, expected_codes):
    result = run(exe, source, "check", "--json", *mode)
    context = (exe, source, mode)
    expect_equal(result.returncode, int(bool(expected_codes)), (*context, result.stdout, result.stderr))
    row = json.loads(result.stdout)
    expect_equal(row["ok"], not expected_codes, (*context, row))
    errors = row.get("errors", [])
    expect_equal([error["code"] for error in errors], expected_codes, (*context, errors))
    return errors


def check_void_casts(exe, root, mode):
    for name, body, target, operand in VOID_CASES:
        source = root / f"void_{name}.qq"
        text = "noop() {}\n" + body
        source.write_text(text, encoding="utf-8")
        (error,) = check_diagnostics(exe, source, mode, ["E116"])
        pos = text.index(operand, len("noop() {}\n"))
        loc = text.count("\n", 0, pos) + 1, pos - text.rfind("\n", 0, pos)
        actual = (error["line"], error["col"], error["msg"])
        expected = (*loc, f"cannot cast a void expression to '{target}'")
        expect_equal(actual, expected, (exe, source, mode))

    source = root / "void_effect.qq"
    source.write_text(EFFECT_CASE, encoding="utf-8")
    cast_error, effect_error = check_diagnostics(exe, source, mode, ["E116", "E105"])
    expect_equal(cast_error["msg"], "cannot cast a void expression to 'uint'", (exe, source, mode))
    expect_equal(effect_error["msg"], "function 'main' performs undeclared effect(s): io", (exe, source, mode))

    source = root / "void_unknown_optional.qq"
    source.write_text("noop() {}\nmain(): _=noop() as ?Unknown\n", encoding="utf-8")
    (target_error,) = check_diagnostics(exe, source, mode, ["E102"])
    expect_equal(target_error["msg"], "unknown type 'Unknown'", (exe, source, mode))


def check_enum_casts(exe, root, mode):
    owner = "enum Flag: off, on\nFlag.close(): _=0\n"
    for name, target, body in (
        ("local", "uint", "f(x Flag) uint: x as uint"),
        ("temporary", "bool", "f() bool: bool(Flag.on)"),
        ("branch", "f64", "f(b bool) f64: (if b: Flag.on else: Flag.off) as f64"),
    ):
        source = root / f"enum_{name}.qq"
        source.write_text(owner + body + "\n", encoding="utf-8")
        (error,) = check_diagnostics(exe, source, mode, ["E116"])
        expected = f"cannot cast owning enum 'Flag' to '{target}' without skipping 'close()'"
        expect_equal((error["line"], error["msg"]), (3, expected), (exe, source, mode))

    source = root / "enum_controls.qq"
    source.write_text(owner + """enum Tag: off, on
Tag.close(n uint): _=n
number(x Tag) uint: uint(x)+(Tag.on as uint)
identity(x Flag) Flag: x as Flag
wrap(x Flag) ?Flag: x as ?Flag
""", encoding="utf-8")
    check_diagnostics(exe, source, mode, [])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=lambda name: Path(name).resolve(), required=True)
    parser.add_argument("--qqc", type=lambda name: Path(name).resolve(), required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-cast-calls-") as temp:
        root = Path(temp)
        source = root / "cast.qq"
        source.write_text(SOURCE, encoding="utf-8")
        iface = root / "interface.qq"
        iface.write_text("""iface Meter: read() uint
struct Empty: n uint
main() uses mem:
 e=Empty{7}
 _=(&e) as ?Meter
""", encoding="utf-8")
        bad = root / "arity.qq"
        bad.write_text('main(): _=str("a","b")\n', encoding="utf-8")
        bad_void = root / "void_arity.qq"
        bad_void.write_text("noop() {}\nmain(): _=uint(noop(), 1)\n", encoding="utf-8")
        empty = root / "empty_cast.qq"
        empty.write_text("main(): _=void()\n", encoding="utf-8")
        bound = root / "callback_cast.qq"
        bound.write_text("""struct Receipt: n uint
Receipt.close() uses alloc: _=n
probe<T>(n uint):
 f=|| { r=Receipt{n}; n }
 _=T(f)
main(): probe<Fn() uint>(7)
""", encoding="utf-8")
        view = root / "return_view.qq"
        view.write_text("""convert<T>(x byte[3]) T: T(x)
f(x byte[3]) str: convert<str>(x)
""", encoding="utf-8")
        for exe in (args.qqc, args.qq):
            for target in ("native", "interp"):
                result = run(exe, source, "run", "--release", "-t", target)
                expect_equal(result.returncode, 0, (exe, source, target, result.stdout, result.stderr))
            for mode in ((), ("--safety-cfg-cutover",)):
                check_diagnostics(exe, source, mode, [])
                check_diagnostics(exe, iface, mode, ["E116"])
                check_diagnostics(exe, view, mode, ["E122"])
                check_diagnostics(exe, bound, mode, ["E105"])
                check_diagnostics(exe, empty, mode, ["E111"])
                check_diagnostics(exe, bad, mode, ["E111"])
                check_diagnostics(exe, bad_void, mode, ["E111"])
                check_void_casts(exe, root, mode)
                check_enum_casts(exe, root, mode)
    print("Cast operands and function-style byte views agree in both compilers")


if __name__ == "__main__":
    main()
