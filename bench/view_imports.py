# SPDX-License-Identifier: Apache-2.0
"""Exercise preview guards and length selectors across module boundaries."""
import re

from view_sdk_results import check_sdk_results


def guard_results(run, root, failures, styles):
    # A project may replace a scalar SDK result with an optional pair.
    (root / "std/str.qq").write_text("find(s,t str) ?(uint,uint): (s.len,t.len)\n", encoding="utf-8")
    (root / "pair.qq").write_text("""import std/str as words
length(s str) uint:
 let n=words.find(s,s) else: return 1
 n.0
""", encoding="utf-8")
    run("check", "--no-cache", "pair.qq")
    out = run("view", "--style", "go", "pair.qq")
    if "qq |  let n=words.find(s,s)" not in out:
        failures.append(f"local optional pair\n{out}")
    # The binding holds a bool in both arms. Only the optional admits false.
    (root / "std/flags.qq").write_text("""enabled(x bool) bool: x
value(n uint) uint: n
maybe(x bool) ?bool: x
""", encoding="utf-8")
    direct = """import std/flags
read(flag bool,n uint) uint:
 if yes=flags.enabled(flag): return 1
 elif count=flags.value(n): return count
 while present=flags.maybe(flag): return 2
 3
"""
    alias = direct.replace("flags.enabled(flag)", "saved").replace(
        " if yes=", " saved=flags.enabled(flag)\n if yes=")
    # The initializer still names the imported call after a payload is unwrapped.
    payload = alias.replace(") uint:", ") ?uint:").replace(
        "saved=flags.enabled(flag)", "opt=flags.maybe(flag)\n saved=opt?")
    # Unwrapping a typed parameter also changes the type of the tested value.
    typed = alias.replace("flag bool,n", "flag bool,opt ?bool,n").replace(") uint:", ") ?uint:").replace(
        "saved=flags.enabled(flag)", "saved=opt?")
    for file, source in (("guards.qq", direct), ("alias.qq", alias), ("payload.qq", payload), ("typed.qq", typed)):
        (root / file).write_text(source, encoding="utf-8")
        run("check", "--no-cache", file)
        for style, tests in (
            ("python", (r"if \(\w+ := (?:flags.enabled\(flag\)|saved)\):", r"\) != 0:", r"\) is not None:")),
            ("js", (r"if \(\w+\)", r" !== 0\)", r" !== null\)")),
            ("go", (r"if (\w+) := (?:flags.enabled\(flag\)|saved); \1 \{", r" != 0 \{", r"present := \*")),
        ):
            out = run("view", "--style", style, file)
            if any(not re.search(test, out) for test in tests):
                failures.append(f"{file} ({style})\n{out}")
    # Both declarations return ?uint. The first call can also propagate an
    # inferred error, leaving its optional tag in place after the question mark.
    (root / "inferred.qq").write_text("""import std/flags
maybe(x ?uint) ?uint:
 if n=x: return n
 fail gone
keep(x ?uint) ?uint: x
read(x ?uint,flag bool) ?uint!gone:
 if ready=flags.enabled(flag): return 1
 saved=maybe(x)?
 if value=saved: return value
 plain=keep(x)?
 if count=plain: return count
 none
""", encoding="utf-8")
    run("check", "--no-cache", "inferred.qq")
    for style, tag, number in (
        ("python", ":= saved) is not None", ":= plain) != 0"),
        ("js", " !== null)", " !== 0)"),
        ("go", " != nil {", " != 0 {"),
    ):
        out = run("view", "--style", style, "inferred.qq")
        saved, _, plain = out.partition("plain ")
        if tag not in saved.partition("saved ")[2] or number not in plain:
            failures.append(f"inferred result ({style})\n{out}")
    # An iter method can return an indexed sequence through a nested receiver.
    (root / "projected.qq").write_text("""import std/flags
struct Inner: vals const []uint
Inner.iter() const []uint: vals
struct Outer: inner Inner
read(flag bool,o Outer) uint:
 if yes=flags.enabled(flag): return 1
 xs=o.inner.iter()
 for i,v in xs: return i+v
 0
""", encoding="utf-8")
    run("check", "--no-cache", "projected.qq")
    for style, fragment in (("python", "enumerate(xs)"), ("js", "xs.entries()")):
        out = run("view", "--style", style, "projected.qq")
        if fragment not in out:
            failures.append(f"projected sequence ({style})\n{out}")
    # The imported guard and the unpacked pair both need a checked result.
    (root / "unpacked.qq").write_text("""import std/flags
read(flag bool,values ((uint,uint),uint)) uint:
 if ready=flags.enabled(flag): return 1
 pair,n=values
 pair.0+n
""", encoding="utf-8")
    run("check", "--no-cache", "unpacked.qq")
    for style in styles:
        out = run("view", "--style", style, "unpacked.qq")
        if ("pair.First" if style == "go" else "pair[0]") not in out:
            failures.append(f"unpacked selector ({style})\n{out}")
    # These calls require different tests for the same source condition.
    (root / "kinds.qq").write_text("""pick<T>(x T) uint:
 if chosen=x: return 1
 0
both(x ?bool) uint: pick(false)+pick(x)
struct T: flag bool
struct A: flag bool
struct B: flag ?bool
implicit<T>(use item T) uint:
 if yes=flag: return 1
 0
pairs(a A,b B) uint: implicit(a)+implicit(b)
unused<T>(x T) uint:
 if value=x: return 1
 0
repeat<T>(x T) uint:
 while item=x:
  item=1
  return 2
 0
known(x uint) uint:
 while item=x:
  item=1
  return item
 0
""", encoding="utf-8")
    run("check", "--no-cache", "kinds.qq")
    for style in styles:
        out = run("view", "--style", style, "kinds.qq")
        for guard in ("if chosen=x:", "if yes=flag:", "if value=x:", "while item=x:"):
            if f"qq |  {guard}" not in out:
                failures.append(f"unresolved guard ({style})\n{out}")
                break
        if style == "go" and not re.search(r"item := (qq_guard\d+)\s+_ = item\s+item = 1\s+return item", out):
            failures.append(f"loop reassignment\n{out}")

    # The implicit variant belongs to the imported enum even inside its namesake's arm.
    (root / "shade.qq").write_text("pub enum Shade: light,dark\n", encoding="utf-8")
    source = """import shade.*
pick(x uint) Shade:
 if Shade=x: return .light
 .dark
"""
    for wildcard in (True, False):
        code = source if wildcard else source.replace(".*", ": Shade")
        (root / "pick.qq").write_text(code, encoding="utf-8")
        run("check", "--no-cache", "pick.qq")
        for style in styles:
            out = run("view", "--style", style, "pick.qq")
            if style == "go" or wildcard and style == "js":
                if "qq |  if Shade=x:" not in out or "return Shade.light" in out:
                    failures.append(f"hidden variant ({style})\n{out}")
            elif "return Shade.light" not in out or re.search(r"let Shade =", out):
                failures.append(f"visible variant ({style})\n{out}")


