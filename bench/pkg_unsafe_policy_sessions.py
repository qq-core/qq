"""Package policy checks across source edits and persistent sessions."""

import json
import os
import select
import subprocess


def replay(p, edit):
    for entry in ([], ["src/main.qq"]):
        cmd = [p.qq, "serve", *entry]
        with subprocess.Popen(cmd, cwd=p.app, env=p.config, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            try:
                for ok in edit():
                    cold = subprocess.run(cmd, input=b"c\n", cwd=p.app, env=p.config,
                                          capture_output=True, check=True, timeout=10)
                    proc.stdin.write(b"c\n")
                    proc.stdin.flush()
                    if not select.select([proc.stdout], [], [], 10)[0]:
                        raise AssertionError((cmd, "serve timed out"))
                    row = proc.stdout.readline()
                    if row != cold.stdout or json.loads(row)["ok"] != ok:
                        raise AssertionError((cmd, ok, row, cold))
                out, err = proc.communicate(timeout=10)
                if out or err or proc.returncode:
                    raise AssertionError((cmd, proc.returncode, out, err))
            finally:
                if proc.poll() is None:
                    proc.kill()


def sessions(p):
    # This project has no lock file. Its first path grant arrives in a live session.
    lib = p.app / "lib"
    lib.mkdir()
    (lib / "calc.qq").write_text("value() uint: trust { 7 }\n")
    (p.src / "main.qq").write_text("import calc\nmain() uint: calc.value()\n")
    base = 'name="client"\nsrc_dir="lib"\n'
    dep = base + '[deps]\ncalc={path="lib"}\n'
    grant = dep + '["allow-unsafe"]\ncalc=[\n "trust", # explicit grant\n]\n'
    p.doc.write_text(base)
    before = p.doc.stat()

    def edit():
        for text, ok in ((base, True), (dep, False), (grant, True),
                         (grant.replace("trust", "other"), False), (grant, True),
                         (grant.replace("calc=[", "xalc=["), False), (base, True)):
            p.doc.write_text(text)
            os.utime(p.doc, ns=(before.st_atime_ns, before.st_mtime_ns))
            p.both(*(() if ok else ("allow_unsafe",) if "other" in text else ("[allow-unsafe]",)))
            yield ok
    replay(p, edit)


def shrink(p):
    # Reusing a prefix must discard grants for modules outside the new graph.
    for name in "calc", "other":
        p.package(name, "value() uint: 7\n")
    p.doc.write_text('[deps]\ncalc="1.0.0"\nother="1.0.0"\n')
    p.run("sync")
    src = p.src / "main.qq"
    src.write_text("main() uint: 0\n")

    def edit():
        for names in (["calc", "other"], ["calc"], [], ["other", "calc"], ["other"]):
            imports = "".join(f"import {n}\n" for n in names)
            expr = "+".join(f"{n}.value()" for n in names) or "0"
            src.write_text(f"{imports}main() uint: {expr}\n")
            yield True
    replay(p, edit)


def snapshots(p):
    dep = p.package("calc", 'value() uint: "trust { extern }".len\n')
    extra = dep / "src/extra.qq"
    dirty = '_unused<T>(x T) T: trust { x }\n'
    clean = dirty.replace('trust { x }', 'x'.ljust(11))
    extra.write_text(dirty)
    base = 'name="client"\n[deps]\ncalc={path="../registry/dist/calc"}\n'
    (p.src / "main.qq").write_text("import calc\nmain() uint: calc.value()\n")
    p.doc.write_text(base)
    deny = ("calc", "trust", "_unused", "[allow-unsafe]")
    p.run("sync", fail=deny)
    grant = '[allow-unsafe]\ncalc=["trust"]\n'
    p.doc.write_text(base + grant)
    p.run("sync")
    pin = p.pin.read_bytes()
    (dep / "src/lib.qq").write_text("changed() uint: 0\n")
    p.both("E108", "value")
    p.run("sync", "--locked", fail=("drift:calc",))
    (dep / "src/lib.qq").write_text("value() uint: 8\n")
    p.doc.write_text(base)
    before = extra.stat()

    def edit():
        # Recheck the loaded path's unused modules even if the lock and timestamps match.
        for text in (clean, dirty, clean):
            extra.write_text(text)
            os.utime(extra, ns=(before.st_atime_ns, before.st_mtime_ns))
            p.both(*(() if text == clean else deny))
            yield text == clean
    replay(p, edit)
    if p.pin.read_bytes() != pin:
        raise AssertionError("replaying source edits changed qq.lock")

    # With no manifest path, use the pinned copy, including its unused modules.
    p.doc.write_text('name="client"\n')
    p.pin.write_text(p.pin.read_text().replace('"mem trust"', '"pure"'))
    p.both(*deny)
    (next((p.cache / "sha256").iterdir()) / "src/extra.qq").write_text("")
    p.both("integrity")
