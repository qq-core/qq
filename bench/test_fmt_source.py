#!/usr/bin/env python3
"""Check source validity, comment boundaries and stable formatting across both lexers."""
import argparse
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
LITERAL = br'f"{\"x//}\"}"'
SOURCE = (b"/// Preserve docs.\nmain() uses alloc:\n  _ = " + LITERAL +
          b" // tail\n  _ = 0 // next\n")
LOGICAL_LINES = b"""either(a,b bool) bool {
 a ||
 b
}
main() uint:
 ready=true ||
  false &&
  false
 n=0
 while n<2 &&
  ready:
  n+=1
 if n==0 ||
   n>2:
  return 1
 elif n==2 &&
  either(false,ready):
  return 7
 0
"""
CALLBACKS = b"""call(f Fn(uint) uint,max uint=8,min uint=0) uint: f(max+min)
pick(req,max uint) uint { req max=max; req }
enum Limit: a,min,max
choose(k Limit,x uint) uint: match k { a=>x min=>x+x max=>0 }
struct Pair: a,min uint
main() uint:
 use=1
 hi=call(|x| { use max= pick(use max=x); use })
 lo=call(|x| {
  let=12
  let min= x
  uint=let
  (uint) max=9
  min=4
  p=Pair{uint min=min}
  p.a+p.min
 })
 choose(.min,hi)*5+lo+call(|x|: x max=6)+call(|x|: (x) min=3)
"""
EXPLICIT_RECORD_PREFIX = b"""struct P: n uint
struct Item: N uint
struct Box<T>: v T
id<T>(v T) T: v
pick(f Fn(Box<uint>) Box<uint>, p P) uint: f(Box<uint>{p.n}).v
pair(a,b P) uint: 10*a .n+b.n
both(a,b bool) bool: a&&b
above(p const *Box<uint[4]>) bool: p as const *Box<uint[4]>>p
make(n uint) P: .{=n}
main() uint uses alloc:
 a P[2] = [P{1} .{2}]
 s=f"{pair(.{7} .{8})}"
 n=pick(id<
  Box<uint>> .{3})
 limit=(id<
  Box<uint[8>>1]>>(Box<uint[4]>{[2 4 6 8]}))
 if above(&limit): return 0
 packed Box<Box<uint>>=Box<Box<uint>>{Box<uint>{1}}
 bits=packed.v.v
 p=P{2}
 q=Item{2}
 nums uint[2]=[4 8]
 if !both(q.N<nums[1],q.N<nums[1]>> bits): return 0
 if !both(p.n<limit.v[3],
  p.n<limit.v[3]>> bits): return 0
 pair(make(n) .{4})+pair(a[1] .{5})+s.len
"""
GROUPED_GENERIC = b"""struct Box<T>: v T
id<T>(x T) T: x
main() uint:
 x=((id)<
  Box<uint>>(Box<uint>{8}))
 x.v>>1
"""
CAST_EQUALITY = b"""struct Box<T>: v T
same(p const *Box<uint>) bool:
 p as const *Box<uint>==p
main() uint:
 b=Box<uint>{41}
 if same(&b): return 42
 0
"""
BARE_CR = (
    b"main() uint:\r 1\n",
    b"main() uint: 1 // tail\rbad syntax\n",
    b"// line\rbad syntax\nmain() uint: 1\n",
)
CR_MESSAGE = rb"carriage return|\bcr\b|crlf|\\r"
BAD_INPUTS = [
    *((raw, CR_MESSAGE) for raw in BARE_CR),
    (b"// \xff\nmain() uint: 1\n", rb"utf-?8"),
    (b"\xef\xbb\xbfmain() uint: 1\n", rb"bom|byte.order|utf-?8"),
]


