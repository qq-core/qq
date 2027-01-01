"""Check reference order, signatures, costs and specializations in qq serve."""
import json
import os
import subprocess

if __package__:
    from .query_client import ROOT, require, same, session
else:
    from query_client import ROOT, require, same, session


def check_complete(qq, cwd):
    main = cwd / "main.qq"
    prefix = "struct Row: count,cost,code,flag uint\ninspect(x Row) uint:\n"
    main.write_text(prefix + " x.count\n", encoding="utf-8")
    key = "complete main.qq:3:4"
    # Project resolution can fail before the completion page is built.
    manifest = cwd / "qq.toml"
    with session(qq, cwd, raw=True) as query:
        error = query(key)
        require(not json.loads(error)["ok"], error)
        small = query(f"{key} -b 40")
        require(len(small) <= 40 and json.loads(small) == {"ok": False, "min": len(error)}, small)
        require(query(f"{key} --bytes {len(error) - 1}") == small, small)
        require(query(f"{key} -b {len(error)}") == error, error)
        usage = query("complete malformed")
        for request in ("complete malformed -b 40", "complete main.qq:1: --bytes 40",
                        f"{key} --after -b 40", f"{key} -b 300 --bytes 40"):
            reply = query(request)
            require(len(reply) <= 40 and json.loads(reply) == {"ok": False, "min": len(usage)}, (request, reply))
        require(query(f"complete malformed -b {len(usage)}") == usage, usage)
        spaced = "complete notes -b 40 today.qq:1:1 --bad"
        for flags in ("", " --bytes 300"):
            require(query(spaced + flags) == usage, spaced)
        for payload in ("complete " + "x" * 4096, " " * 4096 + "complete malformed"):
            over = query(payload + " -b 40")
            require(len(over) <= 40 and "4096" in json.loads(over)["err"], over)
        manifest.write_text('entry="main.qq"\n', encoding="utf-8")
        require(json.loads(query(key))["ok"], error)
    manifest.unlink()
    with session(qq, cwd, main.name, raw=True) as query:
        raw = query(key)
        full = json.loads(raw)
        require(full["ok"] and {r["label"] for r in full["out"]} == {"count", "cost", "code", "flag"}, raw)
        require(all(r["kind"] == 5 for r in full["out"]), full)
        narrow = json.loads(query("complete ./main.qq:3:6"))
        require({r["label"] for r in narrow["out"]} == {"count", "cost", "code"}, narrow)
        require(query(f"{key} --bytes {len(raw)}") == raw, raw)
        small = query(f"{key} -b 40")
        minimum = json.loads(small)["min"]
        require(len(small) <= 40 < minimum, small)
        require(query(f"{key} -b {minimum - 1}") == small, small)
        part = query(f"{key} -b {minimum}")
        require(len(part) == minimum and json.loads(part)["next"] == 1, part)
        rows = []
        while True:
            page = json.loads(part)
            rows.extend(page["out"])
            if "next" not in page:
                break
            require(page["out"] and page["next"] == len(rows), page)
            part = query(f"{key} --after {len(rows)} --bytes 85")
            require(len(part) <= 85, part)
        require(rows == full["out"], rows)
        for bad in ("--after 7", "-b 0", "-b 40 --bytes 50", "--after 1 --after 0", "-b -1"):
            require(not json.loads(query(f"{key} {bad}"))["ok"], bad)
        require(query("c") == query("c", fresh=True), key)
        main.write_text(prefix.replace("cost", "cash") + " x.\n", encoding="utf-8")
        partial = json.loads(query(key))
        require({r["label"] for r in partial["out"]} == {"count", "cash", "code", "flag"}, partial)
        require(query("c") == query("c", fresh=True), key)
        require(main.read_text(encoding="utf-8").endswith(" x.\n"), main)
        main.write_text(prefix + " x.code\n", encoding="utf-8")
        require(query(key) == raw, raw)

    # A partial second root still needs the first root to resolve its receiver.
    sub = cwd / "nested files"
    sub.mkdir()
    other = sub / "other.qq"
    other.write_text("struct Row: token,value uint\n", encoding="utf-8")
    main.write_text("probe(x other.Row) uint: x.\n", encoding="utf-8")
    with session(qq, cwd, other.relative_to(cwd), main.name, raw=True) as query:
        labels = {"token", "value"}
        require(json.loads(query("complete nested files/other.qq:1:8 -b 256")).get("out") is not None, other)
        for path in (main.name, main.resolve()):
            got = json.loads(query(f"complete {path}:1:28"))
            require(got["ok"] and {r["label"] for r in got["out"]} == labels, got)
        other.write_text("struct Row: width,value uint\n", encoding="utf-8")
        got = json.loads(query("complete main.qq:1:28"))
        require({r["label"] for r in got["out"]} == {"width", "value"}, got)


