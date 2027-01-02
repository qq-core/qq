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


def check_cursor_types(run, root, failures):
    # A selected SDK can exchange item and pointer results without renaming its cursors.
    sdk = root / "cursor-sdk"
    sdk.mkdir()
    (sdk / "iter.qq").write_text("""struct Refs<T>: value T
Refs<T>.next() ?T: none
refs<T>(src const []T) Refs<T>: Refs<T>{value=src[0]}
struct Items<T>: value T
Items<T>.next() ?const *T: none
struct Flow<T>: value T
Flow<T>.next() ?const *T: none
Flow<T>.iter() Items<T>: Items<T>{value=value}
""", encoding="utf-8")
    path = root / "cursor.qq"
    path.write_text("""import std/iter
struct Row: n uint
Row.take<U>(v U) U: v
struct Box<T>: value T
Box<T>.take<U>(v U) U: v
pick(xs iter.Refs<Row>,ys iter.Flow<Row>,rows const []Box<Box<(Row,uint)>>) uint:
 for x in xs: return x.take<uint>(1)
 saved=ys
 for y in saved: return y.take<uint>(2)
 copies=iter.refs(rows)
 for z in copies: return z.take<uint>(3)
 for w in ys.iter(): return w.take<uint>(4)
 0
""", encoding="utf-8")
    run("check", "--no-cache", path.name, sdk=sdk)
    output = run("view", "--style", "go", path.name, sdk=sdk)
    args = ("&x, 1", "y, 2", "w, 4")
    if "qq_Box_take[uint](&z, 3)" not in output or any(f"qq_Row_take[uint]({arg})" not in output for arg in args):
        failures.append(f"cursor method receivers\n{output}")


def check_callback_results(run, root, failures):
    check_cursor_types(run, root, failures)
    check_vector_callbacks(run, root, failures)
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

    # Borrowed inputs alone cannot distinguish a predicate from a comparator.
    path.write_text("""import std/vec
group(xs *vec.Vec<(uint,uint)>):
 xs.dedup_by(|earlier,later| earlier.0==later.1)
 xs.sort_by(|first,second| (first.0 as int)-(second.1 as int))
""", encoding="utf-8")
    run("check", "--no-cache", path.name)
    for selected in (None, sdk):
        output = run("view", "--style", "go", path.name, sdk=selected)
        flat = " ".join(output.split())
        names = ("earlier", "later", "first", "second")
        borrowed = all(f"{name} /* readonly */ *Tuple[uint, uint]" in flat for name in names)
        if (not borrowed or ") bool { return earlier.First == later.Second" not in flat
                or ") int { return int(first.First) - int(second.Second)" not in flat):
            failures.append(f"vector callback signatures with SDK {selected}\n{output}")


def check_vector_callbacks(run, root, failures):
    # A project import and the prelude can both supply Vec in one file.
    project = root / "vector-project"
    (project / "std").mkdir(parents=True)
    (project / "std/vec.qq").write_text("""struct Vec<T>: item T
new<T>() Vec<T>: Vec<T>{}
struct Bag<T>: item T
Bag<E>.push(x E): _=x
filled<T>(n uint,x T) Bag<T>: Bag<T>{}
Vec<E>.any(p Fn(E) uint) uint: 0
Vec<E>.inspect(p Fn(const *E) bool) bool: true
""", encoding="utf-8")
    source = """import std/vec as rows
read(ys Vec<(uint,uint)>) bool uses alloc:
 xs=rows.new<(uint,uint)>()
 xs.any(|a|a.0)>0&&xs.inspect(|c|c.1>0)&&ys.any(|b|b.1>0)
"""
    path = project / "values.qq"
    path.write_text(source, encoding="utf-8")
    run("check", "--no-cache", path.name, cwd=project)
    for style in ("python", "js"):
        output = run("view", "--style", style, path.name, cwd=project)
        if not all(s in output for s in ("a[0]", "deref(c)[1]", "deref(b)[1]")) or "deref(a)" in output:
            failures.append(f"vector callback arguments ({style})\n{output}")
    # An unrelated missing import must leave the resolved signatures intact.
    for prefix in ("", "import unfinished\n"):
        path.write_text(prefix + source, encoding="utf-8")
        output = run("view", "--style", "go", path.name, cwd=project)
        flat = " ".join(output.split())
        if not all(s in flat for s in ("func(a Tuple[uint, uint]) uint",
                                       "func(c /* readonly */ *Tuple[uint, uint]) bool",
                                       "func(b /* readonly */ *Tuple[uint, uint]) bool")):
            failures.append(f"vector callback signatures\n{output}")
    # A familiar factory name can return a different collection.
    path.write_text("""import std/vec as rows
read(v rows.Vec<uint>) uint:
 xs=rows.filled<uint>(1,9)
 xs.push(8)
 v.any(|x|x)
""", encoding="utf-8")
    run("check", "--no-cache", path.name, cwd=project)
    output = run("view", "--style", "python", path.name, cwd=project)
    if "xs.push(8)" not in output:
        failures.append(f"non-vector factory result\n{output}")
