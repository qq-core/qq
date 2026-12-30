#!/usr/bin/env python3
"""Check that a temporary view gets the repair for the way it is retained."""

import argparse
import json
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
IMPORT = "import std/str\n"
SAVE = IMPORT + 'mut saved str = ""\nsave(s str) uses state: saved=s\n'
CALL = "bad() uses alloc state: "
TEMP = 'str.buf_from("x")'
GLOBAL = "this argument borrows a temporary owner. Pass data with global lifetime or have the callee make an owned copy"
NOTE = "this call may store the view in a global"
LOCAL = "cannot keep a view of a temporary owner (bind the owner first)"
LOCAL_SAVE = IMPORT + "struct Saved: s str\nsave(dst *Saved, s str): dst.s=s\n"

GLOBAL_CASES = (
    SAVE + CALL + f"~save(@{TEMP})\n",
    SAVE + "relay(s str) uses state: save(s)\n" + CALL + f"~relay(@{TEMP}.as_str())\n",
    SAVE + "struct Sink: n uint\nSink.put(s str) uses state: saved=s\n"
    + f"bad() uses alloc state:\n sink=Sink{{0}}\n ~sink.put(@{TEMP})\n",
    SAVE + "iface Sink: put(s str) uses state\nstruct Saver: n uint\nSaver.put(s str) uses state: saved=s\n"
    + f"bad() uses alloc state:\n saver=Saver{{0}}\n s Sink=&saver\n ~s.put(@{TEMP})\n",
    SAVE + f"bad() uses alloc state:\n f=save\n ~f(@{TEMP})\n",
    SAVE + "bad() uses alloc state:\n f Fn(str) void uses state = |v| { saved=v }\n"
    + f" ~f(@{TEMP})\n",
    IMPORT + 'mut first str=""\nmut second str=""\n'
    + "save(left,right str) uses state:\n first=left\n second=right\n"
    + CALL + f'~save(right=@{TEMP},left=@str.buf_from("y"))\n',
)


def sites(marked):
    found = {"@": [], "~": []}
    source = []
    for line, row in enumerate(marked.splitlines(), 1):
        stripped = ""
        for char in row:
            if char in found:
                found[char].append((line, len(stripped) + 1))
            else:
                stripped += char
        source.append(stripped)
    return "\n".join(source) + "\n", found["@"], found["~"]


