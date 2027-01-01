#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check projected syntax and selector spellings against the source types."""
import argparse
import ast
from pathlib import Path
from shutil import which
import subprocess
import warnings
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
SOURCE = """import std/map
struct Row: _0 uint
struct Input: rows Vec<Row>
Input.into_entries() Vec<Row>: rows.take()
struct Factory: n uint
Factory.new() Input uses alloc: Input{rows=vec.new<Row>()}
read(map Factory) uses alloc:
 table=map.new()
 rows=table.into_entries()
 rows.sort_by_key(|a|a.0)
sort(rows *Vec<(str,uint)>,wide *Vec<(bool,str,uint)>) uses alloc:
 rows.sort_by_key(|a|a.0)
 wide.sort_by_key(|a|a.2)
key(x uint) byte: x as byte
apply(f OwnedFn(uint) uint uses alloc) uint uses alloc: f(3)
top(rows *Vec<(uint,uint)>) uses alloc:
 rows.sort_by_key(|a| key(a.0))
nest(rows Vec<(uint,uint)>) uint uses alloc:
 apply(move |x| {
  rows.sort_by_key(|a| key(a.0))
  x
 })
steps(rows *Vec<(uint,uint)>) uses alloc:
 rows.sort_by_key(|a| {
  value=key(a.0)
  value
 })
nested() uses alloc:
 m=map.new<str,(uint,uint)>()
 for pair in m: _=pair.1.0
 for _,value in m.iter(): _=value.0
 rows=m.into_entries()
 copy=rows.take()
 copy.sort_by_key(|m|m.1.0)
implicit(rows *vec.Vec<(bool,(uint,uint),uint)>) bool uses alloc:
 xs=vec.new<(uint,uint)>()
 xs.push((1,2))
 a=xs.any(|seen| seen.0>0)
 moved=xs.take()
 b=moved.any(|taken| taken.1>0)
 a&&b&&rows.any(|wide| wide.2>0&&wide.1.0>0)
order() uses alloc:
 xs=vec.new<uint>()
 xs.sort_by(|earlier,later| (*earlier as int)-(*later as int))
predicates(rows *Vec<(uint,uint)>):
 _=rows.find_by(|h| h.0==0)
 _=rows.any(|i| i.1==0)
 _=rows.all(|j| j.0==0)
 _=rows.any(|spelled| spelled._1==1)
 rows.retain(|k| k.1>0)
single() uses alloc:
 m=map.str_new()
 rows=m.entries()
 rows.retain(|kept|kept.1>0)
typed(m *map.Map<str,(uint,uint)>):
 for _,p in m.iter(): _=p.0
cloned(m *map.Map<str,(uint,uint)>,i ?uint) uses alloc:
 copy=m.clone()
 if m=i:
  for _,val in copy: _=val.0
  pairs=copy.into_entries()
  moved=pairs.take()
  moved.sort_by_key(|entry|entry.1.1+m)
  moved.retain(|named| named._1._0>0)
visit_pair(f Fn((uint,uint)) uint,n uint) uint: f((n,n))
same<T>(f Fn(T) uint,x T) uint: f(x)
keep(f OwnedFn((uint,uint)) uint uses alloc,n uint) uint uses alloc: f((n,n))
struct Visit: n uint
Visit.visit(f Fn((uint,uint)) uint) uint: f((n,n))
test_local(v Visit) uint uses alloc:
 a=visit_pair(|inline| inline.1,1)
 b=visit_pair(n=2,f=|block| {
  y=block.0
  y
 })
 c=v.visit(|method| method.1)
 d=same<(uint,uint)>(|generic| generic.0,(1,2))
 e=keep(move |capture| { capture.0 },3)
 a+b+c+d+e
visit(xs *Vec<OwnedFn(uint) uint>) bool:
 xs.any(|f| true)
struct Holder: run Fn(Fn((uint,uint)) uint) uint
apply_local(f Fn((uint,uint)) uint) uint: f((1,2))
by_field(h Holder) uint: h.run(|infield| infield.0)
by_alias() uint:
 runner=apply_local
 runner(|alias| alias.0)
by_parameter(run Fn(Fn((uint,uint)) uint) uint) uint: run(|param| param.0)
apply_ptr<T>(f Fn(const *T) uint,x const *T) uint: f(x)
by_ptr(x const *(uint,uint)) uint: apply_ptr<(uint,uint)>(|wrapped| wrapped.1,x)
struct Bag<T>: value T
Bag<T>.pick(f Fn(T) uint) uint: f(value)
by_generic(v Bag<(uint,uint)>) uint: v.pick(|elem| elem.0)
insert(xs *Vec<OwnedFn((uint,uint)) uint uses alloc>) uses alloc:
 xs.push(move |captured| { captured.0 })
 xs.set(0,move |replaced| { replaced.1 })
bind() uint uses alloc:
 f OwnedFn((uint,uint)) uint uses alloc=move |assigned| { assigned.0 }
 f((1,2))
maker() OwnedFn((uint,uint)) uint uses alloc uses alloc:
 return move |output| { output.1 }
struct Walk: n uint
Walk.apply<T>(f Fn(T) uint,x T) uint: f(x)
run_method(w Walk) uint: w.apply<(uint,uint)>(|explicit| explicit.0,(1,2))
struct Walker<T>: run Fn(Fn(T) uint) uint
by_generic_field(w Walker<(uint,uint)>) uint: w.run(|field| field.1)
struct Job: cb OwnedFn((uint,uint)) uint uses alloc
make() Job uses alloc: Job{cb=move |held| { held.1 }}
struct Stepper<T>: cb Fn(T) uint
by_literal() uint:
 job=Stepper<(uint,uint)>{cb=|stored| stored.0}
 job.cb((1,2))
label(s str) uint:
 match s:
  "a\\0b": 1
  _: 0
test "case\\x001":
 assert(true)
rank() uses alloc:
 m=map.new<str,uint>()
 rows=m.into_entries()
 rows.sort_by(|a,b| {
  left=a.1
  if left==b.1: 0 elif left<b.1: -1 else: 1
 })
"""


