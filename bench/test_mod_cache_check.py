#!/usr/bin/env python3
"""Compare checked cache replay and full checks, including exact diagnostics."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
MAIN = "import core\nimport side\nmain() uint: core.value()+side.extra()\n"
CORE = "value() uint: 19\n"
SIDE = "extra() uint: 23\n"


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def change(path, text):
    stat = path.stat() if path.exists() else None
    path.write_text(text, encoding="utf-8")
    if stat:
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))


class Trial:
    def __init__(self, root, compiler):
        self.root = root
        self.qq = compiler
        self.cache = root / "cache"
        self.cache.mkdir(mode=0o700)
        self.settings = {"HOME": str(root), "QQ_STD": str(ROOT / "std"), "QQ_CACHE_DIR": str(self.cache)}
        self.core = root / "core.qq"
        self.side = root / "side.qq"
        self.main = root / "main.qq"
        change(self.main, MAIN)
        change(self.core, CORE)
        change(self.side, SIDE)

    def records(self, ext):
        return {p: p.stat().st_mtime_ns for p in self.cache.rglob("*." + ext)}

    def check(self, *opts, settings=None):
        args = [self.qq, "check", "--json", *opts, self.main.relative_to(self.root)]
        r = subprocess.run(args, cwd=self.root, env=settings or self.settings, capture_output=True, timeout=30)
        return r.returncode, r.stdout, r.stderr

    def compare(self, status=0):
        clean = self.check("--no-cache")
        if clean[0] != status:
            raise AssertionError(clean)
        actual = self.check()
        if actual != clean:
            raise AssertionError((actual, clean))
        return clean

    def bounded_records(self):
        count = 720
        names = [f"leaf{i:03}" for i in range(count)]
        change(self.main, "import core\n" + "".join(f"import {name}\n" for name in names)
               + "main() uint: core.value()\n")
        for name in names:
            change(self.root / f"{name}.qq", "value() uint: 1\n")
        seed = "const K=1\nvalue() uint: K\n"
        change(self.core, seed)
        self.compare()
        first = self.records("qmi")
        require(len(first) == count + 2, "wrong number of checked module records")
        old = {p: p.read_bytes() for p in first}
        for value in range(2, 7):
            change(self.core, seed.replace("K=1", f"K={value}"))
            self.compare()
            require(self.records("qmi").keys() == old.keys(), "checked rows grew across revisions")

        # Simulate a reader finding a row from an earlier graph publication.
        current = {p: p.read_bytes() for p in first}
        changed = [p for p in current if current[p] != old[p]]
        require(0 < len(changed) < len(first), "all checked rows were rewritten")
        stale = changed[0]
        flipped = bytearray(current[stale])
        flipped[len(flipped) // 2] ^= 1
        for bad in (old[stale], flipped):
            stale.write_bytes(bad)
            for marker in self.records("ok"):
                marker.unlink()
            self.compare()
            require(stale.read_bytes() == current[stale], "a mismatched checked row was accepted")

    def call_cleanup(self):
        def edits(prefix, initial, *steps):
            change(self.core, prefix + initial + "\n")
            self.compare()
            for body, reuse in steps:
                graph, = self.records("graph")
                os.utime(graph, ns=(0, 0))
                change(self.core, prefix + body + "\n")
                self.compare()
                kept = self.records("graph") == {graph: 0}
                require(kept == reuse, f"expected reuse={reuse} after editing the body to {body}")

        # Keep local edits cheap, then add and remove a call through a parameter.
        edits("value() uint: 19\napply(f fn(uint) uint,x uint) uint: ", "x+1",
              ("x+2", True), ("f(x)", False), ("f(x+1)", True), ("x+3", False))
        # An implicit close changes the globals visible to unchanged callers.
        edits("mut hits uint=0\nstruct Counter: n uint\nCounter.close() uses state: hits+=n\n"
              "make() Counter: Counter{7}\nvalue() uint: 19\nrun() uses state:\n ", "_=hits",
              ("_=hits+1", True), ("_=make()", False), ("_=hits+2", False), ("_=hits+3", True))
        # An unrelated stateful close must not rule out cleanup with no global writes.
        edits("mut hits uint=0\nstruct Counter: n uint\nCounter.close() uses state: hits+=n\n"
              "struct Local: n uint\nLocal.close(): _=n\nmake() Local: Local{7}\n"
              "value() uint: 19\nrun() uses state:\n _=hits\n ", "_=1",
              ("_=make()", True), ("_=make().n", True), ("_=2", True))
        # Removing the last write must also clear the mask carried by a recursive call.
        edits("mut hits uint=0\nvalue() uint: 19\nrun(n uint) uint uses state:\n"
              " if n>0: _=run(n-1)\n ", "hits+=1\n 1",
              ("hits+=2\n 1", True), ("_=hits\n 1", False), ("_=hits+1\n 1", True))

    def caller_edits(self):
        from query_client import session

        # Only the inner method changes which field it updates.
        nested = ("struct Cell: n uint\nCell.save(x uint): n=x\nstruct Pair: left,right Cell\n"
                  "Pair.next() uint:\n left.n++\n left.n+2\nstep(p *Pair): p.right.save(p.next())\n")
        # Projecting a scalar from the new literal requires cleanup in the initializer.
        init = ("struct Counter: n uint\nCounter.close() uses io: print_u(n)\n"
                "make() Counter:\n c=Counter{1}\n c.n++\n c\nmut g uint=make().n\n")
        for good, bad, code in ((nested, nested.replace("left.n++", "right.n++"), b"E132"),
                                (init, init.replace("c=Counter{1}\n c.n++\n c", "Counter{2}"), b"E105")):
            with session(self.qq, self.root, self.main.name, raw=True) as query:
                for src in (good, bad, bad, good):
                    change(self.main, src)
                    result = self.compare(int(src == bad))
                    live = query("c")
                    require(live == result[1] and (code in live) == (src == bad), (live, result))

    def cleanup_caller(self):
        from query_client import session

        # The caller keeps a slice across run. Only the new implicit close changes G.
        source = ("import std/vec\nmut G=vec.new<uint>()\nstruct Counter: n uint\n"
                  "Counter.close() uses state: G.clear()\nmake() Counter: Counter{7}\n"
                  "run() uint uses state:\n _=EXPR\n 1\n"
                  "value() uint uses alloc state:\n G.push(42)\n s=G[..]\n _=run()\n s[0]\n")
        change(self.main, "import core\nmain() uint uses alloc state: core.value()\n")
        with session(self.qq, self.root, self.main.name, raw=True) as query:
            for expr, status in (("G.len", 0), ("make()", 1), ("G.len+1", 0), ("make().n", 1), ("G.len", 0)):
                change(self.core, source.replace("EXPR", expr))
                result = self.compare(status)
                live = query("c")
                require(live == result[1] and (b"E130" in live) == bool(status), (expr, live, result))

    def helper_returns(self):
        from query_client import session

        # Removing the only failure must also clear it from the recursive caller.
        change(self.main, """import core