def check_ref_order(qq, cwd):
    # Reverse input order and two calls per line exercise path ranking and deduplication.
    (cwd / "items.qq").write_text("struct Item: n uint\nItem.value() uint: n\n")
    for stem in ("zeta", "alpha"):
        body = "".join(f"f{i}(x items.Item) uint: x.value()+x.value()\n" for i in range(18))
        (cwd / f"{stem}.qq").write_text("import items\n" + body)
    with session(qq, cwd, "zeta.qq", "alpha.qq") as query:
        text = same(query, "c", "x items.Item.value")["out"]
        refs = text.split("// refs (36)\n")[1].splitlines()
        assert [r.split(" ")[0] for r in refs[:-1]] == [
            f"{stem}.qq:{i+2}" for stem in ("alpha", "zeta") for i in range(18)
        ][:25]
        assert refs[-1] == "... +11 more"
    # Imports are visited first even when they appear after the declarations.
    (cwd / "late.qq").write_text("id(x Item) Item: x\nother(\n x Item, y Item\n) Item: y\nimport items: Item\n")
    with session(qq, cwd, "late.qq") as query:
        same(query, "c", "x items.Item")
        hits = same(query, "refs Item")["out"]
        assert [(h["line"], h["col"]) for h in hits] == [(1, 1), (2, 1), (3, 2), (5, 15)]

    # Two receivers on one line can refer to names on different lines.
    with session(qq, cwd, "calls.qq") as query:
        for name, label in (("read", "é🙂"), ("give", "😀漢"), ("read", "π😀漢")):
            (cwd / "peer.qq").write_bytes(f"{name}() uint: 7\r\n".encode())
            prefix = f'main() {{ _="{label}"; _=p.'
            line, tail = f"{prefix}{name}(); _=(p.", f"  {name}()) }}"
            (cwd / "calls.qq").write_bytes(f"import peer as p\r\n{line}\r\n{tail}\r\n".encode())
            assert same(query, "c")["ok"]
            rows = same(query, f"refs peer.{name}")["out"]
            assert [(r["line"], r["col"], r["src"]) for r in rows] == [
                (2, len(prefix.encode()) + 1, line), (3, 3, tail.strip())], rows
            assert same(query, f"refs peer.{name} --count")["out"] == 2
        (cwd / "calls.qq").write_text("enum Mood: Hot, Cold\npick() Mood: .Hot\n")
        hit, = same(query, "refs Mood.Hot")["out"]
        assert (hit["line"], hit["col"]) == (2, 15), hit

    # Receiver hints must follow local scope in fresh and cached queries.
    entry = cwd / "scope.qq"
    (cwd / "library.qq").write_text("read() uint: 9\n")
    (cwd / "factory.qq").write_text("struct A: n uint\nA.read() uint: n\nA.close(): _=0\n"
                                    "new() A: A{3}\npool_new() A: A{4}\n")
    (cwd / "choice.qq").write_text("pick<X>(n X) X: n\n")
    types = "struct A: n uint\nA.read() uint: n\nstruct B: n uint\nB.read() uint: n\n"
    with session(qq, cwd, entry.name) as query:
        def check_refs(text, expected, ok=True):
            entry.write_text(text)
            assert same(query, "c")["ok"] == ok
            for name, lines in expected.items():
                rows = same(query, "refs " + name)["out"]
                actual = [r["line"] for r in rows if r["file"] == entry.name]
                assert actual == lines, (name, actual, lines)

        # A default refers to declarations in its module, never to generated call arguments.
        (cwd / "limits.qq").write_text("const LIMIT=8\nstruct Header: n word\n")
        check_refs("import limits as cfg\nvalue(cfg uint,n uint=cfg.LIMIT) uint: n+cfg\n"
                   "run() uint: value(1)+value(2)\n", {"limits.LIMIT": [2]})
        check_refs("import limits.*\nstruct T: LIMIT uint\nT.read(n uint=LIMIT) uint: n\n"
                   "width<Header>(n uint=Header.size) uint: n\n",
                   {"limits.LIMIT": [3], "T.LIMIT": [], "limits.Header": []})
        check_refs("import limits: LIMIT\nconst LIMIT=9\nread(n uint=LIMIT) uint: n\n",
                   {"limits.LIMIT": [1], "scope.LIMIT": [3]})

        # The RHS sees the old field, the block sees the new local.
        body = types + """struct T: item A, n uint
T.pick(n uint) uint:
 if n>0:
  BIND
  _=item.read()
 n+item.read()
T.forward() uint: pick(3)
"""
        for bind in ("n,item=(item.read(),B{n})", "n,item:=(item.read(),B{n})", "n=item.read(); item B=B{n}"):
            check_refs(body.replace("BIND", bind), {"A.read": [8, 10], "B.read": [9], "T.item": [8, 10],
                                                   "T.pick": [11], "T.n": []})
            text = same(query, "x T.pick")["out"]
            assert "A.read() uint" in text and "B.read() uint" in text
        for op in ("=", ":="):
            check_refs(types + f"struct T: a A, b B\nT.swap() uint:\n a,b{op}(b,a)\n x=a.read()\n x+b.read()\n",
                       {"T.a": [7], "T.b": [7], "B.read": [8], "A.read": [9]})
        check_refs(body.replace("BIND", "n,item=pair(item.read())") +
                   "pair(n uint) (uint,B): (n,B{n})\nbad() uint: false\n", {"B.read": [9]}, ok=False)
        assert "B.read() uint" in same(query, "x T.pick")["out"]
        check_refs(body.replace("BIND", "n,item=pair(item)") +
                   "pair<B>(v B) (uint,B): (1,v)\npick<X>(n X) X: n\n"
                   "copy<B>(v B) uint { local=v; local.read() }\nmain() uint: copy(A{1})\n"
                   "enum Mood: Hot, Cold\nMood.flip() Mood: .Cold\nstruct F: pick uint\nF.get() uint: pick(3)\n",
                   {"A.read": [9, 10, 14], "Mood.Cold": [17], "scope.pick": [11, 19], "T.pick": [], "F.pick": []})
        assert "B.read() uint" not in same(query, "x T.pick")["out"]
        for owner in ("T.forward", "F.get"):
            assert "pick<X>(" in same(query, "x " + owner)["out"]
        # A closure captures named locals, never an implicit receiver field.
        check_refs("import library as r\nstruct A: n uint\nA.read() uint: n\nstruct T: r A\n"
                   "invoke(cb Fn() uint) uint: cb()\nT.outer() uint:\n first=r.read()\n first+invoke(|| r.read())\n"
                   "T.capture(r A) uint: invoke(|| r.read())\npick() uint: 2\nT.pick() uint: 1\n"
                   "T.nested() uint: invoke(|| pick())\nmut count uint=1\n"
                   "run() uint uses state:\n count=2\n pick=|| 1\n count+pick()\n",
                   {"A.read": [7, 9], "library.read": [8], "T.r": [7],
                    "T.pick": [], "scope.pick": [12], "scope.count": [15, 17]})
        text = same(query, "x T.outer")["out"]
        assert "A.read() uint" in text and "library.read() uint" in text
        assert "T.pick() uint" not in same(query, "x T.nested")["out"]
        for bind in ("out=vec.new()", "use out=vec.new()", "temp=vec.new(); out=temp",
                     "temp=vec.new(); out,_=(temp,0)"):
            check_refs("import factory as vec\nimport choice: pick\nstruct T: n uint\nT.pick(n uint) uint: n+1\n"
                       "T.work() uint { " + bind + "; pick(out.read()) }\n",
                       {"factory.A.read": [5], "choice.pick": [2, 5], "T.pick": []})
            assert "choice.pick<X>(" in same(query, "x T.work")["out"]
        check_refs("import factory: pool_new\nwork() uint { a=pool_new(); a.read() }\n",
                   {"factory.A.read": [2], "factory.pool_new": [1, 2]})
        check_refs("import choice: pick\nstruct F: pick fn(uint) uint\n"
                   "F.run() uint: pick(1)\nF.direct() uint: choice.pick<uint>(1)\nstruct G: n uint\n"
                   "G.pick<X>(x X) uint: 4\nG.run() uint: pick(3)\nG.direct() uint: pick<uint>(3)\n",
                   {"F.pick": [3], "G.pick": [8], "choice.pick": [1, 4, 7]})
        assert "choice.pick<X>(" not in same(query, "x F.run")["out"]
        assert "G.pick<X>(" in same(query, "x G.direct")["out"]
        check_refs("import library\nrun() uses alloc:\n use library=vec.new<uint>()\n library.push(1)\n",
                   {"Vec.push": [4], "Buf.push": [], "library.push": []})
        assert "vec.Vec<T>.push(" in same(query, "x run")["out"]

