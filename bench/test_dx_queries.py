#!/usr/bin/env python3
"""Check SDK path rendering and the documented frames queries as one CLI session."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
FRAMES = "examples/frames.qq"


def check(qq, seed=None):
    def run(*args, stdin="", code=0):
        r = subprocess.run([qq, *args], input=stdin, text=True, capture_output=True, timeout=30,
                           cwd=ROOT, env=dict(os.environ, QQ_STD=str(ROOT / "std")))
        if r.returncode != code or r.stderr:
            raise AssertionError((args, r.returncode, r.stdout[:500], r.stderr))
        return r.stdout

    def query(*args, code=0):
        raw = run(*args, "--json", code=code)
        assert str(ROOT / "std") not in raw, (args, raw[:400])
        return json.loads(raw)

    script = "c\nx decode -b 512\nownership decode\nimpact decode --tests\n"
    replies = list(map(json.loads, run("serve", FRAMES, stdin=script).splitlines()))
    assert len(replies) == 4 and all(r["ok"] for r in replies), replies
    assert replies[2]["name"] == "frames.decode"
    assert "decode" in run("view", "--flow", "decode", FRAMES)
    assert query("ownership", "decode", "--full", FRAMES)["file"] == FRAMES
    assert query("cost", "--fn", "decode", FRAMES)["functions"][0]["name"] == "frames.decode"
    tests = query("impact", "decode", "--tests", FRAMES)
    affected = query("test", "-t", "interp", "--affected", "decode", FRAMES)
    assert tests == replies[3]["out"] and len(tests) == affected["passed"] > 0
    assert query("impact", "str_hex.decode", FRAMES)[0]["file"] == "std/str.qq"

    both = query("sym", "decode", FRAMES)
    assert [row["file"] for row in both] == [FRAMES, "std/str_hex.qq"]
    assert query("sym", "frames.decode", FRAMES) == both[0]
    ctx = query("context", "decode", FRAMES)
    refs = query("refs", "decode", FRAMES)
    assert ctx["sym"] == both and ctx["refs"] == refs
    assert any(r["file"] == "std/str.qq" for r in refs)
    assert any(r["file"].startswith("std/") for r in query("audit", FRAMES)["items"])
    assert [m["file"] for m in query("std", "str", "std/bytes.qq")["modules"]] == ["std/str.qq", "std/bytes.qq"]
    for module, code in (("absent_qq_sdk_module", 1), ("../invalid", 2)):
        error = query("std", module, code=code)
        assert not error["ok"] and error["err"] and error["query"] == module

    with tempfile.TemporaryDirectory() as temp:
        flow = Path(temp) / "flow.qq"
        source = """read(mode uint) uint!early|retry:
 if mode==0: fail early
 if mode==1: fail retry
 7

choose(mode uint) uint:
 value=read(mode) !early:
  return 11 // !_: the wildcard header is on a different row
 !retry:
  return 13
 value
"""
        expected = """flowchart TD
  b0{"choose · L7 · branch"}
  b0 --> b2
  b0 --> b3
  b2(["L8 · return"])
  b3{"L9 · branch"}
  b3 --> b4
  b3 --> b5
  b4(["L10 · return"])
  b5["L7"]
  b5 --> b1
  b1(["L11 · return"])
"""
        for header in ("!retry:", "!_:", "!_ as failure:"):
            for eol in ("\n", "\r\n"):
                program = source.replace("\n !retry:", "\n " + header)
                flow.write_bytes(program.replace("\n", eol).encode("utf-8"))
                diagram = run("view", "--flow", "choose", str(flow))
                if diagram != expected:
                    raise AssertionError((header, eol, diagram))

        file = Path(temp).resolve() / "std" / "local.qq"
        file.parent.mkdir()
        file.write_text("here() uint: _live()\n_live() uint: 1\n_dead() uint: 2\n"
                        '_tested() uint: 3\ntest "helper": assert(_tested()==3)\n', encoding="utf-8")
        assert query("sym", "here", str(file))["file"] == str(file)
        # Bare root queries stay unaffected by transitively loaded stdlib methods,
        # while genuine ambiguity in user modules still errors.
        clash = Path(temp).resolve() / "clash.qq"
        clash.write_text(
            "import std/str\n"
            "struct A: x uint\nA.pick() uint: x\n"
            "struct B: x uint\nB.pick() uint: x\n"
            "swap(a, b *uint) { t = *a; *a = *b; *b = t }\n"
            "use_swap(b *str.Buf) uses alloc { b.push(\"x\"); x = 1; y = 2; swap(&x, &y) }\n"
            'test "swap":\n use buf = str.buf_new()\n use_swap(&buf)\n assert(buf.len == 1)\n',
            encoding="utf-8",
        )
        assert query("ownership", "swap", str(clash))["name"] == "clash.swap"
        assert query("cost", "--fn", "swap", str(clash))["functions"][0]["name"] == "clash.swap"
        assert [row["name"] for row in query("impact", "swap", str(clash))] == ["clash.use_swap", "swap"]
        assert "ambiguous" in query("ownership", "pick", str(clash), code=1)["err"]
        assert "ambiguous" in query("impact", "pick", str(clash), code=1)["err"]
        cleanup = Path(temp) / "cleanup.qq"
        cleanup.write_text("struct _Item: n uint\n_Item._release(): n=0\n_Item.close(): _release()\n"
                           "struct Wrap: item ?_Item\nstruct _Spare: n uint\n_Spare.close(): n=0\n"
                           "_unused():\n s ?_Spare=_Spare{n=1}\n _=s!=none\n"
                           "main():\n w=Wrap{item=_Item{n=1}}\n _=w.item!=none\n", encoding="utf-8")
        live_cleanup = "dead(2): cleanup._Spare.close cleanup._unused"
        # Directory spelling never decides which modules count as the SDK.
        for tool in (qq, seed) if seed else (qq,):
            for path, dead, *flags in ((file, "dead(1): local._dead"), (ROOT / "std/math.qq", None),
                                      (cleanup, live_cleanup),
                                      (cleanup, live_cleanup, "--safety-cfg-cutover")):
                r = subprocess.run([tool, "check", "--dead", "--json", *flags, path], cwd=temp,
                                   env=dict(os.environ, QQ_STD=str(ROOT / "std")),
                                   capture_output=True, text=True, timeout=30)
                assert r.returncode == 0 and not r.stderr, r
                result = json.loads(r.stdout)
                assert result["ok"] and result.get("dead") == dead, (tool, path, result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path)
    args = parser.parse_args()
    check(args.qq.resolve(), args.qqc.resolve() if args.qqc else None)
    print("Frames and SDK query checks passed")