def parse(style, output):
    if style == "python":
        with warnings.catch_warnings():
            warnings.simplefilter("error", SyntaxWarning)
            compile(output, "<qq view>", "exec")
    elif style == "go" and which("gofmt"):
        subprocess.run(["gofmt", "-e"], input="package sample\n" + output, timeout=15,
                       text=True, stdout=subprocess.DEVNULL, check=True)
    elif style == "js" and which("node"):
        # The js projection includes TypeScript annotations. Parse without evaluating it.
        parser = """
const strip = require("module").stripTypeScriptTypes
if (strip) strip(require("fs").readFileSync(0, "utf8"))
else console.log("Skipping TypeScript parsing on this Node version")
"""
        subprocess.run(["node", "--no-warnings", "-e", parser], input=output,
                       text=True, timeout=15, check=True)


def projected(output):
    return "\n".join(line for line in output.splitlines() if not line.lstrip().startswith(("# qq |", "// qq |")))


def check_results(run, root):
    # A method name can also qualify a module. Fields and bare calls still use the receiver.
    (root / "tools.qq").write_text("key() uint: 2\nlen() uint: 3\nsort() uint: 1\n", encoding="utf-8")
    (root / "qualified.qq").write_text("""import tools: sort
import tools as sort
import tools as source
struct Box: value uint
Box.sort() uint: value
Box.len<T>(x T) T: x
apply(b Box) uint: b.len<uint>(1)
apply_ptr(b *Box) uint: b.len<uint>(2)
box() Box: Box{1}
from_value(qq_receiver0 uint) uint: box().len<uint>(qq_receiver0)
items(b []Box) []Box: b
from_item(b []Box) uint: items(b)[0].len<uint>(4)
id<T>(x T) T: x
via_id(b Box) uint: id<Box>(b).len<uint>(5)
struct Wrap<T>: value T
Wrap<T>.take<U>(x U) U: x
wrap<T>(x T) Wrap<T>: Wrap<T>{x}
via_wrap() bool: wrap<uint>(6).take<bool>(true)
Box.read() uint:
 size=sort.len
 saved=size
 sort.key()+sort.len()+saved()+sort()
consume(f fn() uint) uint: f()
Box.via() uint: consume(sort.len)
Box.give() fn() uint: sort.len
Box.local(ok bool):
 if ok: 1
 else:
  source="abc"
  source.len+1
struct Word: n uint
Word.key() uint: n
struct Item: sort Word
Item.read() uint: sort.key()
value() uint: 42
Item.value() uint: 23
Item.apply() uint:
 f=value
 f()+value()
pair() (str,uint): ("abc",1)
prior():
 sort,_=pair()
 sort.len
struct Call: len fn() uint
read(c Call):
 f=c.len
 _=f()
 f
""", encoding="utf-8")
    run("check", "--no-cache", "qualified.qq")
    for style in ("python", "js", "go"):
        output = run("view", "--style", style, "qualified.qq")
        parse(style, output)
        owner = "this" if style == "js" else "self"
        op = ":=" if style == "go" else "="
        lines = {line.strip() for line in projected(output).splitlines()}
        receivers = {"return qq_Box_len[uint](&b, 1)", "return qq_Box_len[uint](b, 2)",
                     "return qq_Box_len[uint](qq_receiver0_(box()), qq_receiver0)",
                     "return qq_Box_len[uint](&items(b)[0], 4)",
                     "return qq_Box_len[uint](qq_receiver0_(id[Box](b)), 5)",
                     "return qq_Wrap_take[bool](qq_receiver0_(wrap[uint](6)), true)",
                     "func qq_receiver0_[T any](value T) *T { return &value }"}
        if style == "go" and not receivers <= lines:
            raise AssertionError(output)
        if style == "go" and not {"func prior() uint {", "func read(c Call) func() uint {", "func (self *Box) local(ok bool) uint {"} <= lines:
            raise AssertionError(output)
        decl = "const " if style == "js" else ""
        for expr in (f"{decl}f {op} value", f"{decl}size {op} sort.len", f"return {owner}.sort.key()",
                     f"return sort.key() + sort.len() + saved() + {owner}.sort()", f"return f() + {owner}.value()",
                     "return consume(sort.len)", "return sort.len"):
            if expr not in lines:
                raise AssertionError((style, expr, output))

    # A wildcard can supply a collection even when a module has the same alias.
    (root / "values.qq").write_text('const sort="café"\n', encoding="utf-8")
    (root / "wild.qq").write_text("""import tools as sort
import values.*
struct Box: n uint
Box.sort() uint: n
Box.size() uint: sort.len
""", encoding="utf-8")
    run("check", "--no-cache", "wild.qq")
    for style, length in (("python", "qq.byte_len(sort)"), ("js", "qq.byteLength(sort)"), ("go", "uint(len(sort))")):
        output = run("view", "--style", style, "wild.qq")
        if f"return {length}" not in projected(output):
            raise AssertionError(output)

    # The two calls have the same checked result type. Only one has multiple Go results.
    (root / "choices.qq").write_text("""pair(n uint) (uint,uint): (n,n+1)
keep<T>(x T) T: x
apply(f Fn(uint) uint,n uint) uint: f(n)
copy(n uint) uint: n
""", encoding="utf-8")
    (root / "results.qq").write_text(r"""import choices; forward(n uint) uint: choices.apply(|x| choices.copy(x),n)
lookup(n uint) (uint,uint)!empty:
 if n==0: fail empty
 choices.pair(n)
first(n uint) uint: choices.pair(n).0
last(n uint) uint!empty: (lookup(n)?).1
kept(x (uint,uint)) uint: choices.keep(x).1
unknown<T>(x T) uint: x.0
read<T>(f fn(uint) T,n uint) uint: f(n).1
second(n uint) uint: read(choices.pair,n)
plain(n uint) uint: (choices.pair(n)?).0
maybe(n uint) ?uint: if n==0: none as ?uint else: n as ?uint
present(cast uint) bool: (cast as ?uint)!=none
struct Pair: x uint
Pair.get() (uint,uint): (x,1)
struct Box<T>: x T
Box<T>.get() T: x
pick<T>(x T) uint: x.get().0
both(a Pair,b Box<(uint,uint)>) uint: pick(a)+pick(b)
struct Maybe: n uint
Maybe.get() ?(uint,uint): (n,n)
tried<T>(x T) ?uint: (x.get()?).0
select(a Pair,b Maybe) ?uint: tried(a)?+tried(b)?
pub import std/str: starts_with,ends_with
marked(s str) bool: starts_with(s,"\xef\xbb\xbf")&&ends_with(s,"!")
show(n uint) Buf uses alloc: f"\xef\xbb\xbf{n}%"
""", encoding="utf-8")
    run("check", "--no-cache", "results.qq")
    for style in ("python", "js", "go"):
        output = run("view", "--style", style, "results.qq")
        parse(style, output)
        if "qq | unknown<T>" not in output:
            raise AssertionError(output)
        if style == "go":
            required = ("tuple(choices.pair(n)).First", "propagate(lookup(n)).Second", "choices.keep(x).Second",
                        "return f(n).Second", "qq | pick<T>", "qq | tried<T>", "qq | forward(n uint)",
                        "qq | pub import std/str: starts_with,ends_with", r"\ufeff")
            if output.count("tuple(choices.pair(n)).First") != 2 or "qq | import choices" in output:
                raise AssertionError(output)
            if "\ufeff" in output or "tuple(choices.keep(x))" in output:
                raise AssertionError(output)
        else:
            required = ("choices.pair(n)[0]", "lookup(n)[1]", "choices.keep(x)[1]", "x.get()[0]", "f(n)[1]")
        if style == "python":
            required += ("cast(uint | None, None)", "cast(uint | None, n)", "qq.cast(uint | None, cast) is not None")
        if any(piece not in output for piece in required):
            raise AssertionError(output)