def check_sigs(qq, cwd):
    dep = cwd / "helper.qq"
    dep.write_text("import std/str\nenum Event: Moved(int)\n"
                   "progress() uses alloc:\n marks=str.buf_new()\n"
                   ' move |n uint| { marks.push("."); marks.len+n }\n')
    literal = r'"café 東京😀: \"quoted\"\\line\n\t"'
    (cwd / "main.qq").write_text("""import helper
struct Box<T>: val T
boxed<T>(val T) Box<T>: Box<T>{val}
wrapped() uses alloc: boxed(helper.progress())
enum Tag<T>: Some(T), End
enum Event: Stop, Moved(x, y uint), Label(str)
enum Switch: Off, On
enum Empty {}
enum _Hidden: Secret(str)
Box.value() T: val
Tag<T>.present() bool: match self { Tag.Some(_): true, Tag.End: false }
echo(x Tag<Box<byte>>) Tag<Box<byte>>: x
Box<X>.other<U>(x U) U: x
note() str: r"first
// final"
label() str.Buf uses alloc: f"one={
1
}"
""" + f"const NOTE={literal}\n")
    symbol = subprocess.check_output([qq, "sym", "NOTE", "--json", "main.qq"], cwd=cwd, timeout=10)
    assert json.loads(symbol)["src"] == f"const NOTE={literal}\n"
    with session(qq, cwd, "main.qq") as query:
        assert 'r"first\n// final"' in same(query, "x note")["out"]
        progress = full_ownership(query, "helper.progress", "progress() uses alloc")
        assert progress["return_owning"] and progress["return_type"] == "<closure(n) uint uses alloc>"
        wrapped = full_ownership(query, "wrapped", "wrapped() uses alloc")
        assert wrapped["return_owning"] and wrapped["return_type"] == f"Box<{progress['return_type']}>"
        assert 'f"one={\n1\n}"' in same(query, "x label")["out"]
    for flags in (["--no-deps"], [], ["--layout"]):
        raw = subprocess.check_output([qq, "sigs", "--json", *flags, "main.qq"], cwd=cwd, timeout=10,
                                      env=dict(os.environ, QQ_STD=str(ROOT / "std")))
        mods = {m["name"]: m for m in json.loads(raw)["modules"]}
        mod = mods["main"]
        assert mod["consts"][0]["val"] == literal
        enums = {e["name"]: e for e in mod["enums"]}
        assert mod["structs"][0]["type_params"] == enums["Tag"]["type_params"] == ["T"]
        assert enums["Tag"]["payloads"] == [{"name": "Some", "fields": [{"name": "_0", "ty": "T"}]}]
        assert enums["Event"]["variants"] == ["Stop", "Moved", "Label"]
        assert enums["Event"]["payloads"] == [
            {"name": "Moved", "fields": [{"name": "x", "ty": "uint"}, {"name": "y", "ty": "uint"}]},
            {"name": "Label", "fields": [{"name": "_0", "ty": "str"}]},
        ]
        assert "payloads" not in enums["Switch"] and "payloads" not in enums["Empty"]
        fns = {f["name"]: f for f in mod["fns"]}
        if "--no-deps" not in flags:
            assert "_Hidden" not in enums
            assert mods["helper"]["enums"][0]["payloads"] == [
                {"name": "Moved", "fields": [{"name": "_0", "ty": "int"}]}]
            assert fns["wrapped"]["ret"] == wrapped["return_type"]
        assert fns["Box.value"]["type_params"] == fns["Tag.present"]["type_params"] == ["T"]
        assert fns["Box.other"]["type_params"] == ["X", "U"]
        assert fns["echo"]["params"][0]["ty"] == fns["echo"]["ret"] == "Tag<Box<byte>>"

