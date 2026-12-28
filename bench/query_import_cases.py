"""Exercise changes to imports, packages and project roots in qq serve."""
import json
import os
import subprocess

if __package__:
    from .query_client import same, session
else:
    from query_client import same, session


def check_import_targets(qq, cwd):
    sdk = cwd / "libqq"
    sdk.mkdir()
    (cwd / "amount.qq").write_text("local() uint: 10\n")
    (sdk / "amount.qq").write_text("remote() uint: 42\n")
    entry = cwd / "main.qq"
    imports = ["import amount as a", 'import "std/amount.qq" as b']
    with session(qq, cwd, "main.qq", std=sdk) as query:
        for order in [imports, imports[::-1], imports]:
            entry.write_text("\n".join(order) + "\nmain(): assert(a.local()+b.remote()==52)\n")
            assert same(query, "c")["ok"]
            hints = same(query, "x main")["out"]
            assert ".local() uint" in hints and ".remote() uint" in hints, hints
            result = subprocess.check_output([qq, "map", "--json", "main.qq"], cwd=cwd,
                                             env=dict(os.environ, QQ_STD=str(sdk)), timeout=10)
            mods = json.loads(result)["mods"]
            assert set(mods[0]["e"]) == {m["m"] for m in mods[1:]} and len(mods[0]["e"]) == 2
            for mod in mods[1:]:
                assert mod["m"].isidentifier()
                name = mod["m"] + "." + mod["fn"][0]["n"]
                hits = same(query, "refs " + name)["out"]
                assert [(h["file"], h["line"], h["in"]) for h in hits] == [("main.qq", 3, "main")]
                assert same(query, "refs " + name + " --count")["out"] == 1
                assert same(query, "impact " + name + " --count")["out"] == 1

        # A wildcard cannot bind an inaccessible SDK helper ahead of a public peer.
        (sdk / "prices.qq").write_text("pkg local() uint: 3\n")
        entry.write_text("import std/prices.*\nimport amount.*\nmain() uint: local()\n")
        assert same(query, "c")["ok"]
        assert same(query, "refs prices.local")["out"] == []
        assert same(query, "refs amount.local --count")["out"] == 1
        hints = same(query, "x main")["out"]
        assert "amount.local()" in hints and "prices.local()" not in hints, hints

        # A cached caller must re-resolve both the imported bound and the call under .len.
        entry.write_text("import shape.*\nread(a byte[Header.size]) uint: a.len\n"
                         "main():\n n=read(make())\n assert(n==make().len)\n")
        for ty in ("word", "half", "word"):
            (cwd / "shape.qq").write_text(f"struct Header: n {ty}\nmake() byte[4] {{ data byte[4]; data }}\n")
            assert same(query, "c")["ok"] == (ty == "word")
            if ty == "word":
                assert same(query, "refs shape.make --count")["out"] == 2
                assert same(query, "refs shape.Header --count")["out"] == 1

        # Qualified references follow the bound's namespace and local type parameters.
        (cwd / "shape.qq").write_text('struct Header: n word\nconst LABEL="abc"\nconst LENGTH=3\n')
        bounds = "head(a byte[Header.size],b byte[LABEL.len],c byte[LENGTH]) uint: a.len+b.len+c.len\n"
        shadow = 'struct Header: n byte\nconst LABEL="ok"\nconst LENGTH=2\n'
        for local in ("", shadow, "const Header=1\nstruct LABEL: n word\nstruct LENGTH: n byte\n"):
            entry.write_text("import shape.*\n" + local + bounds +
                             "read<Header>() uint { a byte[Header.align]; a.len }\n")
            assert same(query, "c")["ok"]
            for name in ("Header", "LABEL", "LENGTH"):
                assert same(query, f"refs shape.{name} --count")["out"] == int(local != shadow)

        # The same bridge needs an implicit peer only when no earlier module supplied that name.
        (cwd / "bridge.qq").write_text("read() uint: amount.local()\n")
        (cwd / "otherroot.qq").write_text("local() uint: 1\n")
        for first in ("amount", "otherroot", "amount"):
            entry.write_text(f"import {first} as a\nimport bridge\nmain(): assert(a.local()+bridge.read()>0)\n")
            assert same(query, "c")["ok"]

        # Both import paths reach the same SDK file. Its peer is in the SDK, even under the project.
        (sdk / "sub").mkdir()
        (sdk / "sub/calc.qq").write_text("import amount: remote\nvalue() uint: remote()\n")
        for base in ("std", "libqq", "std"):
            entry.write_text(f"import {base}/sub/calc\nmain(): assert(calc.value()==42)\n")
            assert same(query, "c")["ok"]

        # Unchanged entry, disappearing dependency. A sibling of the same name must never take its place.
        folder = cwd / "other"
        folder.mkdir()
        dep = folder / "amount.qq"
        entry.write_text("import amount as a\nimport other/amount as b\nmain(): assert(a.local()+b.local()==52)\n")
        for present in (False, True, False, True):
            if present:
                dep.write_text("local() uint: 42\n")
            elif dep.exists():
                dep.unlink()
            result = same(query, "c")
            assert result["ok"] == present
            if present:
                assert same(query, "refs other_amount.local --count")["out"] == 1
            else:
                assert result["errors"][0]["code"] == "E108"

        # A new SDK spelling candidate changes the hint even when the import stays unresolved.
        entry.write_text("import std/amunt\nmain(): _=1\n")
        ambiguous = sdk / "amont.qq"
        for added, hint in ((False, "try 'std/amount'"), (True, "list modules with 'qq std'"),
                            (False, "try 'std/amount'")):
            if added:
                ambiguous.write_text("remote() uint: 7\n")
            else:
                ambiguous.unlink(missing_ok=True)
            result = same(query, "c", "c")
            assert not result["ok"] and result["errors"][0]["msg"] == f"unknown module 'std/amunt' ({hint})"

    # A literal CLI path takes precedence over an SDK fallback on each request.
    (cwd / "std").mkdir()
    for arg in ("std/amount", "std/amount.qq"):
        with session(qq, cwd, arg, std=sdk) as query:
            assert same(query, "c", "impact remote")["ok"]
            (cwd / arg).write_text("here() uint: 7\n")
            assert same(query, "c", "impact here")["ok"]
            (cwd / arg).unlink()
            assert same(query, "c", "impact remote")["ok"]

    indexed = cwd / "membership"
    indexed.mkdir()
    check_import_membership(qq, indexed)