def interpolation(qq, qqc, cwd, source, run, settings):
    if __package__:
        from .lsp_session import Client, span, stdio_process, units
    else:
        from lsp_session import Client, span, stdio_process, units
    base = ("measure(s str,x uint) uint: s.len+x\nlater() uint: 7\n"
            "take(a,b,c str,d uint) uint: a.len+b.len+c.len+d\n"
            "parse(s str) uint!bad|other: s.len\nmain() uint uses alloc:\n")
    nested = r'a=f"{f\"é{measure(\"🙂\", later()):04x}\"}"'

    def check(expression, *expected):
        source.write_text(base + " " + expression + "\n 0\n")
        positions = []
        for code, needle in expected:
            prefix = base + " " + expression[:expression.index(needle)]
            positions.append((code, prefix.count("\n") + 1, len(prefix.rsplit("\n", 1)[-1].encode()) + 1))
        for exe in (qq, qqc):
            row = json.loads(run(exe, "check", "--json", source.name, status=int(bool(expected))))
            actual = [(e["code"], e["line"], e["col"]) for e in row.get("errors", [])]
            if row["ok"] != (not expected) or actual != positions:
                raise AssertionError((exe, expression, positions, row))

    for expression in (
        nested,
        r'a=f"{f\"{take("α", \"🙂\", \"é\", later()):04x}\"}"',
        r'a=f"{f\"{take("a", f\"b{parse("x") !bad|other:later()}\", f\"c\", 7)}\"}"',
        r'a=f"π{measure(r\"🙂\", later()):04x}"',
        r'a=f"{measure(\"🙂\",' + "\n  later())}\"",
    ):
        check(expression)
        check(expression.replace("later", "missing"), ("E108", "missing"))
    check(nested.replace("later()", "`"), ("E006", "`"))

    # Inside an ordinary string, an escaped quote belongs to that string.
    check(r'a=f"{f\"{take("α\", \\"🙂", \"é\\", missing()):04x}\"}"', ("E006", "🙂"))
    check(r'a=f"{f\"{take("a\", f\\"b{parse("x") !bad|other:missing}", f\"c\\", 7)}\"}"',
          ("E111", "take"), ("E108", "b{"), ("E108", "missing"), ("E116", "{parse"), ("E116", r'", f\"c'))

    source.write_text(r'''pair(x str,y str="default") uint: 20*x.len+y.len
main() uses alloc io:
 use single=f"{f\"{pair("x\", \"y")}\"}"
 use two=f"{f\"{pair(\"x\", \"y\")}\"}"
 use separate=f"{f\"{pair("a\"b", "c\"d")}\"}"
 puts(single.as_str())
 puts(two.as_str())
 puts(separate.as_str())
''')
    for exe in (qq, qqc):
        output = run(exe, "run", "-t", "interp", source.name)
        if output != b"127\n21\n63\n":
            raise AssertionError((exe, output))

    # Reference lookup needs the original token slice even before the first escape.
    text = base + " " + nested + "\n" + r' b=f"{later()+measure(\"ok\", 0)}"' + "\n 0\n"
    uri = source.as_uri()
    with stdio_process([qq, "lsp"], cwd=cwd, env=settings) as proc:
        client = Client(proc)
        client.call("initialize", {"capabilities": {}})
        client.send("initialized", {})
        assert not client.edit("Open", text, 1, uri)
        for line in (base.count("\n"), base.count("\n") + 1):
            pos = units(text.splitlines()[line].split("later")[0]) + 1
            assert client.definition(line, pos, uri) == {"uri": uri, "range": span(1, 0, 5)}
        client.call("shutdown", None)
        client.send("exit", None)