read() uint!missing: fail missing
value(ok bool) uint!reported:
 n=read() !missing: core.again(ok)?
 n
main() uint: value(true) !reported: 11
""")
        helper = "again(ok bool) !reported: report(ok)?\nreport(ok bool) !reported:\n "
        failure = "fail reported\n"
        edits = ((failure, 0), ("if ok: return\n " + failure, 1), (failure, 0), ("again(ok)?\n", 1), (failure, 0))
        change(self.core, helper + failure)
        with session(self.qq, self.root, self.main.name, raw=True) as query:
            for body, status in edits:
                change(self.core, helper + body)
                result = self.compare(status)
                live = query("c")
                require(live == result[1] and (b"E116" in live) == bool(status), (body, live, result))

    def overlays(self):
        pristine = self.compare()
        graph, rows = self.records("graph"), self.records("qmi")
        require(len(rows) == 3 and len(graph) == 1, "expected one graph and three checked module records")
        marker, = self.records("ok")
        os.utime(marker, ns=(0, 0))
        require(self.check() == pristine and marker.stat().st_mtime_ns == 0,
                "cache hit changed the output or touched the clean marker")

        for body in ("25", "12+11"):
            change(self.core, f"value() uint: {body}\n")
            require(self.compare() == pristine, "an equivalent body changed check output")
            require(self.records("graph") == graph and self.records("qmi") == rows,
                    "an equivalent body changed the graph or checked module records")

        change(self.core, "value() uint: missing\n")
        self.compare(1)
        require(self.records("graph") == graph, "a failed name check changed the graph")
        change(self.core, 'value() str: "different"\n')
        self.compare(1)
        require(self.records("graph") == graph, "a failed signature check changed the graph")

        change(self.core, CORE)
        change(self.side, "extra() uint: 11\n")
        self.compare()
        require(self.records("qmi") == rows, "a body-only change rewrote checked module records")
        change(self.core, "value() uint: 21\n")
        self.compare()
        require(self.records("graph") != graph, "a changed interface did not refresh the graph")

        with tempfile.TemporaryDirectory(prefix="qq_check_inferred_") as tmp:
            Trial(Path(tmp).resolve(), self.qq).inferred_body_preflight()
        with tempfile.TemporaryDirectory(prefix="qq_check_defaults_") as tmp:
            Trial(Path(tmp).resolve(), self.qq).parameter_defaults()
        with tempfile.TemporaryDirectory(prefix="qq_check_defer_") as tmp:
            Trial(Path(tmp).resolve(), self.qq).deferred_locals()

    def deferred_locals(self):
        from query_client import session

        # A deferred address keeps the last local alive across a 64-bit mask boundary.
        graph = None
        with session(self.qq, self.root, self.main.name, raw=True) as query:
            for count in (1, 66, 64, 129, 1):
                locals_ = "".join(f" v{i}={i}\n" for i in range(count))
                change(self.main, f"bump(p *uint): *p+=1\nwork():\n{locals_} defer bump(&v{count - 1})\n")
                result = self.compare()
                live = query("c")
                require(live == result[1], (count, live, result))
                if graph is None:
                    graph = self.records("graph")
                require(graph and self.records("graph") == graph, "local edits replaced the checked graph")

    def parameter_defaults(self):
        change(self.main, "import core\nimport side\nmain() uint: core.value(0)+side.extra(23)\n")
        change(self.core, "value(base,delta uint=((19))) uint: base+delta\n")
        change(self.side, "extra(value uint=23) uint: value\n")
        clean = self.check("--no-cache")
        if clean[0] != 0 or self.check() != clean:
            raise RuntimeError("grouped defaults disagree between ordinary and cached checks")
        graph, rows = self.records("graph"), self.records("qmi")
        if len(graph) != 1 or len(rows) != 3:
            raise RuntimeError("expected one graph and three checked module records for parameter defaults")

        # Force graph replay, including edits that add or remove a default's separate location.
        for source in (None, "extra(value uint=((23))) uint: value\n",
                       "// move the default to another line\nextra(value uint=((23))) uint: value\n",
                       "extra(value uint=23) uint: value\n"):
            for marker in self.records("ok"):
                marker.unlink()
            if source is not None:
                change(self.side, source)
            if self.check() != clean:
                raise RuntimeError("grouped defaults changed the cache replay verdict")
            if (self.records("graph"), self.records("qmi")) != (graph, rows):
                raise RuntimeError("cache replay replaced the checked records after a default location edit")

    def copied_defaults(self):
        # The calls omit only pick's argument. Test a literal and a name
        # rebound to identical bytes when the loader swaps the source.
        for value in ("false", "FLAG"):
            self._copied_default(value)

    def _copied_default(self, value):
        change(self.main, "import core\nmain() uint: core.pick()+core.find(false)+core.run()\n")
        source = ("const FLAG=false\nrun() uint: 1\n// header\n"
                  f"pick(x bool={value}) uint: if x: 1 else: 0\n"
                  f"find(x bool={value}) uint: if x: 1 else: run()\n")
        change(self.core, source)
        self.compare()
        graph = self.records("graph")
        if len(graph) != 1:
            raise RuntimeError("missing checked graph for omitted argument")
        edited = source.replace("run() uint: 1", "run() uint: 12")
        change(self.core, edited.replace("find(x", "find( x"))
        self.compare()
        if self.records("graph") != graph:
            raise RuntimeError("moving an unused default replaced the checked graph")
        # Moving find to pick's old site must invalidate even an identical default.
        change(self.core, edited.replace("// header\n", ""))
        self.compare()
        if self.records("graph") == graph:
            raise RuntimeError("a different default at the same position kept the checked graph")

    def inferred_body_preflight(self):
        change(self.main, "import core\nimport side\nmain() uint uses io:\n side.note()\n"
                          " core.value()+side.extra()\n")
        change(self.side, "import core\nnote() uses io: core.note()\n" + SIDE)
        core = 'note() uses io: io.print("tagA")\n' + CORE
        change(self.core, core)
        self.compare()
        records = self.records("graph"), self.records("qmi")
        if len(records[0]) != 1 or len(records[1]) < 3:
            raise RuntimeError(f"missing checked modules or graph, got {records}")

        change(self.core, core.replace("19", "47"))
        self.compare()
        if (self.records("graph"), self.records("qmi")) != records:
            raise RuntimeError("editing the explicit signature body discarded checked records")

        change(self.core, core.replace("tagA", "tagB"))
        self.compare()
        if self.records("graph") == records[0] or self.records("qmi") == records[1]:
            raise RuntimeError("editing the inferred signature body reused checked records")

    def self_store(self):
        from query_client import session

        # The receiver still stores into itself, but a different field supplies the text.
        source = ("import str\nstruct Cell: text str\nstruct Copier: dst,a,b *Cell\n"
                  "Copier.copy() uint:\n trust arena:\n  dst.text=a.text\n 1\n"
                  'main() uses alloc:\n use buf=str.buf_from("hello")\n dst=Cell{}\n'
                  ' a=Cell{"fixed"}\n b=Cell{buf.as_str()}\n c=Copier{&dst,&a,&b}\n'
                  " _=c.copy()\n buf.reserve(64)\n _=dst.text.len\n")
        with session(self.qq, self.root, self.main.name, raw=True) as query:
            for field in ("a", "b", "b", "a"):
                change(self.main, source.replace("=a.text", f"={field}.text"))
                result = self.compare(1 if field == "b" else 0)
                live = query("c")
                if live != result[1] or (field == "b" and b"E130" not in live):
                    raise AssertionError((field, live, result))
                if len(self.records("ok")) != 1 or not self.records("graph"):
                    raise AssertionError("expected only the original clean check and its graph")

    def guard_form(self):
        source = "score(ready bool) uint:\n points=0\n {}\n points\nmain() uint: score(true)\n"
        change(self.main, source.format("if ready {} else {points=7}"))
        self.compare()
        before = tuple(self.records(ext) for ext in ("graph", "qmi", "ok"))
        require(all(before), "expected checked records before editing the guard")

        change(self.main, source.format("ready else {points=7}"))
        error = self.compare(1)
        require(b"E018" in error[1] + error[2], error)
        require(tuple(self.records(ext) for ext in ("graph", "qmi", "ok")) == before,
                "a failed guard change touched the checked cache")

        change(self.main, source.format("ready else {return 7}"))
        self.compare()

    def sdk_record_source(self):
        sdk = self.root / "sdk"
        sdk.mkdir()
        target = sdk / "fixture.qq"
        self.settings["QQ_STD"] = str(sdk)
        change(self.main, "import core\nimport std/fixture\nmain() uint: core.value()+fixture.value()\n")
        sdk_comment = "SDK source comment"
        core_comment = "Editable source comment"
        source = f"// {sdk_comment}\nvalue() uint: 31\n"
        local = f"// {core_comment}\nvalue() uint: 19\n"
        change(target, source)
        change(self.core, local)
        initial = self.compare()
        graph, rows = self.records("graph"), self.records("qmi")
        if (len(graph), len(rows)) != (1, 3):
            raise AssertionError(f"unexpected checked records: {graph}, {rows}")
        payloads = [path.read_bytes() for path in rows]
        if not any(core_comment.encode() in record for record in payloads):
            raise AssertionError("editable source missing")
        if any(sdk_comment.encode() in record for record in payloads):
            raise AssertionError("SDK source stored")

        change(self.core, local.replace("19", "23"))
        if self.compare() != initial:
            raise AssertionError("local edit changed check output")
        if (self.records("graph"), self.records("qmi")) != (graph, rows):
            raise AssertionError("local edit rewrote checked records")
        change(self.core, local)

        stamp = target.stat()
        change(target, source.replace("31", "xx"))
        edited = target.stat()
        if (edited.st_size, edited.st_mtime_ns) != (stamp.st_size, stamp.st_mtime_ns):
            raise AssertionError("SDK edit changed the file size or mtime")
        diagnostic = self.compare(1)
        if b"E108" not in diagnostic[1] or b"std/fixture.qq" not in diagnostic[1]:
            raise AssertionError(diagnostic)
        if (self.records("graph"), self.records("qmi")) != (graph, rows):
            raise AssertionError("failed SDK edit rewrote checked records")

        change(target, source.replace("31", "47"))
        if self.compare() != initial:
            raise AssertionError("valid SDK edit changed check output")
        if self.records("graph") == graph or self.records("qmi") != rows:
            raise AssertionError("SDK body edit should refresh the graph alone")

    def damage(self):
        self.compare()
        a, b, _ = self.records("qmi")
        graph, = self.records("graph")
        old = a.read_bytes(), b.read_bytes(), graph.read_bytes()
        # Remove the fast whole-check marker so each case exercises replay.
        for damaged in ((old[1], old[0], old[2]), (old[0][:18], *old[1:]),
                        (*old[:2], old[2][:-1]), (b"", old[1], old[2])):
            for marker in self.records("ok"):
                marker.unlink()
            a.write_bytes(damaged[0])
            b.write_bytes(damaged[1])
            graph.write_bytes(damaged[2])
            self.compare()
            require((a.read_bytes(), b.read_bytes(), graph.read_bytes()) == old,
                    "checking damaged records did not restore their original contents")
        with tempfile.TemporaryDirectory(prefix="qq_check_rows_") as tmp:
            Trial(Path(tmp).resolve(), self.qq).bounded_records()

    def interfaces(self):
        change(self.main, ("import core\nmain() uint:\n p=core.Pair{a=11 b=12}\n"
                           " p.a+core.Pair.size+(core.Mode.on as uint)+core.K+core.id<uint>(3)\n"))
        text = "struct Pair: a,b uint\nenum Mode: off on\nconst K=5\nid<T>(x T) T: x\n"
        change(self.core, text)
        self.compare()
        for old, new in (("a,b uint", "b,c,a uint"), ("off on", "on off"), ("K=5", "K=8")):
            before = self.records("graph"), self.records("qmi")
            text = text.replace(old, new)
            change(self.core, text)
            self.compare()
            after = self.records("qmi")
            require(self.records("graph") != before[0], "an interface change did not refresh the graph")
            require(after.keys() == before[1].keys() and after != before[1],
                    "an interface change did not update checked rows in place")
        change(self.main, "import core\nmain() uint: core.id<byte>(7) as uint\n")
        self.compare()
        change(self.core, text.replace("id<T>(x T) T: x", "id<T>(x T) T: missing<T>(x)"))
        self.compare(1)

    def cycles_and_types(self):
        for seed, old, new in [
            ("a(x int): x+3\nb(x int): a(x)\nmain() int: b(7)\n", "x+3", "b(x)"),
            ("a(): 4 as int\nb(): a()\nmut g=b()\nmain() int uses state: g\n", "4 as int", "b()"),
            ("import side\na(): 4 as int\nmain() int: side.b()\n", "4 as int", "side.b()"),
        ]:
            change(self.main, seed)
            change(self.side, "import main\nb(): main.a()\n")
            self.compare()
            change(self.main, seed.replace(old, new))
            error = self.compare(1)
            require(b"E116" in error[1] + error[2], error)

        seed = """pad() int:
 t=[1 as byte,17]
 0