def check_import_membership(qq, cwd):
    (cwd / "types.qq").write_text("struct Shared: n uint\n")
    calls, other, main = (cwd / name for name in ("calls.qq", "other.qq", "main.qq"))
    calls.write_text("Shared() uint: 7\n")
    other.write_text("unused() uint: 0\n")
    prefixes = ("import types.*\nimport calls.*\n", "import calls.*\nimport types.*\n")
    with session(qq, cwd, "main.qq") as query:
        # Separate namespaces can supply a type and a function with the same spelling.
        for prefix in prefixes:
            main.write_text(prefix + "main():\n x=Shared{1}\n assert(x.n+Shared()==8)\n")
            assert same(query, "c")["ok"]
            for command in ("refs types.Shared --count", "refs calls.Shared --count"):
                assert same(query, command)["out"] > 0
        main.write_text(prefixes[0] + "import other.*\nmain(): _=Shared{1}\n")
        for present in (True, False, True, False):
            other.write_text("struct Shared: n uint\n" if present else "unused() uint: 0\n")
            result = same(query, "c")
            assert result["ok"] != present, result
            if present:
                assert any(error["code"] == "E118" for error in result["errors"]), result
    sdk = cwd / "sdk"
    sdk.mkdir()
    (sdk / "hidden.qq").write_text("pkg struct Shared: n uint\npkg pick() uint: 9\n_private() uint: 1\n")
    calls.write_text("pick() uint: 7\n")
    with session(qq, cwd, "main.qq", std=sdk) as query:
        for prefix in ("import std/hidden.*\nimport calls.*\nimport types.*\n",
                       "import types.*\nimport calls.*\nimport std/hidden.*\n"):
            main.write_text(prefix + "main():\n x=Shared{1}\n assert(x.n+pick()==8)\n")
            assert same(query, "c")["ok"]
            assert same(query, "refs hidden.Shared --count")["out"] == 0
            assert same(query, "refs hidden.pick --count")["out"] == 0
        main.write_text("import std/hidden: _private\nmain(): _=_private()\n")
        result = same(query, "c")
        assert not result["ok"] and any(error["code"] == "E113" for error in result["errors"]), result
    (cwd / "helper.qq").write_text("struct Box<T>: item T\nid<T>(x T) T: x\n")
    source = ("import helper.*\nwarm():\n _=Box<word>{1}\n _=Box<half>{2}\n _=id<word>(1)\n _=id<half>(2)\n"
              "work():\n _=Box<word>{1}\n _=id<word>(1)\nmain(): work()\n")
    body = "work():\n _=Box<word>{1}\n _=id<word>(1)"
    variants = [source]
    # Existing specializations permit overlays. Unseen types and errors require full resets.
    for kind in ("half", "byte", "half", "word", "bool", "word", "half"):
        variants.append(source.replace(body, body.replace("word", kind)))
    assert all(len(text) == len(source) for text in variants)
    with session(qq, cwd, "main.qq") as query:
        for i, text in enumerate(variants):
            main.write_text(text)
            result = same(query, "c")
            assert result["ok"] == (i != 5), (i, result)
            same(query, "cost", "ownership helper.id<word> --full", "x work", "refs helper.id", "impact helper.id")

