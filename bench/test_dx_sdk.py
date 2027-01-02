#!/usr/bin/env python3
"""Keep local and SDK diagnostics portable and literal repair targets replayable."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

if __package__:
    from .cases.guards import CASES
    from .cases.modules import CASES as MODULE_CASES
    from .query_session import same, session
else:
    from cases.guards import CASES
    from cases.modules import CASES as MODULE_CASES
    from query_session import same, session

ROOT = Path(__file__).resolve().parents[1]


def require(condition, detail="SDK diagnostic check failed"):
    if not condition:
        raise AssertionError(detail)


def check(qq, qqc, work):
    sdk = work / "sdk"
    names = ["std/one/item.qq", "std/two/item.qq"]
    source = b"emit(): print_u(1)\n"
    first = sdk / "one/item.qq"
    local = work / "std/local.qq"
    for file in (first, sdk / "two/item.qq", local):
        file.parent.mkdir(parents=True)
        file.write_bytes(source)
    (work / "main.qq").write_text("import std/one/item as a\nimport std/two/item as b\n"
                                  "main() uses io:\n a.emit()\n b.emit()\n", encoding="utf-8")

    def run(tool, *args, code=1, stdin="", literal=False, plain=False):
        r = subprocess.run([tool, *args], cwd=work, input=stdin, capture_output=True, text=True,
                           env=dict(QQ_STD=str(sdk), QQ_NO_CACHE="1"), timeout=15)
        if plain:
            output, other = (r.stdout, r.stderr) if "--compact" in args else (r.stderr, r.stdout)
            require(r.returncode == code and not other, r)
            return output
        require(r.returncode == code and not r.stderr, r)
        require(literal or str(work) not in r.stdout, r)
        return json.loads(r.stdout)

    # Duplicate spellings share a module. The following diagnostic keeps its own directory.
    for sub in ("one", "two"):
        (sdk / sub / "bad.qq").write_bytes(b"read():\n +\n")
    bad = run(qq, "std", "one/item", "one/bad", "std/one/bad.qq", "two/bad", "--json")
    expected_bad = [("E010", f"std/{sub}/bad.qq", 2, 2) for sub in ("one", "two")]
    require(not bad["ok"] and [(e["code"], e["file"], e["line"], e["col"]) for e in bad["errors"]] == expected_bad, bad)
    (sdk / "one/bad.qq").write_bytes(b"\xff")
    data = run(qq, "std", "--json", "--all", "one/bad")
    require(data == run(qq, "sigs", "--json", "--no-deps", "std/one/bad"), data)
    error, = data["errors"]
    require(error["code"] == "E001" and error["msg"].endswith("std/one/bad.qq"), error)

    # Resolving the expanded shorthand again would select a different local file.
    local_bad = work / "std/one/bad.qq"
    local_bad.parent.mkdir()
    local_bad.write_bytes(b"read() uint: 1\n")
    short = "std/one/bad"
    row, = run(qq, "s", "--json", short)["errors"]
    require(row["msg"].endswith(": " + short), row)
    literal_bad = str(sdk / "one/bad.qq")
    for inputs in ((short, literal_bad), (literal_bad, short)):
        row, = run(qq, "s", "--json", *inputs, literal=True)["errors"]
        require(row["msg"].endswith(": " + literal_bad), row)
    local_bad.write_bytes(b"\nread():\n +\n")
    (sdk / "one/bad.qq").write_bytes(b"read():\n +\n")
    rows = run(qq, "s", "--json", short, short + ".qq")["errors"]
    require([(e["file"], e["line"]) for e in rows] == [(short, 2), (short + ".qq", 3)], rows)
    listed = run(qq, "std", "--json", "one/item", "std/one/item.qq", "two/item", code=0)
    require([m["file"] for m in listed["modules"]] == names, listed)

    def locations(data, expected):
        require(not data["ok"], data)
        rows = data["errors"]
        require(sorted(row["file"] for row in rows) == expected, rows)
        require(all(row["code"] == "E105" and row["origin"]["file"] == row["file"] for row in rows), rows)

    def display_locations(tool, root, expected):
        for flags, sep in (((), ": error[E105]"), (("--compact",), " E105 ")):
            output = run(tool, "check", *flags, root, plain=True)
            paths = sorted(line.split(sep, 1)[0] for line in output.splitlines() if sep in line)
            require(paths == sorted(f"{name}:1:1" for name in expected), (tool, root, flags, output))

    (sdk / "stale.qq").write_bytes(b"read():\n x=1\n p=&x\n x=3\n _=*p\n")
    (work / "caller.qq").write_bytes(b"import std/stale\nmain(): stale.read()\n")
    # Method hints retain the defining SDK directory through a sibling import.
    (sdk / "one/thing.qq").write_bytes(b"struct T: n uint\nget() T: T{3}\n")
    (sdk / "one/wrapper.qq").write_bytes(b"import thing\nvalue() thing.T: thing.get()\n")
    (work / "missing.qq").write_bytes(b"import std/one/wrapper\nf(): _=wrapper.value().missing()\n")
    # The packed origin can lie beyond a long chain of inline fields.
    packed = next(c.code for c in CASES if c.name == "packed_inline_address")
    (sdk / "deep.qq").write_text(packed, encoding="utf-8")
    expected = [(i, s.index("&") + 1) for i, s in enumerate(packed.splitlines(), 1)
                if "&" in s and not s.startswith("aligned(")]
    tools = (qq, qqc) if qqc else (qq,)
    (sdk / "one/mode.qq").write_text("enum Round: HalfEven, HalfUp\nRound.apply() uint: 1\n", encoding="utf-8")
    enum_source = ("import std/one/mode as api\n"
                   "enum Round: HalfEven, HalfUp\n"
                   "sdk_method(r api.Round): r.missing()\n"
                   "sdk_variant() api.Round: api.Round.Bankers\n"
                   "sdk_context() api.Round: .Bankers\n"
                   "local_method(r Round): r.missing()\n"
                   "local_variant() Round: .Bankers\n"
                   "method_typo(r api.Round): r.aply()\n"
                   "variant_typo() api.Round: .HalfUpx\n")
    (work / "enum.qq").write_text(enum_source, encoding="utf-8")
    guide = " (see 'qq std one/mode')"
    method = "type 'Round' has no method 'missing'"
    variant = "unknown enum variant 'Bankers'"
    expected_enum = [
        (3, 28, "E109", method + guide),
        (4, 36, "E107", variant + guide),
        (5, 27, "E107", variant + guide),
        (6, 26, "E109", method),
        (7, 25, "E107", variant),
        (8, 29, "E109", "type 'Round' has no method 'aply' (try 'apply')"),
        (9, 28, "E107", "unknown enum variant 'HalfUpx' (try 'HalfUp')"),
    ]
    for tool in tools:
        rows = run(tool, "check", "--json", "enum.qq")["errors"]
        require([(e["line"], e["col"], e["code"], e["msg"]) for e in rows] == expected_enum, rows)
        require(all(e["file"] == "enum.qq" for e in rows), rows)
        require(all("suggest" not in e for e in rows[:-2]), rows)
        for e, typo, fix in zip(rows[-2:], ("aply", "HalfUpx"), ("apply", "HalfUp"), strict=True):
            at = enum_source.index(typo)
            require(e["suggest"] == {"p": [at, at + len(typo)], "s": fix}, e)
    if os.name == "posix":
        # Adding .qq would exceed the component limit, but the literal SDK file fits.
        leaf = "x" * 255
        (sdk / leaf).write_bytes(b"literal() int: 42\n")
        for tool in tools:
            require(run(tool, "check", "--json", "std/" + leaf, code=0)["ok"])
    for tool in tools:
        row, = run(tool, "check", "--json", "missing.qq")["errors"]
        require((row["file"], row["line"], row["col"], row["code"]) == ("missing.qq", 2, 24, "E109"), row)
        require(row["msg"] == "type 'T' has no method 'missing' (see 'qq std one/thing')", row)
        require(f"missing.qq:2:24: error[E109]: {row['msg']}" in run(tool, "check", "missing.qq", plain=True))
        deep = run(tool, "check", "--json", "std/deep")
        locations(deep, ["std/deep.qq"] * len(expected))
        require([(e["origin"]["line"], e["origin"]["col"]) for e in deep["errors"]] == expected, deep)
        for path in (first, local):
            locations(run(tool, "check", "--json", path, literal=True), [str(path)])
            dry = run(tool, "check", "--json", "--fix", "--dry-run", path, literal=True)
            locations(dry, [str(path)])
            edit, = dry["edits"]
            require((edit["file"], edit["p"], edit["s"]) == (str(path), [6, 6], " uses io"), dry)
            require(path.read_bytes() == source)
        for command in ("check", "sigs"):
            locations(run(tool, command, "--json", "main.qq"), names)
        locations(run(tool, "check", "--json", "std/one/item"), names[:1])
        err, = run(tool, "check", "--json", "caller.qq")["errors"]
        require(err["code"] == "E130" and err["file"] == "std/stale.qq", err)
        require(err["mutation"]["file"] == err["binding"]["file"] == err["file"], err)
    locations(run(qq, "serve", "main.qq", code=0, stdin="c\n"), names)
    matches = run(qq, "sym", "emit", "main.qq", "--json", code=0)
    require(sorted(row["file"] for row in matches) == names, matches)

    literal = run(qq, "c", "--json", first, literal=True)
    served = run(qq, "serve", first, code=0, stdin="c\n", literal=True)
    require(served == literal, (served, literal))

    # Retain both directories when two local imports have the same name.
    # The first import also reaches a sibling through an implicit reference.
    app = work / "app"
    for directory in ("local/one", "two"):
        (app / directory).mkdir(parents=True)
    (app / "two/item.qq").write_bytes(source)
    (app / "local/one/peer.qq").write_bytes(source)
    (app / "local/one/item.qq").write_bytes(source + b"call() uses io: peer.emit()\n")
    entry = app / "main.qq"
    entry.write_bytes(b"import local/one/item as a\nimport two/item as b\nmain() uses io: a.call()\n")
    expected = ["app/local/one/item.qq", "app/local/one/peer.qq", "app/two/item.qq"]
    for tool in tools:
        for command in ("check", "sigs"):
            locations(run(tool, command, "--json", "app/main.qq"), expected)
        absolute = run(tool, "check", "--json", entry, literal=True)
        locations(absolute, [str(work / name) for name in expected])
        display_locations(tool, "app/main.qq", expected)
        display_locations(tool, entry, [(work / name).as_posix() for name in expected])
    if os.name == "posix":
        (app / "alias").symlink_to("local", target_is_directory=True)
        (app / "alias.qq").write_bytes(b"import alias/one/item\nmain() uses io: item.call()\n")
        for tool in tools:
            paths = ["app/alias/one/item.qq", "app/alias/one/peer.qq"]
            locations(run(tool, "check", "--json", "app/alias.qq"), paths)
            display_locations(tool, "app/alias.qq", paths)

    # Local imports and SDK modules can both resolve in the same graph.
    # Repeating the root must not promote the first import to a literal.
    (sdk / "local.qq").write_bytes(b"other(): print_u(2)\n")
    (sdk / "choose.qq").write_bytes(b"import std/local as c\nchoose() uses io: c.other()\n")
    (work / "shadow.qq").write_bytes(b"import std/local as a\nimport std/choose as b\nmain() uses io: a.emit()\n")
    for tool in tools:
        locations(run(tool, "check", "--json", "shadow.qq", "shadow.qq"), ["./std/local.qq", "std/local.qq"])
        locations(run(tool, "check", "--json", "std/local.qq"), ["std/local.qq"])
        for paths in (("shadow.qq", "std/local.qq"), ("std/local.qq", "shadow.qq")):
            dry = run(tool, "check", "--json", "--fix", "--dry-run", *paths)
            locations(dry, ["./std/local.qq", "std/local.qq"])
            edit, = dry["edits"]
            require(edit["file"] == "./std/local.qq" and edit["p"] == [6, 6], dry)
        explicit = run(tool, "check", "--json", "shadow.qq", local, literal=True)
        locations(explicit, sorted([str(local), "std/local.qq"]))

    # A nested SDK file with the same leaf must never provide the lazy prelude.
    (sdk / "str.qq").write_bytes(b"struct Buf: root uint\n")
    (sdk / "one/str.qq").write_bytes(b"struct Buf: child uint\n")
    for a, b in (("str", "one/str"), ("one/str", "str")):
        (work / "prelude.qq").write_text(
            f"import std/{a} as first\nimport std/{b} as second\nf(x *Buf) uint: x.root\n", encoding="utf-8")
        for tool in tools:
            require(run(tool, "check", "--json", "prelude.qq", code=0)["ok"])

    # A custom SDK may live under the manifest entry directory. Only an
    # explicit entry may receive fixes there, even in non-JSON mode.
    manifest = work / "qq.toml"
    manifest.write_bytes(b'entry="main.qq"\nsrc="app"\n')
    for tool in tools:
        dry = run(tool, "check", "--json", "--fix", "--dry-run")
        locations(dry, names)
        require(not dry.get("edits"), dry)
        for mode in ("--atomic", "--json"):
            r = subprocess.run([tool, "check", "--fix", mode], cwd=work, env=dict(QQ_STD=str(sdk), QQ_NO_CACHE="1"),
                               capture_output=True, timeout=15)
            require(r.returncode == 1 and first.read_bytes() == (sdk / "two/item.qq").read_bytes() == source, r)

    # A manifest entry can also be a writable source in a local SDK checkout.
    manifest.write_bytes(b'entry="sdk/one/item.qq"\nsrc="sdk/one"\n')
    for tool in tools:
        dry = run(tool, "check", "--json", "--fix", "--dry-run", literal=True)
        edit, = dry["edits"]
        locations(dry, [edit["file"]])
        require((work / edit["file"]).resolve() == first and first.read_bytes() == source, dry)
    manifest.unlink()

    if os.name == "posix":
        # Each import can be opened separately. Replaying a composed path
        # with 42 symlinks can fail even though both probes succeeded.
        chain = work / "chain"
        chain.mkdir()
        (chain / "again").symlink_to(".", target_is_directory=True)
        hops = "again/" * 21
        (chain / "start.qq").write_text(f"import {hops}middle\nmain() uses io: middle.f()\n")
        (chain / "middle.qq").write_text(f"import {hops}end\nf() uses io: end.emit()\n")
        (chain / "end.qq").write_bytes(source)
        manifest.write_bytes(b'entry="chain/start.qq"\nsrc="chain"\n')
        for tool in tools:
            dry = run(tool, "check", "--json", "--fix", "--dry-run", literal=True)
            edit, = dry["edits"]
            locations(dry, [edit["file"]])
            target = work / edit["file"]
            require(target.read_bytes() == source and target.samefile(chain / "end.qq"), dry)
        manifest.unlink()

        # Only the canonical path changes when both modules have the same bytes.
        (work / "via.qq").write_bytes(b"import std/alias/item as x\nmain() uses io: x.emit()\n")
        link = sdk / "alias"
        with session(qq, work, "via.qq", std=sdk) as query:
            for directory, name in zip(("one", "two"), names):
                link.unlink(missing_ok=True)
                link.symlink_to(directory, target_is_directory=True)
                locations(same(query, "c"), [name])


def check_cutover_hint(qq, qqc, work):
    sdk = work / "sdk"
    sdk.mkdir(parents=True)
    (work / "qq.toml").write_bytes(b'entry="main.qq"\nstd="sdk"\n')
    (work / "main.qq").write_bytes(b"import std/compat\nmain() uint: compat.value()\n")
    (sdk / "compat.qq").write_bytes(
        b"value() uint: 7\niface Sink: put(p *uint) uses state\n"
        b"f(s Sink) uses state:\n n=1\n s.put(&n)\n"
    )
    for binary in filter(None, (qq, qqc)):
        for settings in ({}, {"QQ_STD": str(sdk)}):
            run = subprocess.run([binary, "check", "--no-cache", "--json", "--safety-cfg-cutover", "main.qq"],
                                 cwd=work, env=settings, capture_output=True, text=True, timeout=15)
            data = json.loads(run.stdout)
            require(run.returncode == 1 and not run.stderr and data["safety_cfg_cutover"]["frontend_ok"], run)
            error, = data["errors"]
            require((error["code"], error["file"], error["line"]) == ("E122", "std/compat.qq", 5), error)
            require(error["msg"].count("SDK fallback in use") == int(not settings), (binary, settings, error))


def check_modules(qq, qqc, work):
    # Both a path dependency inside the SDK and a local std/ directory belong to the project.
    sdk = work / "sdk"
    dep = sdk / "plugins/units"
    project = work / "project"
    dep.mkdir(parents=True)
    (project / "user/std").mkdir(parents=True)
    (project / "qq.toml").write_bytes(b'name="sample"\n[deps]\nunits={path="../sdk/plugins/units"}\n')
    (dep / "qq.toml").write_bytes(b'name="units"\n')
    (dep / "lib.qq").write_bytes(b"struct Buf: peer uint\n")
    (project / "user/std/local.qq").write_bytes(b"get() uint: 41\n")
    (sdk / "mathlib.qq").write_bytes(b"inc(n uint) uint: n+1\n")
    (project / "app.qq").write_bytes(b"import units as pack\nimport user/std/local\nimport std/mathlib\n"
                                      b"value() uint:\n b=pack.Buf{local.get()}\n mathlib.inc(b.peer)\n")

    def query(tool, *args, text=False):
        r = subprocess.run([tool, *args], cwd=project, capture_output=True, text=True, timeout=15,
                           env=dict(QQ_STD=str(sdk), QQ_NO_CACHE="1", QQ_CACHE=str(work / "cache")))
        require(r.returncode == 0 and not r.stderr, r)
        return r.stdout if text else json.loads(r.stdout)

    sync_result = query(qq, "sync", "--json")
    require(sync_result["ok"], sync_result)
    for tool in filter(None, (qq, qqc)):
        require(query(tool, "check", "--json", "app.qq")["ok"])
        for flags, path, names in (([], "app.qq", ["app", "units", "local", "mathlib"]),
                                   (["--no-std"], "app.qq", ["app", "units", "local"]),
                                   (["--no-std", "--no-deps"], "user/std/local.qq", ["local"]),
                                   (["--no-std", "--no-deps"], "../sdk/mathlib.qq", [])):
            for layout in ([], ["--layout"]):
                rows = query(tool, "sigs", "--json", *flags, *layout, path)["modules"]
                require([m["name"] for m in rows] == names, rows)
    require([m["m"] for m in query(qq, "map", "--json", "--no-std", "app.qq")["mods"]] == ["app", "units", "local"])
    doc = query(qq, "doc", "--no-std", "app.qq", text=True)
    require("# units" in doc and "# local" in doc and "# mathlib" not in doc, doc)
    check_sdk_cache(qq, qqc, work / "manifest")


def check_sdk_cache(qq, qqc, work):
    # Only the manifest changes. Both resolutions load the same two files.
    (work / "src/std").mkdir(parents=True)
    (work / "empty_std").mkdir()
    (work / "src/std/str.qq").write_text(
        "struct Buf: n uint\nbuf_with_cap(n uint) Buf: Buf{}\nBuf.push(s str): _=s\n", encoding="utf-8")
    (work / "src/main.qq").write_text(
        'import std/str as helper\nf(s str) uses alloc: _=f"{s}"\n', encoding="utf-8")
    for i, exe in enumerate(filter(None, (qq, qqc))):
        cache = work / f"cache{i}"
        settings = dict(os.environ, QQ_CACHE_DIR=str(cache), QQ_NO_CACHE="0")
        settings.pop("QQ_STD", None)
        for std, errors in (("src/std", []), ("empty_std", ["E108"]), ("src/std", [])):
            (work / "qq.toml").write_text(f'name="demo"\nstd="{std}"\n', encoding="utf-8")
            for flags in ([], ["--no-cache"]):
                p = subprocess.run([exe, "check", "--json", *flags, "src/main.qq"], cwd=work, env=settings,
                                   capture_output=True, timeout=20)
                report = json.loads(p.stdout)
                require(p.returncode == int(bool(errors)) and not p.stderr, (exe, std, p))
                require([e["code"] for e in report.get("errors", [])] == errors, (exe, std, flags, report))


def check_serve_reparse(qq, work):
    standard = work / "standard"
    standard.mkdir(parents=True)
    entry = standard / "main.qq"
    source = "import std/str\nmain() uses alloc:\n use b=str.buf_new()\n _=b.as_str().len\n"
    entry.write_text(source, encoding="utf-8")
    with session(qq, standard, "main.qq", raw=True) as query:
        refs = "refs str.is_space"
        before = json.loads(same(query, refs))["out"]
        require(before and {r["file"] for r in before} == {"std/str.qq"}, before)
        entry.write_text(source + " b.missing()\n", encoding="utf-8")
        errors = json.loads(same(query, "c"))["errors"]
        hint, = [e for e in errors if e["code"] == "E109"]
        require(hint["msg"].endswith("(see 'qq std str')"), hint)
        require(json.loads(same(query, refs))["out"] == before)

    local = work / "local"
    (local / "std").mkdir(parents=True)
    sdk = local / "sdk"
    sdk.mkdir()
    (local / "std/local.qq").write_text("emit(): print_u(1)\n", encoding="utf-8")
    (sdk / "local.qq").write_text("emit(): print_u(2)\n", encoding="utf-8")
    (sdk / "choose.qq").write_text("import std/local as c\nrun() uses io: c.emit()\n", encoding="utf-8")
    entry = local / "main.qq"
    imports = "import std/local as project\nimport std/choose as sdk\n"
    body = "main() uses io:\n project.emit()\n sdk.run()\n"
    entry.write_text(imports + body, encoding="utf-8")
    with session(qq, local, "main.qq", std=sdk, raw=True) as query:
        refs = "refs emit"
        before = json.loads(same(query, refs))["out"]
        expected = {"./std/local.qq", "std/local.qq"}
        require({r["file"] for r in before} == {"main.qq", "std/choose.qq"}, before)
        initial = json.loads(same(query, "c"))
        require({e["file"] for e in initial["errors"] if e["code"] == "E105"} == expected, initial)
        entry.write_text(imports + "count=1\n" + body, encoding="utf-8")
        changed = json.loads(same(query, "c"))
        require({e["file"] for e in changed["errors"] if e["code"] == "E105"} == expected, changed)
        require({r["file"] for r in json.loads(same(query, refs))["out"]} == {"main.qq", "std/choose.qq"})


def check_serve_call_views(qq, work):
    work.mkdir()
    case = next(c for c in MODULE_CASES if c.name == "qualified_temporary_summary_messages")
    inline = case.code.replace("import archive/messages as archive\n", "")
    named = inline.replace("[card.finish()]", "[part.as_str()]")
    named = named.replace(" msg.add_raw", " part=card.finish()\n msg.add_raw")
    retained = dict(case.extra_files)["archive/messages.qq"]
    copying = retained.replace(" saved=parts[0]\n", " // copy inputs\n")
    if len(copying) != len(retained) or copying == retained:
        raise AssertionError("The callee edits must preserve source size")
    caller, callee = work / "main.qq", work / "messages.qq"
    caller.write_text(named, encoding="utf-8")
    callee.write_text(copying, encoding="utf-8")
    # Enter incremental checking without a view plan, then invalidate that plan by editing the callee.
    accepted, rejected = set(), {(caller.name, "E122")}
    revisions = ((caller, named, accepted), (caller, inline, accepted), (callee, retained, rejected),
                 (callee, copying, accepted), (caller, named, accepted))
    with session(qq, work, caller.name, raw=True) as query:
        for path, source, expected in revisions:
            stamp = path.stat()
            path.write_text(source, encoding="utf-8")
            if path == callee:
                os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            live, fresh = query("c"), query("c", fresh=True)
            if live != fresh:
                raise AssertionError((path.name, live, fresh))
            result = json.loads(live)
            sites = {(row["file"], row["code"]) for row in result.get("errors", ())}
            if result["ok"] != (not expected) or sites != expected:
                raise AssertionError((path.name, expected, result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        tools = args.qq.resolve(), args.qqc and args.qqc.resolve()
        check(*tools, Path(tmp).resolve())
        check_cutover_hint(*tools, Path(tmp).resolve() / "cutover")
        check_modules(*tools, Path(tmp).resolve() / "modules")
        check_serve_reparse(tools[0], Path(tmp).resolve() / "reshape")
        check_serve_call_views(tools[0], Path(tmp).resolve() / "temporary-call-views")
    print("SDK diagnostic and repair paths passed")