def sdk_lengths(run, root, failures, styles):
    # An unrelated missing dependency need not hide these public field types.
    project = root / "lengths"
    project.mkdir()
    (project / "data.qq").write_text("""import marker
import std/str
struct Count: len uint
struct Page: items Vec<uint>,count Count,buf str.Buf
load() Page: Page{}
count() uint: marker.n()
""", encoding="utf-8")
    (project / "size.qq").write_text("""import data
size() uint uses alloc:
 p=data.load()
 p.items.as_const_slice().len+p.count.len+p.buf.as_str().len
""", encoding="utf-8")
    preview = {style: run("view", "--style", style, "size.qq", cwd=project) for style in styles}
    (project / "marker.qq").write_text("n() uint: 1\n", encoding="utf-8")
    run("check", "--no-cache", "size.qq", cwd=project)
    for style, output in preview.items():
        if "p.count.len" not in output or output != run("view", "--style", style, "size.qq", cwd=project):
            failures.append(f"Unrelated import changed public field lengths in {style}\n{output}")

    # An unrelated conditional forces a full check, even before size has a caller.
    (project / "item.qq").write_text("""struct Count: len uint
struct Item<T>: value T
Item<T>.read() T: value
Item<T>.take() T!empty: value
Item<T>.repeat() (T,T): (value,value)
struct Packet: head Item<Count>,pair Item<(uint,uint)>,unit Item<uint>
get() Packet: Packet{}
""", encoding="utf-8")
    generic = """import data
import item
size<T>(x T) uint uses alloc:
 p=data.load()
 packet=item.get()
 p.items.as_const_slice().len+p.count.len+p.buf.as_str().len+packet.head.read().len
other(flag bool) uint uses alloc:
 p=if flag: data.load() else: data.load()
 p.count.len
discard<T>(x T) uint!empty:
 packet=item.get()
 _=packet.pair.take()?
 saved=packet.pair.take()?
 saved.0+packet.pair.take()?.1+packet.pair.read().0+packet.unit.repeat().1
"""
    (project / "size.qq").write_text(generic, encoding="utf-8")
    before = {style: run("view", "--style", style, "size.qq", cwd=project) for style in styles}
    caller = "invoke() uint!empty uses alloc: size<uint>(1)+discard<uint>(1)?\n"
    (project / "size.qq").write_text(generic + caller, encoding="utf-8")
    run("check", "--no-cache", "size.qq", cwd=project)
    for style, output in before.items():
        forms = ("if _, err := packet.pair.take()", "saved.First", "propagate(packet.pair.take()).Second",
                 "packet.pair.read().First", "tuple(packet.unit.repeat()).Second")
        if style == "go" and not all(form in output for form in forms):
            failures.append(f"Generic tuple lost its result shape\n{output}")
        if not run("view", "--style", style, "size.qq", cwd=project).startswith(output.rstrip()):
            failures.append(f"Calling a generic changed its field lengths in {style}\n{output}")

    # Without a caller a generic body has no checked selector to consult.
    source = "size<T>(dst *Buf, x T) uint: dst.len\n"
    path = root / "prelude.qq"
    path.write_text(source + "count(dst *Buf) uint: size(dst, 1)\n", encoding="utf-8")
    run("check", "--no-cache", path.name)
    path.write_text(source, encoding="utf-8")
    for style, expr in (("python", "byte_len(dst)"), ("js", "byteLength(dst)"), ("go", "uint(len(dst))")):
        output = run("view", "--style", style, path.name)
        if f"return {expr}" not in output:
            failures.append(f"Prelude buffer in a generic function in {style}\n{output}")

    (root / "std/path.qq").write_text("""struct Count: len int
base(s str) Count: Count{len=s.len as int}
""", encoding="utf-8")
    (root / "size.qq").write_text("""import std/path as p
direct(s str) int: p.base(s).len
alias(s str) int:
 value=p.base(s)
 value.len
generic<T>(x T) int:
 item=p.base("text")
 item.len
""", encoding="utf-8")
    for sdk in (None, root / "std"):
        run("check", "--no-cache", "size.qq", sdk=sdk)
        for style in styles:
            output = run("view", "--style", style, "size.qq", sdk=sdk)
            if any(f"return {base}.len" not in output for base in ("p.base(s)", "value", "item")):
                failures.append(f"Project result should keep its field in {style} with {sdk}\n{output}")
    # Check each input alone. An unrelated call can request all checked results.
    sdk = root / "sdk"
    sdk.mkdir()
    check_sdk_results(run, root, failures, styles)
    # Exercise each result on its own so a different lookup cannot force a second pass.
    (root / "items.qq").write_text("""struct Count: len uint
struct Box<T>: value T, item Count
pick(limit uint=1) Count: Count{len=limit}
item() ?Count: pick()
text() ?str: "abc"
read() (uint,uint)!bad: (1,2)
const TITLE="αβ"
struct Unit: value str
open() Unit!bad: Unit{value=TITLE}
Unit.parts(limit uint=1) (str,uint)!bad: (value,limit)
struct Table: rows Unit[1]
table() Table: Table{rows=[Unit{value=TITLE}]}
""", encoding="utf-8")
    # An implicit sibling wins over the same module name in the selected SDK.
    (sdk / "items.qq").write_text("""struct Count: len uint
struct Unit: value Count
struct Table: rows Unit[1]
table() Table: Table{rows=[Unit{value=Count{len=1}}]}
""", encoding="utf-8")
    (sdk / "url.qq").write_text("""struct Count: len uint
parse_target(s str) (str,Count)!bad: (s,Count{len=s.len})
""", encoding="utf-8")
    # The fallible call requests a checked pass in Go. It must keep the optional payload's shape.
    optional = ("import items\nsize<T>(x T) uint:\n v=items.{}() else return 0\n v.len\n"
                "more() uint!bad:\n a,b=items.read()?\n a+b")
    for source, invoke, expected, text in (
        (optional.format("item"), "invoke() uint: size<uint>(1)", "v.len", False),
        (optional.format("text"), "invoke() uint: size<uint>(1)", "v", True),
        ("size<T>(x T) uint: items.table().rows[0].value.len",
         "invoke() uint: size<uint>(1)", "items.table().rows[0].value", True),
        ("import items\nsize<T>(x T) uint: items.pick().len",
         "invoke() uint: size<uint>(1)", "items.pick().len", False),
        ("import items\nsize<T>(x items.Box<T>) uint: x.item.len",
         "invoke() uint: size<uint>(items.Box<uint>{value=1 item=items.pick()})", "x.item.len", False),
        ('import std/url\nsize<T>(x T) uint!bad:\n _,part=url.parse_target("x")?\n part.len',
         "invoke() uint!bad: size<uint>(1)?", "part.len", False),
        ("import items: TITLE\nsize<T>(x T) uint: TITLE.len", "invoke() uint: size<uint>(1)", "TITLE", True),
        ("import items\nsize<T>(x T) uint!bad:\n unit=items.open()?\n label,_=unit.parts()?"
         "\n items=1\n label.len+items",
         "invoke() uint!bad: size<uint>(1)?", "label", True),
    ):
        path.write_text(f"{source}\n{invoke}\n", encoding="utf-8")
        run("check", "--no-cache", path.name, sdk=sdk)
        path.write_text(source + "\n", encoding="utf-8")
        for style, pattern in (("python", "byte_len({})"), ("js", "byteLength({})"), ("go", "len({})")):
            output = run("view", "--style", style, path.name, sdk=sdk)
            part = pattern.format(expected) if text else f"return {expected}"
            if part not in output or "propagate(" in output:
                failures.append(f"Uninstantiated imported result {expected} in {style}\n{output}")

    # A name in a branch may shadow the import at the eventual use.
    (sdk / "chain.qq").write_text("""import std/items
struct Count: len uint
struct Unit: value Count
make() Unit: Unit{}
Unit.step(offset uint=1) items.Unit: items.Unit{}
""", encoding="utf-8")
    (root / "localtype.qq").write_text("""struct Unit: value str
new() Unit: Unit{}
Unit.make() Unit: Unit{}
Unit.step() Unit: Unit{}
""", encoding="utf-8")
    for access in ("source.value", "source.step().value"):
        path.write_text(f"""import std/items
import std/chain
import localtype
size(flag bool) uint:
 source=localtype.new()
 if flag:
  chain=localtype.new()
  source=chain.make()
 {access}.len
""", encoding="utf-8")
        run("check", "--no-cache", path.name, sdk=sdk)
        output = run("view", "--style", "python", path.name, sdk=sdk)
        if f"return byte_len({access})" not in output:
            failures.append(f"Branch-local receiver changed the length of {access}\n{output}")

    # A second lookup can require a full check before the generic is instantiated.
    source = """import std/items
import std/chain
size<T>(x T) uint:
 unit=chain.make().step(offset=1)
 unit.read().len+unit.value.len
other(flag bool) uint:
 a=if flag: chain.make() else: chain.make()
 a.value.len
"""
    for result in ('str: "é"', "Count: value"):
        (sdk / "items.qq").write_text(
            f"struct Count: len uint\nstruct Unit: value Count\nUnit.read() {result}\n", encoding="utf-8")
        path.write_text(source + "invoke() uint: size<uint>(1)\n", encoding="utf-8")
        run("check", "--no-cache", path.name, sdk=sdk)
        checked = {style: run("view", "--style", style, path.name, sdk=sdk) for style in styles}
        path.write_text(source, encoding="utf-8")
        for style, expected in checked.items():
            output = run("view", "--style", style, path.name, sdk=sdk)
            if not output.strip() or not expected.startswith(output.rstrip()):
                failures.append(f"Imported method result changed after specialization in {style}\n{output}")

    # An optional binding can also hide a parameter of another imported type.
    path.write_text("""import std/chain
import localtype
size(y chain.Unit,opt ?localtype.Unit) uint:
 x=localtype.new()
 if y=opt: x=y
 alias=x
 alias.value.len
""", encoding="utf-8")
    run("check", "--no-cache", path.name, sdk=sdk)
    output = run("view", "--style", "python", path.name, sdk=sdk)
    if "return byte_len(alias.value)" not in output:
        failures.append(f"An assignment captured the outer parameter type\n{output}")

    # A wildcard can bind a receiver under the same name as the module.
    (root / "tool.qq").write_text(
        'struct File: n uint\nmut tool File\nFile.read() str: "é"\nread() [2]byte: [1,2]\n', encoding="utf-8")
    path.write_text("import tool.*\nsize() uint uses state: tool.read().len\n", encoding="utf-8")
    run("check", "--no-cache", path.name, sdk=sdk)
    output = run("view", "--style", "python", path.name, sdk=sdk)
    if "byte_len(tool.read())" not in output:
        failures.append(f"Wildcard receiver used the module result\n{output}")

    # A failed lookup must discard facts gathered from earlier imports.
    (root / "labels.qq").write_text(
        'struct Row: value str, _text str\nmake() Row: Row{value="a" _text="b"}\n', encoding="utf-8")
    for field, helper in (("value", "byte_len"), ("_text", "len")):
        access = f"labels.make().{field}"
        path.write_text(f"import items\nimport labels\nsize() uint: items.TITLE.len+{access}.len\n", encoding="utf-8")
        output = run("view", "--style", "python", path.name, sdk=sdk)
        if f"return {helper}(items.TITLE) + {helper}({access})" not in output:
            failures.append(f"Imported field visibility changed the preview for {field}\n{output}")

    # A selected SDK can store a different type than the argument written on Vec.
    (sdk / "vec.qq").write_text("""struct Count: len uint
struct Real: name Count
struct Vec<T>: ptr *Real,len,cap uint
""", encoding="utf-8")
    (root / "reports.qq").write_text("""import std/vec
struct Row: name str
struct Report: rows vec.Vec<Row>
""", encoding="utf-8")
    path.write_text("size(u const *reports.Report) uint: u.rows[0].name.len\n", encoding="utf-8")
    run("check", "--no-cache", path.name, sdk=sdk)
    output = run("view", "--style", "python", path.name, sdk=sdk)
    if "return u.rows[0].name.len" not in output:
        failures.append(f"Indexed field depends on the selected vector pointee\n{output}")

    # The importer can name both a path package and a sibling with the same stem.
    app, pkg = root / "app", root / "device"
    app.mkdir()
    pkg.mkdir()
    (app / "qq.toml").write_text('name="app"\n[deps]\ndevice={path="../device"}\n', encoding="utf-8")
    (pkg / "qq.toml").write_text('name="device"\nversion="1.0.0"\n', encoding="utf-8")
    (pkg / "lib.qq").write_text('word() str: "αβ"\n', encoding="utf-8")
    (app / "device.qq").write_text("struct Count: len uint\nword() Count: Count{len=2}\n", encoding="utf-8")
    run("sync", "--json", cwd=app)
    source = "import device as lib\nsize<T>(x T) uint: device.word().len+lib.word().len\n"
    path = app / "main.qq"
    path.write_text(source + "invoke() uint: size<uint>(1)\n", encoding="utf-8")
    run("check", "--no-cache", path.name, cwd=app)
    path.write_text(source, encoding="utf-8")
    output = run("view", "--style", "python", path.name, cwd=app)
    if "device.word().len + byte_len(lib.word())" not in output:
        failures.append(f"Sibling and aliased package with the same name\n{output}")

    (sdk / "os.qq").write_text("""struct Count: len uint
arg_at(i uint) ?Count: none
""", encoding="utf-8")
    (root / "size.qq").write_text("""import std/os
size() uint:
 saved=os.arg_at(0)
 let entry=saved else: return 0
 entry.len
""", encoding="utf-8")
    run("check", "--no-cache", "size.qq", sdk=sdk)
    output = run("view", "--style", "go", "size.qq", sdk=sdk)
    if "return entry.len" not in output:
        failures.append(f"An optional alias must use the selected SDK result\n{output}")
    # A direct import keeps its signature even without a generic caller.
    source = """import std/os: arg_at
size<T>(x T) uint:
 saved=arg_at(0)
 let entry=saved else: return 0
 entry.len
"""
    for result, expressions in (
        ("Count", ("entry.len", "entry.len", "entry.len")),
        ("str", ("byte_len(entry)", "byteLength(entry)", "uint(len(entry))")),
        ("[]byte", ("len(entry)", "entry.length", "uint(len(entry))")),
    ):
        (sdk / "os.qq").write_text(f"struct Count: len uint\narg_at(i uint) ?{result}: none\n", encoding="utf-8")
        (root / "size.qq").write_text(source + "invoke() uint: size<uint>(1)\n", encoding="utf-8")
        run("check", "--no-cache", "size.qq", sdk=sdk)
        (root / "size.qq").write_text(source, encoding="utf-8")
        for style, expr in zip(("python", "js", "go"), expressions):
            output = run("view", "--style", style, "size.qq", sdk=sdk)
            if f"return {expr}" not in output:
                failures.append(f"Uninstantiated selector on ?{result} in {style}\n{output}")

    for declaration, source, value in (
        ("struct Vec<T>: len int", "size(x Vec<int>) int: x.len", "x"),
        ("struct Vec<T>: len int", "size<T>(x Vec<T>) int:\n saved=x\n saved.len", "saved"),
        ("struct Vec<T>: len int", "size<T>(x []Vec<T>) int: x[0].len", "x[0]"),
        ("struct Vec<T>: ptr *T,len,cap uint\nstruct Count: len int\nVec<T>.take() Count: Count{len=2}",
         "import std/vec as v\nsize(x v.Vec<int>) int: x.take().len", "x.take()"),
    ):
        (sdk / "vec.qq").write_text(declaration + "\n", encoding="utf-8")
        (root / "size.qq").write_text(source + "\n", encoding="utf-8")
        run("check", "--no-cache", "size.qq", sdk=sdk)
        for style in styles:
            output = run("view", "--style", style, "size.qq", sdk=sdk)
            if f"return {value}.len" not in output:
                failures.append(f"Imported field in {style}\n{output}")

    (sdk / "vec.qq").write_text(
        "struct Vec<T>: ptr *T,len,cap uint\nsize(x const *Vec<int>) uint: x.len\n", encoding="utf-8")
    run("check", "sdk/vec.qq", sdk=sdk)
    if "return uint(len(x))" not in run("view", "--style", "go", "sdk/vec.qq", sdk=sdk):
        failures.append("An SDK vector in its own module should retain its intrinsic length")

    # A selective import can bind the same module name as an earlier alias.
    (sdk / "other.qq").write_text("struct Vec<T>: len uint\nzero() uint: 0\n", encoding="utf-8")
    (sdk / "source.qq").write_text("""import std/vec as other
import std/other: zero
items() other.Vec<byte>: other.Vec<byte>{len=zero()}
""", encoding="utf-8")
    (root / "size.qq").write_text("import std/source\nsize() uint: source.items().len\n", encoding="utf-8")
    run("check", "--no-cache", "size.qq", sdk=sdk)
    for style in styles:
        output = run("view", "--style", style, "size.qq", sdk=sdk)
        if "return source.items().len" not in output:
            failures.append(f"Selected module field in {style}\n{output}")

    # The nested module can be assigned a numbered name when vec and std_vec are taken.
    (sdk / "std").mkdir()
    (sdk / "std/vec.qq").write_text("struct Vec<T>: ptr *T,len,cap uint\n", encoding="utf-8")
    (root / "std_vec.qq").write_text("struct Tag: id uint\n", encoding="utf-8")
    (root / "vec.qq").write_text("""import std_vec as data
import std/vec as v
size(x *v.Vec<int>, tag data.Tag) uint: x.len
""", encoding="utf-8")
    run("check", "--no-cache", "vec.qq", sdk=sdk)
    for style in styles:
        output = run("view", "--style", style, "vec.qq", sdk=sdk)
        if "return x.len" not in output:
            failures.append(f"Numbered module field in {style}\n{output}")