def check_link_targets(qq, cwd):
    # Identical directory entries and source bytes can resolve to different roots.
    # SDK construction requires the mem effect for a protected field even with an empty pointer.
    for name in ("a", "b"):
        d = cwd / name / "lib"
        d.mkdir(parents=True)
        (d / "widget.qq").write_text("struct Item: n uint, p ?const *uint\nwho() uint: 1\n")
        (d / "read.qq").write_text("import widget\nread() uint: widget.Item{1, none}.n\n")
    link = cwd / "via"

    def point(name):
        link.unlink(missing_ok=True)
        link.symlink_to(name, target_is_directory=True)

    def expect_construction(query, allowed):
        result = same(query, "c")
        codes = [error["code"] for error in result.get("errors", [])]
        assert result["ok"] == allowed and codes == ([] if allowed else ["E105"]), result

    with session(qq, cwd, "via/lib/widget.qq", "b/lib/widget.qq") as query:
        for name, count in (("a", 2), ("b", 1), ("a", 2)):
            point(name)
            assert same(query, "s")["out"].count("who()") == count
            assert same(query, "x who")["out"].count("(fn who)") == count
    for entry, std in (("via", "a"), ("a", "via")):
        with session(qq, cwd, f"{entry}/lib/read.qq", std=cwd / std / "lib") as query:
            for name in ("a", "b", "a"):
                point(name)
                expect_construction(query, name == "b")
            if std == "via":
                link.unlink()
                expect_construction(query, True)
                point("a")
                expect_construction(query, False)

    # A direct link as QQ_STD must follow installation changes, just like a linked parent.
    (cwd / "main.qq").write_text("import std/widget\nmain(): assert(widget.who()==1)\n")
    for suffix in ("", "/", "/."):
        point("a/lib")
        with session(qq, cwd, "main.qq", std=str(link) + suffix) as query:
            assert same(query, "c")["ok"]
    with session(qq, cwd, "a/lib/read.qq", std=link) as query:
        for name in ("a/lib", "b/lib", "a/lib"):
            point(name)
            expect_construction(query, name == "b/lib")
        link.unlink()
        expect_construction(query, True)