def check(qq, root):
    def run(*args):
        result = subprocess.run([qq, *args], cwd=root, capture_output=True, text=True, timeout=30)
        if result.returncode or result.stderr:
            raise AssertionError(result)
        return result.stdout

    check_results(run, root)
    path = root / "sort.qq"
    path.write_text(SOURCE, encoding="utf-8")
    run("check", "--no-cache", path.name)
    for style in ("python", "js", "go"):
        output = run("view", "--style", style, path.name)
        parse(style, output)
        output = projected(output)
        if r'"a\x00b"' not in output:
            raise AssertionError(output)
        # A zero byte followed by a digit must not become an octal escape.
        if style != "go" and r'"case\x001"' not in output:
            raise AssertionError(output)

        def borrowed(name, suffix):
            return (name if style == "go" else f"deref({name})") + suffix

        expected = ("a.First", "a.V3", "b.Second") if style == "go" else ("deref(a)[0]", "deref(a)[2]", "deref(b)[1]")
        if style == "go":
            if "func(f /* readonly */ *func(uint) uint) bool" not in output:
                raise AssertionError(output)
            if "earlier /* readonly */ *uint" not in output or "later /* readonly */ *uint) int" not in output:
                raise AssertionError(output)
            key = "sort_by_key(func(a /* readonly */ *Tuple[uint, uint]) byte {"
            if output.count(key) != 2 or output.count("return key(a.First)") != 2:
                raise AssertionError(output)
        nested = borrowed("m", ".Second.First" if style == "go" else "[1][0]")
        loop = ("pair.Second.First", "value.First") if style == "go" else ("pair[1][0]", "value[0]")
        first, second = (".First", ".Second") if style == "go" else ("[0]", "[1]")
        predicates = (borrowed("h", first), borrowed("i", second), borrowed("j", first), borrowed("k", second), "p" + first)
        # A checked implicit receiver supplies the borrowed parameter as well as its width.
        if style == "go":
            implicit = ("seen.First", "taken.Second", "wide.V2.First", "wide.V3", "kept.Second")
        else:
            implicit = ("deref(seen)[0]", "deref(taken)[1]", "deref(wide)[1][0]", "deref(wide)[2]", "deref(kept)[1]")
        copied = (borrowed("entry", second + second), "val" + first, borrowed("spelled", second), borrowed("named", second + first))
        local = ("inline" + second, "block" + first, "method" + second, "generic" + first, "capture" + first)
        calls = ("infield" + first, "alias" + first, "param" + first, borrowed("wrapped", second), "elem" + first,
                 "captured" + first, "replaced" + second, "assigned" + first, "output" + second,
                 "explicit" + first, "field" + second, "held" + second, "stored" + first)
        if any(field not in output for field in (*expected, *loop, *predicates, *implicit, *copied, *local, *calls, nested, borrowed("a", "._0"))):
            raise AssertionError(output)

    # The editor can preview a move closure before its receiver accepts OwnedFn.
    path.write_text("""editing(xs *Vec<(uint,uint)>) uses alloc:
 _=xs.any(move |owned| { owned.1>0 })
 xs.sort_by(move |first,second| { if first.1<second.0: -1 else: 0 })
""", encoding="utf-8")
    for style in ("python", "js", "go"):
        output = run("view", "--style", style, path.name)
        parse(style, output)
        output = projected(output)
        first, second = (".First", ".Second") if style == "go" else ("[0]", "[1]")
        if output.count("move(") < 2 or any(item not in output for item in (
            "owned" + second, "first" + second, "second" + first,
        )):
            raise AssertionError(output)

    for module in ("reports", "stacks"):
        source = ROOT / "bench/apps" / module / (module + ".qq")
        for style in ("python", "js", "go"):
            output = run("view", "--style", style, source)
            parse(style, output)
            output = projected(output)
            if ("a.First" if style == "go" else "deref(a)[0]") not in output:
                raise AssertionError(output)

    path.write_text("import std/async.*\nnext_step() Step: ready()\n", encoding="utf-8")
    run("check", "--no-cache", path.name)
    output = run("view", path.name)
    ast.parse(output)
    if "# qq | import std/async.*" not in output or "def next_step(" not in output:
        raise AssertionError(output)

    # Implicit module names may resolve to siblings with different callback types.
    (root / "vec.qq").write_text("""struct Vec<T>: count uint
new<T>() Vec<T>: Vec<T>{count=1}
Vec<T>.sort_by_key(f Fn(const *read.Row) uint): _=count
Vec<T>.any(f Fn(const *read.Row) bool) bool: false
""", encoding="utf-8")
    (root / "map.qq").write_text("""struct StrMap: count uint
StrMap.entries() Rows: Rows{n=count}
struct Map<K,V>: n uint
Map<K,V>.clone() Map<K,V>: Map<K,V>{n=n}
Map<K,V>.into_entries() Rows: Rows{n=n}
struct Rows: n uint
Rows.retain(f Fn(const *read.Row) bool): _=n
""", encoding="utf-8")
    (root / "other.qq").write_text("""struct Box<T>: row read.Row
Box<T>.run(f Fn(read.Row) uint) uint: f(row)
""", encoding="utf-8")
    (root / "read.qq").write_text("""struct Part: _0 uint
struct Row: _0 uint,_1 Part
struct Box<T>: n T
Box<T>.run(f Fn((uint,uint)) uint) uint: f((1,2))
call(h other.Box<uint>) uint: h.run(|foreign| foreign._0)
check(rows *vec.Vec<(uint,uint)>,m *map.StrMap,source *map.Map<str,(uint,uint)>):
 rows.sort_by_key(|item| item._0)
 _=rows.any(|value| value._0==0)
 xs=vec.new<(uint,uint)>()
 _=xs.any(|real| real._0>0)
 items=m.entries()
 items.retain(|row| row._0==0)
 copy=source.clone()
 nested=copy.into_entries()
 nested.retain(|child| child._1._0==0)
""", encoding="utf-8")
    run("check", "--no-cache", "read.qq")
    for style in ("python", "js", "go"):
        output = run("view", "--style", style, "read.qq")
        parse(style, output)
        output = projected(output)
        if any(name + "._0" not in output for name in ("item", "value", "row", "foreign", "real")):
            raise AssertionError(output)
        if "child._1._0" not in output or "readonly */ *Tuple" in output:
            raise AssertionError(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    with TemporaryDirectory(prefix="qq-view-") as tmp:
        check(parser.parse_args().qq.resolve(), Path(tmp))
    print("View projects tuple keys in vector callbacks and keeps keyword wildcards readable")


if __name__ == "__main__":
    main()