def full_ownership(query, name, sig):
    # The full view and the original short reply have separate cache entries.
    command = ("ownership", name)
    full = same(query, (*command, "--full"))
    brief = same(query, command)
    row, = same(query, ("cost", "--fn", name))["functions"]
    assert row.pop("kind") == "fn"
    assert full == {**brief, **row, "sig": sig}, full
    assert query((*command, "--full")) == full and query(command) == brief
    return full

def check_cost(qq, cwd):
    main, helper = cwd / "main.qq", cwd / "helper.qq"
    header = ("import helper as h\npeek() uint: h.Box{7}.peek()\n"
              "id<T>(x T) T: x\nunused<T>(x T) T: x\n")
    main.write_text(header + "main() { assert(id<uint>(id<byte>(4) as uint)==4); assert(peek()==7) }\n")
    with session(qq, cwd, main.name) as query:
        for expr in ("n", "n/2", "oops()", "pad byte[64]; n + (pad[0] as uint)"):
            helper.write_text(f"struct Box: n uint\nBox.peek() uint {{ {expr} }}\n")
            cmd = "cost --fn helper.Box.peek"
            result = same(query, cmd, "cost", cmd)
            if expr == "oops()":
                assert result["errors"]
                continue
            assert result["ok"], result
            row, = result["functions"]
            assert row["name"] == "helper.Box.peek"
            full_ownership(query, "helper.Box.peek", "Box.peek() uint")
            assert row["inferred_effects"] == (["div"] if expr == "n/2" else [])
            if expr == "n":
                frame = row["frame_est_bytes"]
            elif expr.startswith("pad"):
                assert row["frame_est_bytes"] > frame
            costs = query("cost")["functions"]
            assert row not in costs
            # A body-only effect change must reach the unchanged caller, including its revert.
            caller = next(r for r in costs if r["name"] == "main.peek")
            assert caller["inferred_effects"] == row["inferred_effects"]
            ids = [r for r in costs if r["name"].startswith("main.id<")]
            assert len(ids) == 2 and same(query, "cost --fn id")["functions"] == ids
        assert same(query, "cost --fn unused")["functions"] == []
        assert "ambiguous" in same(query, "cost --fn peek")["err"]
        assert same(query, "cost --fn missing")["query"] == "missing"
        # Inferring the outer call specializes the inner one first. Deleting both empties the report.
        for body, count in (("{ assert(id(id<byte>(4) as uint)==4); assert(peek()==7) }", 2), ("{}", 0)):
            main.write_text(header + "main() " + body + "\n")
            assert len(same(query, "cost --fn id")["functions"]) == count
        # A void callback can settle on the first pass or after the generic caller.
        for work in (": ping()", "{ ping(); return }"):
            main.write_text(header + "ping() {}\nwork() " + work + "\nmain() { _=id(work); _=id(1) }\n")
            assert len(same(query, "cost --fn id")["functions"]) == 2
        # A generic close method created during cleanup needs a queryable ownership row.
        cleanup = (header + "struct Cleanup<T>: item T\nCleanup<T>.close(): _=item\n"
                   "main(): g=Cleanup<uint>{1}\n")
        main.write_text(cleanup)
        assert same(query, "cost --fn main.Cleanup<uint>.close")["ok"]
        assert same(query, "ownership main.Cleanup<uint>.close --full")["ok"]
        # Cloned lambdas must track edits at their source locations, including nested clones.
        wrapped = (header + "apply(f Fn() uint) uint: f()\nwrap<T>(x T) uint:\n"
                   " a=apply(|| 1)\n b=apply(|| apply(|| 2))\n a+b\n"
                   "main() { _=wrap(1); _=wrap(true) }\n")
        for code in (wrapped, "\n"+wrapped, wrapped.replace("||", "  ||"), wrapped):
            main.write_text(code)
            assert same(query, "cost", "c")["ok"]
        for bad in ("cost --fn", "cost --fn peek extra", "cost peek"):
            assert not query(bad)["ok"], bad
    hint = subprocess.check_output([qq, "cost", "--fn", "unused", main.name], cwd=cwd, timeout=10,
                                   env=dict(os.environ, QQ_STD=str(ROOT / "std")))
    assert b"no checked specializations for unused" in hint and b"caller" in hint, hint