def check_project_changes(qq, cwd):
    src = cwd / "src"
    (src / "app").mkdir(parents=True)
    mf = cwd / "qq.toml"
    inner = src / "qq.toml"
    inner.write_bytes(b"")
    entry = src / "app" / "main.qq"
    valid = 'entry="src/app/main.qq"\n'
    mf.write_text(valid)
    with session(qq, entry.parent) as query:
        assert "missing project entry" in query("c")["err"]
    # Relative and implicit roots still depend on the manifest above cwd.
    (src / "helper.qq").write_text("value() uint: 1\n")
    entry.write_text("import helper\nmain(): _=helper.value()\n")
    # The entry may have a closer manifest than the one that selected it.
    with session(qq, cwd) as query:
        assert same(query, "c", "c")["ok"]
        inner.write_text('entry="../outside.qq"\n')
        assert not same(query, "c")["ok"]
        inner.write_bytes(b"")
        assert same(query, "c")["ok"]
        # Bare imports probe the project lock before resolving a local helper.
        lock = cwd / "qq.lock"
        lock.touch()
        assert same(query, "c", "c")["ok"]
        lock.write_text("[[pkg]]\nbad\n")
        assert not same(query, "c")["ok"]
        lock.unlink()
        assert same(query, "c")["ok"]
    for roots in ((), (entry.name,)):
        with session(qq, entry.parent, *roots) as query:
            assert same(query, "c")["ok"]
            mf.write_text(valid + 'src="other"\n')
            assert not same(query, "c")["ok"]
            mf.write_text(valid)
            assert same(query, "c")["ok"]
    deep = entry.parent / ("d/" * 32)
    deep.mkdir(parents=True)
    with session(qq, deep) as query:
        assert same(query, "c")["ok"]
    # Enough roots to exercise concurrent verification, with a partial batch at the end.
    paths = [src / f"unit{i}.qq" for i in range(35)]
    for i, path in enumerate(paths):
        path.write_text(f"f{i}() uint: 1\n")
    with session(qq, cwd, *(f"src/{p.name}" for p in paths)) as query:
        assert same(query, "c")["ok"]
        # An empty manifest leaves the parent manifest in effect.
        mf.write_text('entry="../outside.qq"\n')
        assert not same(query, "c")["ok"]
        inner.unlink()
        mf.write_text(valid)
        assert same(query, "c")["ok"]
        entry.unlink()
        entry.symlink_to(paths[0])
        assert not same(query, "c")["ok"]
        entry.unlink()
        entry.write_text("main(): _=0\n")
        assert same(query, "c")["ok"]
        for p in (paths[0], paths[17], paths[-1]):
            text = p.read_text()
            p.write_text(text.replace(": 1", ": z"))
            assert not same(query, "c")["ok"]
            p.write_text(text)
            assert same(query, "c")["ok"]

        # Compare the first byte of a second chunk and require EOF after an exact multiple.
        path = paths[17]
        prefix = b"//" + b"\nf17() uint: ".rjust(65536 - 2)
        ok = (prefix + b"1").ljust(131072)
        changed = (prefix + b"z").ljust(131072)
        stamp = path.stat().st_mtime_ns
        for data, valid in ((ok, True), (changed, False), (ok, True), (ok + b"z", False), (ok, True)):
            path.write_bytes(data)
            os.utime(path, ns=(stamp, stamp))
            assert same(query, "c")["ok"] == valid

    # Reuse the unchanged suffix only while a root edit keeps package membership intact.
    lib = src / "group" / "data" / "lib.qq"
    lib.parent.mkdir(parents=True)
    lib.write_text("pkg value() uint: 7\n")
    boundary = lib.parent.parent / "qq.toml"
    with session(qq, cwd, "src/app/main.qq", "src/group/data/lib.qq") as query:
        revisions = {}
        for tag in ("", "pkg ", ""):
            for delta in ("", "+1", "+2", ""):
                source = f"{tag}read() uint: lib.value(){delta}\nmain() uint: read()\n"
                entry.write_text(source)
                assert same(query, "c", "x read", "c", expected=revisions.setdefault(source, {}))["ok"]
        boundary.write_text('src="data"\n')
        entry.write_text("main() uint: lib.value()\n")
        assert not same(query, "c")["ok"]
        boundary.unlink()
        assert same(query, "c")["ok"]