probe<T>() int:
 if T.type_id==15: comptime_error("changed")
 3
main() int: pad()+probe<uint[2]>()
"""
        change(self.main, seed)
        self.compare()
        change(self.main, seed.replace("17", "70000"))
        self.compare(1)

    def resolution(self):
        change(self.main, "main() uint: neighbor.value()\n")
        neighbor = self.root / "neighbor.qq"
        change(neighbor, "value() uint: 7\n")
        self.compare()
        neighbor.rename(self.root / "renamed.qq")
        self.compare(1)
        change(neighbor, "value() uint: 8\n")
        self.compare()
        absent = self.root / "bypass"
        opts = dict(self.settings, QQ_NO_CACHE="1", QQ_CACHE_DIR=str(absent))
        require(self.check(settings=opts) == self.check("--no-cache"), "QQ_NO_CACHE changed check output")
        require(not absent.exists(), "QQ_NO_CACHE created a cache directory")

    def diagnostics(self):
        # The fallback hint has to survive a failed speculative check.
        image = self.root / "image/nested/bin/qq"
        image.parent.mkdir(parents=True)
        shutil.copy2(self.qq, image)
        self.qq = image
        self.settings.pop("QQ_STD")
        sdk = self.root / "std"
        sdk.mkdir()
        ops = sdk / "ops.qq"
        change(self.main, "import std/ops\nmain() uint: ops.answer(3)\n")
        good = "answer(n uint) uint: n+1\n"
        change(ops, good)
        self.compare()
        previous = self.records("graph")
        require(previous, "expected a graph for the valid SDK")
        change(ops, good.replace("n+1", "m+1"))
        error = self.compare(1)
        require(b"SDK fallback in use" in error[1] + error[2] and self.records("graph") == previous,
                "an invalid fallback SDK did not report the error and preserve the graph")

    def compiler_image(self):
        compiler = self.root / "qq"
        shutil.copy2(self.qq, compiler)
        self.qq = compiler
        with compiler.open("ab") as stream:
            stream.write(b"0")
        self.compare()
        baseline = self.records("graph"), self.records("qmi"), self.records("ok")
        require([len(records) for records in baseline] == [1, 3, 1],
                "expected one graph, three checked rows and one clean marker")
        stamp = compiler.stat()
        os.utime(compiler, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 60_000_000_000))
        self.compare()
        require((self.records("graph"), self.records("qmi"), self.records("ok")) == baseline,
                "a compiler timestamp change replaced the checked records")
        original = compiler.stat()
        # The changed byte is outside the executable sections and leaves the build ID alone.
        with compiler.open("r+b") as stream:
            stream.seek(-1, 2)
            stream.write(b"1")
        os.utime(compiler, ns=(original.st_atime_ns, original.st_mtime_ns))
        self.compare()
        updated = self.records("graph")
        require(len(updated) == 2 and baseline[0].items() <= updated.items(),
                "changing the compiler bytes did not create a second graph")

    def source_labels(self):
        app = self.root / "app"
        app.mkdir()
        self.main = self.main.rename(app / self.main.name)
        change(self.main, ("import lib/left/item as left\nimport lib/right/item as right\n"
                           "main() uint uses io:\n n=os.argc()\n left.load(n)+right.load(n)\n"))
        for side, limit in (("left", 1), ("right", 2)):
            source = self.root / "lib" / side / "item.qq"
            source.parent.mkdir(parents=True)
            change(source, f"load(n uint) uint:\n assert(n<{limit})\n n+5\n")
        manifest = self.root / "qq.toml"
        records = []
        for side, label in (("left", b"item.qq"), ("right", b"left/item.qq")):
            change(manifest, ('name = "source_labels"\nversion = "0.0.0"\nentry = "app/main.qq"\n'
                              f'src = "lib/{side}"\n'))
            self.compare()
            out = self.root / "program"
            args = [self.qq, "build", "--release", "-t", "x86_64-linux", "-o", out, "app/main.qq"]
            result = subprocess.run(args, cwd=self.root, env=dict(self.settings, QQ_NO_CACHE="1"),
                                    capture_output=True, timeout=30)
            require(result.returncode == 0, result)
            result = subprocess.run([out], capture_output=True, timeout=30)
            expected = b"qq trap 0x01 (assert) at " + label + b":2\n"
            require((result.returncode, result.stdout, result.stderr) == (1, b"", expected), result)
            records.append(tuple({p.read_bytes() for p in self.records(ext)} for ext in ("ok", "graph")))
        require(all(records[0]), "expected a clean marker and a checked graph")
        require(all(after - before for before, after in zip(*records)), "source label change reused cache keys")

    def deterministic_and_concurrent(self):
        body = "\n".join(f"value{i}(x uint) uint: x+{i}" for i in range(80))
        change(self.core, body + "\nvalue() uint: value19(0)\n")
        expected = self.compare()
        other = self.root / "independent"
        other.mkdir(mode=0o700)
        opts = dict(self.settings, QQ_CACHE_DIR=str(other))
        args = [self.qq, "check", "--json", "main.qq"]
        jobs = [subprocess.Popen(args, cwd=self.root, env=opts, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE) for _ in range(4)]
        for job in jobs:
            out, err = job.communicate(timeout=30)
            require((job.returncode, out, err) == expected, "a concurrent check differed from the original check")
        first, second = ({p.relative_to(d): p.read_bytes() for p in d.rglob("*") if p.is_file()}
                         for d in (self.cache, other))
        require(any(path.suffix == ".graph" for path in first) and first == second,
                "separate cold caches produced different records or no graph")
        require(all(path.stat().st_mode & 0o077 == 0 for path in self.records("graph")),
                "a cached graph is accessible to other users")

        before = self.records("qmi")
        self.cache.chmod(0o755)
        try:
            change(self.core, CORE)
            self.compare()
            require(self.records("qmi") == before, "a cache with unsafe directory permissions changed checked rows")
        finally:
            self.cache.chmod(0o700)


def require_running_image():
    if Path("/proc/self/exe").is_symlink():
        return True
    print("SKIP checked cache replay requires /proc/self/exe", flush=True)
    return False


def check_without_running_image(trial):
    trial.compare()
    change(trial.core, "value() uint: missing()\n")
    error = trial.compare(1)
    require(b"E108" in error[1] + error[2], error)
    change(trial.core, CORE)
    trial.compare()
    require(not any(trial.records(kind) for kind in ("ok", "graph", "qmi")),
            "checking without a running compiler image published cached records")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if not require_running_image():
        with tempfile.TemporaryDirectory(prefix="qq_check_no_running_image_") as tmp:
            check_without_running_image(Trial(Path(tmp).resolve(), args.qq.resolve()))
        print("PASS fresh checks without a running compiler image handle", flush=True)
        return
    for group in ("overlays", "call_cleanup", "guard_form", "self_store", "sdk_record_source", "damage",
                  "caller_edits", "cleanup_caller", "helper_returns", "interfaces", "cycles_and_types", "resolution", "diagnostics",
                  "compiler_image", "source_labels",
                  "copied_defaults", "deterministic_and_concurrent"):
        with tempfile.TemporaryDirectory(prefix="qq_check_modules_") as tmp:
            getattr(Trial(Path(tmp).resolve(), args.qq.resolve()), group)()
            print(f"PASS {group}", flush=True)


if __name__ == "__main__":
    main()
