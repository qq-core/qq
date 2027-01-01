"""Resolve callback selectors and method results at the original receiver."""


def check_callbacks(run, root, failures, styles):
    # Both records and tuples can use a numeric selector. Only the callee knows which.
    (root / "callbacks.qq").write_text("""apply(f Fn((uint,uint)) uint) uint: f((1,2))
row(v client.Row,f Fn(client.Row) uint) uint: f(v)
wide(f Fn((uint,uint,(uint,uint))) uint) uint: f((1,2,(3,4)))
borrow(x *(uint,uint),f Fn(*(uint,uint)) uint) uint: f(x)
""", encoding="utf-8")
    (root / "client.qq").write_text("""import callbacks
struct Row: _0 uint
take() uint: callbacks.apply(|input| input.0)
other() uint: callbacks.row(Row{_0=1},|item| item.0)
many() uint: callbacks.wide(|cells| cells.2.1)
read(pair *(uint,uint)) uint: callbacks.borrow(pair,|p| p.0)
""", encoding="utf-8")
    run("check", "--no-cache", "client.qq")
    for style in styles:
        output = run("view", "--style", style, "client.qq")
        fields = (("input.First", "cells.V3.Second", "p.First") if style == "go" else
                  ("input[0]", "cells[2][1]", "deref(p)[0]"))
        if any(part not in output for part in (*fields, "item._0")):
            failures.append(f"callback selectors ({style})\n{output}")
    # Direct imports can require checked fields even when no call returns an error.
    (root / "std/callbacks.qq").write_text("apply(f Fn((uint,uint)) uint) uint: f((1,2))\n", encoding="utf-8")
    (root / "direct.qq").write_text("""import std/callbacks
run() uint: callbacks.apply(|value| value.0)
""", encoding="utf-8")
    run("check", "--no-cache", "direct.qq")
    output = run("view", "--style", "go", "direct.qq")
    if "value.First" not in output:
        failures.append(f"direct selector\n{output}")


def check_callback_results(run, root, failures):
    source = """import std/str
struct Counter: n uint
Counter.push(s str) uint: n+s.len
main() uses alloc:
 use b=str.to_upper("x")
 write=|| b.push("y")
 write()
"""
    path = root / "tail.qq"
    path.write_text(source, encoding="utf-8")
    run("check", "--no-cache", path.name)
    output = run("view", "--style", "go", path.name)
    if "write := func() {" not in output or "return b.push" in output:
        failures.append(f"buffer callback with an unrelated method\n{output}")

    sdk = root / "callback-sdk"
    sdk.mkdir()
    (sdk / "str.qq").write_text("""struct Buf: n uint
buf_from(s str) Buf: Buf{s.len}
Buf.push(s str) uint: n+s.len
""", encoding="utf-8")
    path.write_text("""import std/str
size() uint:
 b=str.buf_from("x")
 f=|| b.push("y")
 f()
""", encoding="utf-8")
    run("check", "--no-cache", path.name, sdk=sdk)
    output = run("view", "--style", "go", path.name, sdk=sdk)
    if "f := func() uint {" not in output or "return b.push" not in output:
        failures.append(f"callback with a selected SDK result\n{output}")

    # A method's type parameter belongs to the receiver, even inside a callback.
    path.write_text("""struct Box<T>: value T
Box<T>.read() T: value
struct Pair: read fn() uint
total(box Box<uint>,p Pair) uint:
 take=|| box.read()
 field=p.read
 via=|| field()
 take()+via()
""", encoding="utf-8")
    run("check", "--no-cache", path.name)
    output = run("view", "--style", "go", path.name)
    for name in ("take", "via"):
        if f"{name} := func() uint {{" not in output:
            failures.append(f"callback result for {name}\n{output}")