def check_root_edits(qq, cwd):
    entry, peer = cwd / "main.qq", cwd / "west.qq"
    helper = "read() uint: 1\nsend() uint uses io { print_u(2); 2 }\n"
    (cwd / "east.qq").write_text(helper)
    peer.write_text(helper)
    text = r"""import west
const TAG="a\n"
width(x byte[TAG.len]) uint: x.len
render() uses alloc:
 data byte[2]
 msg=f"item\t{west.read()}"
 assert(msg.len>width(data))
"""
    with session(qq, cwd, entry.name) as query:
        for mod in ("east", "west"):
            entry.write_text(text.replace("west", mod))
            assert same(query, "c", "x render", f"impact {mod}.read --count")["out"] == 1
        # Same source size and node counts, different decoded length.
        entry.write_text(text.replace(r"a\n", "abc"))
        assert same(query, "c")["errors"][0]["code"] == "E116"
        entry.write_text(text)
        assert same(query, "x render", "c")["ok"]
        # An edit to both files must also invalidate the transitive effect check.
        peer.write_text(helper.replace("read", "give").replace("send", "read"))
        entry.write_text(text.replace("item", "name"))
        assert same(query, "c")["errors"][0]["code"] == "E105"
        fixed = text.replace("read()", "give()")
        entry.write_text(fixed)
        assert same(query, "cost", "refs west.give", "c")["ok"]
        entry.write_text(fixed + "other(\n")
        assert not same(query, "c")["ok"]
        for extra, count in (("other() uses alloc: render()\n", 2), ("", 1)):
            entry.write_text(fixed + extra)
            assert same(query, "c", "s", "impact west.give --count")["out"] == count

        # Grow past the initial declaration capacity and rename an import.
        renamed = fixed.replace("import west", "import west as w").replace("west.give", "w.give")
        more = "".join(f"more{i}() uint: w.give()\n" for i in range(96))
        for source, hits in ((renamed + more, 97), (fixed, 1)):
            entry.write_text(source)
            assert same(query, "c", "refs west.give --count")["out"] == hits

        entry.write_text(fixed.replace("west.give()", r'"\xQ0"'))
        err, = same(query, "c")["errors"]
        assert (err["code"], err["line"], err["col"]) == ("E007", 6, 15), err

        # A new last declaration can hide a prelude name or introduce an implicit peer.
        shadow = "struct Vec<T>: len uint\n"
        load = "peek() uint: east.read()\n"
        revisions = {}
        # Renaming alone changes dependencies without changing any table lengths.
        for extra in ("", shadow, shadow.replace("Vec", "Box"), shadow, "", load,
                      load.replace("east.read", "west.give"), load, ""):
            entry.write_text("import west\nget(v const *Vec<uint>) uint: v.len\n" + extra)
            expected = revisions.setdefault(extra, {})
            assert same(query, "c", expected=expected)["ok"]
            assert bool(same(query, "refs vec.Vec --count", expected=expected)["out"]) == (extra != shadow)
            assert same(query, "refs east.read --count", expected=expected)["out"] == int(extra == load)

    # A contract edit can change the error set without changing the closure parameters or return type.
    take = "import west\ntake(f OwnedFn() uint!bad(byte)) uses alloc: _=f\n"
    forward = "send(f OwnedFn() uint!bad({})) uses alloc: take(f)\n"
    with session(qq, cwd, entry.name) as query:
        for ty in ("byte", "uint", "byte"):
            entry.write_text(take + forward.format(ty))
            result = same(query, "c")
            if ty == "uint":
                assert result["errors"][0]["code"] == "E116", result
            else:
                assert result["ok"], result

    # Recheck an unchanged caller when the second root returns a different borrow.
    entry.write_text("import west\nforward(a,b str) str: west.pick(a,b)\n")
    with session(qq, cwd, entry.name, peer.name) as query:
        for source in ("a", "b", "a"):
            peer.write_text(f"pick(a,b str) str: {source}\n")
            assert same(query, "x west.pick", "c", "ownership forward")["return_from"] == [source]