def check_specializations(qq, cwd):
    main, helper = cwd / "main.qq", cwd / "helper.qq"
    box = "struct Box<T>: t T\nBox.get() T: t\n"
    helper.write_text(box + "struct Other: n uint\n")
    source = """import helper as h
struct Item: n uint
Item.close(): n=0
id<T>(x T) T: x
main():
 item=id(Item{1})
 box=h.Box<uint>{2}
 assert(id(box.get())==2)
 pair=id((1,true))
 assert(id("qq")=="qq")
"""
    main.write_text(source)
    with session(qq, cwd, main.name) as query:
        owner = "main.id<Item>"
        row = full_ownership(query, owner, "id<T>(x T) T")
        assert row["return_type"] == "Item" and row["return_owning"] and row["takes_ownership"] == ["x"]
        assert full_ownership(query, "main.id<str>", "id<T>(x T) T")["return_from"] == ["x"]
        scalar = full_ownership(query, "main.id<uint>", "id<T>(x T) T")
        assert scalar["return_type"] == "uint" and not scalar["return_owning"] and "takes_ownership" not in scalar
        getter = full_ownership(query, "h.Box<uint>.get", "Box.get() T")
        assert getter["name"] == "helper.Box<uint>.get"
        assert query(("ownership", getter["name"], "--full")) == getter
        pair = "main.id<(uint, bool)>"
        assert full_ownership(query, pair, row["sig"])["name"] == pair
        for cmd in ("ownership", "cost --fn"):
            for bad in ("main.id<bool>", "id<uint>", "main.id<uint"):
                assert same(query, f"{cmd} {bad}")["query"] == bad
            assert not query(f"{cmd} {pair} extra")["ok"]
        # Renaming an imported type can change the spelling of existing labels.
        helper.write_text(box + "struct Item: n uint\n")
        main.write_text(source + " other=id(h.Item{1})\n nested=id(h.Box<h.Item>{h.Item{2}})\n")
        for cmd in ("ownership", "cost --fn"):
            assert same(query, f"{cmd} {owner}")["query"] == owner
        names = {r["name"] for r in query("cost --fn id")["functions"]}
        assert {"main.id<main.Item>", "main.id<helper.Item>", "main.id<Box<helper.Item>>"} <= names
        assert full_ownership(query, "main.id<main.Item>", row["sig"]) == {**row, "name": "main.id<main.Item>"}
        for name in ("main.id<helper.Item>", "main.id<Box<helper.Item>>"):
            other = full_ownership(query, name, row["sig"])
            assert not other["return_owning"] and "takes_ownership" not in other
        main.write_text(source)
        helper.write_text(box + "struct Other: n uint\n")
        assert full_ownership(query, owner, row["sig"]) == row