def check(driver, source):
    def run(marked, *flags, msg=None, note=None, prior=None):
        text, primaries, origins = sites(marked)
        source.write_text(text, encoding="utf-8")
        args = [driver, "check", "--no-cache", *flags, source.name]
        proc = subprocess.run([*args, "--json"], cwd=source.parent, text=True,
                              env={"QQ_STD": str(ROOT / "std")}, capture_output=True, timeout=30)
        payload = json.loads(proc.stdout)
        errors = payload.get("errors", [])
        if proc.returncode != bool(primaries) or payload["ok"] != (not primaries):
            raise AssertionError((driver.name, text, proc.returncode, payload, proc.stderr))
        if prior:
            if not errors or errors[0]["code"] != prior:
                raise AssertionError((driver.name, text, errors))
            errors = errors[1:]
        expected = [{"code": "E122", "file": source.name, "line": line, "col": col, "msg": msg}
                    for line, col in primaries]
        for row, origin in zip(expected, origins * len(expected)):
            line, col = origin
            row["origin"] = {"file": source.name, "line": line, "col": col, "reason": note, "chain": []}
        for row in errors:
            row.pop("level", None)
        if errors != expected:
            raise AssertionError((driver.name, text, errors, expected))
        if not flags and origins:
            plain = subprocess.run(args, cwd=source.parent, text=True, env={"QQ_STD": str(ROOT / "std")},
                                   capture_output=True, timeout=30)
            log = plain.stdout + plain.stderr
            lines = [s for s in log.splitlines() if ": error[E122]: " in s or ": note: " in s]
            want = []
            for (ln, col), (ol, oc) in zip(primaries, origins * len(primaries)):
                want.append(f"{source.name}:{ln}:{col}: error[E122]: {msg}")
                want.append(f"{source.name}:{ol}:{oc}: note: {note}")
            if plain.returncode != 1 or lines != want:
                raise AssertionError((driver.name, text, plain.returncode, want, log))

    for flags in ((), ("--safety-cfg-shadow",)):
        for source_text in GLOBAL_CASES:
            run(source_text, *flags, msg=GLOBAL, note=NOTE)
        run(SAVE + f'bad() uses alloc state:\n b={TEMP}\n @save(~b)\n', *flags,
            msg="call may store a local reference in a global (pass a value or borrow global data)",
            note="argument 1 borrows local data")
        run(LOCAL_SAVE + f'bad() uint uses alloc:\n dst=Saved{{""}}\n save(&dst,@{TEMP})\n dst.s.len\n',
            *flags, msg=LOCAL)
        run(LOCAL_SAVE + f'ok() uint uses alloc:\n b={TEMP}\n dst=Saved{{""}}\n save(&dst,b)\n dst.s.len\n', *flags)
        run(SAVE + 'ok() uses state: save("static data")\n', *flags)
        run(IMPORT + "mut saved byte[16]\nsave(s str) uses state:\n n=if s.len<16: s.len else: 16\n"
            + f' for i..n: saved[i]=s[i]\nok() uses alloc state: save({TEMP})\n', *flags)
        run(IMPORT + f'read(s str) uint: s.len\nok() uint uses alloc: read({TEMP})\n', *flags)

    iface = "iface Sink: put(tag uint,p *uint) uses state\nf(s Sink) uses state:\n n=1\n"
    hint = "interface method may store a local reference in a global (pass a value or borrow global data)"
    first = "argument 1 borrows local data"
    via_param = "cannot store reference to local stack variable into dereferenced parameter (dangling pointer)"
    for flags in ((), ("--safety-cfg-shadow",)):
        run(iface + " @s.put(p=~&n,tag=1)\n", *flags, msg=hint, note=first)
        run(iface + " @s.put(tag=1,\n  p=~&n)\n", *flags, msg=hint, note="argument 2 borrows local data")
        run(iface.replace(" uses state", "") + " @s.put(tag=1,p=&n)\n", *flags, msg=via_param)
    # Keep the first written origin even when both arguments escape.
    run(iface.replace("tag uint", "tag *uint") + " m=2\n @s.put(p=~&n,tag=&m)\n", msg=hint, note=first)
    # A preceding type error disables the usual diagnostic batch.
    run('bad() uint: "x"\n' + iface + " @s.put(p=~&n,tag=1)\n", msg=hint, note=first, prior="E116")
    # An unbound argument has no proven global effect.
    run(iface + " @s.put(tag=1,bad=&n)\n", msg=via_param, prior="E121")
    stable = iface.replace("s Sink", "s Sink,stable *uint")
    run(stable + " @s.put(p=stable,p=&n)\n", msg=via_param, prior="E121")
    run(stable + " @s.put(tag=1,p=stable,&n)\n", msg=via_param, prior="E111")
    run(stable.replace("tag uint", "tag *uint") + " @s.put(bad=stable,tag=~&n)\n",
        msg=hint, note="argument 2 borrows local data", prior="E121")
    # A slot outside the effect mask gives no evidence of a global store.
    names = [f"a{i}" for i in range(63)]
    wide = iface.replace(" uses state", "").replace("tag uint", ",".join(names) + " uint")
    run(wide + " @s.put(p=&n," + ",".join(f"{k}=0" for k in names) + ")\n", msg=via_param)
    # A known method can store both the receiver and its argument.
    run("iface Sink: put(p *uint) uses state\nmut a ?*uint\nmut b ?*uint\nstruct Wrapper: r uint\n"
        "Wrapper.put(p *uint) uses state { a=&r; b=p }\n"
        "f() uses state:\n w=Wrapper{1}\n s Sink=&w\n n=2\n @s.put(&n)\n",
        msg="interface method may store a reference to the local receiver in a global "
            "(use a global receiver or copy the data)")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-retaining-temporary-") as tmp:
        source = Path(tmp) / "main.qq"
        for driver in (args.qqc, args.qq):
            check(driver.resolve(), source)
    print("PASS paired E122 temporary views and interface argument origins")


if __name__ == "__main__":
    main()