def unexpected_character(qq, qqc, source, run):
    for ch, shown in (("$", "$"), ("×", "×"), ("🌟", "🌟"), ("\\", "\\"), ("\u200e", r"\u{200e}")):
        source.write_bytes(f"main() uint:\r\n 1 {ch}\r\n".encode())
        raw = f"unexpected character '{ch}'"
        rendered = f"unexpected character '{shown}'"
        compact = f"{source.name}:2:4 E006 {rendered}\n".encode()
        header = re.escape(f"{source.name}:2:4: error[E006]: {rendered}".encode())
        for exe in (qqc, qq):
            data = json.loads(run(exe, "check", "--json", source.name, status=1))
            diagnostic, = data["errors"]
            assert not data["ok"] and (
                diagnostic["file"], diagnostic["line"], diagnostic["col"], diagnostic["code"], diagnostic["msg"]
            ) == (source.name, 2, 4, "E006", raw), data
            assert run(exe, "check", "--compact", source.name, status=1) == compact
            run(exe, "check", source.name, status=1, message=rb"(?m)^" + header + rb"$")


def write_mode(qq, cwd, run):
    if os.name != "posix":
        return

    parent = cwd / "nested" / "real"
    parent.mkdir(parents=True)
    (cwd / "linked").symlink_to(parent.relative_to(cwd), target_is_directory=True)
    source = parent / "input.qq"
    final_link = parent / "linked-input.qq"
    target = source.relative_to(cwd)
    final_link.symlink_to(source.name)
    raw = b"main() uint: 7\r\n"
    source.write_bytes(raw)
    formatted = run(qq, "fmt", "--pretty", target)
    assert formatted != raw

    def snapshot():
        st = source.stat()
        return source.read_bytes(), st.st_ino, st.st_mtime_ns, stat.S_IMODE(st.st_mode)

    mode_failures = []
    for spelling, mode, umask in (
        (target, 0o751, 0o077),
        ("linked/input.qq", 0o640, 0o077),
        ("nested/real/../real/input.qq", 0o750, 0o077),
        ("linked/../real/input.qq", 0o700, 0o077),
        (target, 0o440, 0o777),
        (target, 0o4751, 0o077),
    ):
        source.unlink()
        source.write_bytes(raw)
        source.chmod(mode)
        assert not run(qq, "fmt", "--pretty", "-w", spelling, umask=umask)
        expected = mode & 0o777
        written = stat.S_IMODE(source.stat().st_mode)
        if written != expected:
            mode_failures.append(
                f"{spelling} wrote mode {written:#o} (expected {expected:#o})"
            )
        else:
            assert source.read_bytes() == formatted, spelling

    source.unlink()
    source.write_bytes(formatted)
    source.chmod(0o751)
    before = snapshot()
    assert not run(qq, "fmt", "--pretty", "-w", target, umask=0o077)
    assert snapshot() == before

    source.write_bytes(raw)
    before = snapshot()
    assert not run(qq, "fmt", "--pretty", "-w", "linked/" + final_link.name, status=1,
                   message=rb"refusing to write symlink", umask=0o077)
    assert final_link.is_symlink() and final_link.readlink() == Path(source.name)
    assert snapshot() == before
    assert {p.name for p in parent.iterdir()} == {source.name, final_link.name}

    assert not mode_failures, "\n" + "\n".join(mode_failures)


def verify(qq, qqc, cwd):
    source = cwd / "input.qq"
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")

    def run(exe, *args, status=0, message=None, umask=-1):
        p = subprocess.run([exe, *args], cwd=cwd, env=settings, capture_output=True, timeout=20, umask=umask)
        assert p.returncode == status, p
        if message:
            assert b"input.qq" in p.stderr and re.search(message, p.stderr, re.I), p
            p.stderr.decode("utf-8")
        else:
            assert not p.stderr, p
        return p.stdout

    def check(data, message=None):
        source.write_bytes(data)
        for exe in (qq, qqc):
            run(exe, "check", source.name, status=int(bool(message)), message=message)

    interpolation(qq, qqc, cwd, source, run, settings)
    unexpected_character(qq, qqc, source, run)

    # The escaped string contains comment and brace tokens. Only the actual
    # trailing comments disappear in dense mode. All modes preserve the docs.
    crlf = SOURCE.replace(b"\n", b"\r\n")
    check(crlf)
    check(SOURCE)
    for mode in ("--canon", "--pretty", "--dense"):
        source.write_bytes(SOURCE)
        out = run(qq, "fmt", mode, source.name)
        assert out.count(LITERAL) == 1 and out.count(b"/// Preserve docs.") == 1, out
        assert re.search(rb"(?m)^ +_ *= *0\b", out), out
        for comment in (b"// tail", b"// next"):
            assert out.count(comment) == int(mode != "--dense"), out
        check(out)
        assert run(qq, "fmt", mode, source.name) == out
        assert not run(qq, "fmt", mode, "--check", source.name)
        source.write_bytes(crlf)
        assert not run(qq, "fmt", mode, "-w", source.name)
        assert source.read_bytes() == out
        source.write_bytes(b"")
        assert not run(qq, "fmt", mode, source.name)
        unfinished = b'main():\n _ = r"keep // text\n  and   spaces\n'
        source.write_bytes(unfinished)
        assert run(qq, "fmt", mode, source.name) == unfinished

    # Parentheses suppress newlines. Keep word assignments distinct from names
    # in calls, record literals and fresh bindings on the next physical line.
    # Preserve the separator before a new .{...} argument and the tight prefix inside it.
    for data, expected in ((CALLBACKS, 110), (EXPLICIT_RECORD_PREFIX, 61),
                           (GROUPED_GENERIC, 4), (CAST_EQUALITY, 42), (LOGICAL_LINES, 7)):
        for flags in (None, (), ("--canon",), ("--pretty",), ("--dense",)):
            source.write_bytes(data)
            if flags is not None:
                formatted = run(qq, "fmt", *flags, source.name)
                if data == GROUPED_GENERIC and b"Box<uint>>(" not in formatted:
                    raise AssertionError(formatted)
                if data == EXPLICIT_RECORD_PREFIX:
                    shift = b" >> " if flags == ("--pretty",) else b">>"
                    for part in (b"Box<uint>> .{3}", b"Box<uint[8" + shift + b"1]>>",
                                 b"packed Box<Box<uint>> =", b"as const *Box<uint[4]> >p",
                                 b"q.N<nums[1]" + shift + b"bits",
                                 b"p.n<limit.v[3]" + shift + b"bits"):
                        if part not in formatted:
                            raise AssertionError((part, formatted))
                source.write_bytes(formatted)
                assert run(qq, "fmt", *flags, source.name) == formatted
            for exe in (qq, qqc):
                run(exe, "run", "-t", "interp", source.name, status=expected)

    # Columns use original UTF-8 byte offsets, even after a CRLF and a multibyte scalar.
    source.write_bytes("// header\r\n// π\rmain() uint: 1\n".encode())
    for exe in (qq, qqc):
        data = json.loads(run(exe, "check", "--json", source.name, status=1))
        assert [(d["code"], d["line"], d["col"]) for d in data["errors"]] == [("E006", 2, 6)], data

    for raw, message in BAD_INPUTS:
        if raw in BARE_CR:
            check(raw, message)
        else:
            source.write_bytes(raw)
        for flags in ((), ("--check",), ("--dense", "-w")):
            assert not run(qq, "fmt", *flags, source.name, status=1, message=message)
            assert source.read_bytes() == raw, (flags, raw)

    # A failed input must neither poison the next file nor hide its own error.
    good = cwd / "next.qq"
    good.write_bytes(SOURCE)
    original, message = BAD_INPUTS[-1]
    source.write_bytes(original)
    expected = run(qq, "fmt", "--pretty", good.name)
    assert not run(qq, "fmt", "--pretty", "-w", source.name, good.name,
                   status=1, message=message)
    assert source.read_bytes() == original and good.read_bytes() == expected
    write_mode(qq, cwd, run)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq_fmt_source_") as td:
        verify(args.qq.resolve(), args.qqc.resolve(), Path(td))
    print("PASS formatter stability, source diagnostics and multi-file writes")


if __name__ == "__main__":
    main()
