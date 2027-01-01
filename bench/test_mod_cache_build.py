#!/usr/bin/env python3
"""Run cached Linux executable builds against fresh checking and emission."""

import argparse
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile

from test_mod_cache_bundle import ROOT, require


PROVIDER = 'offset() uint:\n n=0\n if "on"=="on": n=1\n n\n'
ENTRY = "import core\nmain() uint: core.offset()\n"


def change(path, text):
    path.write_text(text, encoding="utf-8")
    os.utime(path, ns=(0, 0))


class Build:
    def __init__(self, root, compiler):
        self.root, self.compiler = root, compiler
        self.main, self.core = root / "main.qq", root / "core.qq"
        self.cache, self.out = root / "cache", root / "app"
        self.settings = {"PATH": "", "HOME": str(root), "QQ_STD": str(ROOT / "std"),
                         "QQ_CACHE_DIR": str(self.cache)}
        change(self.main, ENTRY)
        change(self.core, PROVIDER)

    def call(self, command, settings):
        return subprocess.run(command, cwd=self.root, env=settings, capture_output=True, timeout=30)

    def build(self, enabled, *flags):
        self.out.unlink(missing_ok=True)
        settings = dict(self.settings, QQ_NO_CACHE="0" if enabled else "1")
        result = self.call([self.compiler, "build", "--release", "-t", "x86_64-linux", *flags,
                            "-o", self.out, self.main.name], settings)
        build = result.returncode, result.stdout, result.stderr
        if result.returncode:
            require(not self.out.exists(), "a failed build produced an executable")
            return build, None, None
        run = self.call([self.out], settings)
        return build, self.out.read_bytes(), (run.returncode, run.stdout, run.stderr)

    def compare(self, *flags, status=0, exit_code=None, trap=None):
        fresh, cached = self.build(False, *flags), self.build(True, *flags)
        require(fresh[0] == cached[0] and fresh[0][0] == status, (fresh[0], cached[0]))
        require(fresh[1] == cached[1], "different executable bytes after replay")
        require(fresh[2] == cached[2], (fresh[2], cached[2]))
        if exit_code is not None:
            require(fresh[2][0] == exit_code, fresh[2])
        if trap is not None:
            require(trap in fresh[2][2], fresh[2])
        return cached

    def records(self, pin=False, *, cache=None):
        directory = self.cache if cache is None else cache
        paths = sorted(p for p in directory.rglob("*") if p.suffix in (".graph", ".qmi"))
        if pin:
            for p in paths:
                os.utime(p, ns=(0, 0))
        return {p: (p.stat().st_ino, p.stat().st_mtime_ns) for p in paths}

    def local_read(self):
        change(self.main, "import core\nmain() uint:\n a uint[2]=[5,9]\n a[core.pick(0,1)]\n")
        source = "pick(n,next uint) uint: n+1\n"
        change(self.core, source)
        self.compare(exit_code=9)
        seed = self.records(pin=True)
        require(len(seed) == 3, "missing checked records")
        change(self.core, source.replace("n+1", "next+1"))
        self.compare(exit_code=1, trap=b"qq trap 0x05 (bounds) at main.qq:4")
        require(self.records() == seed, "changing the local read replaced the checked graph")
        change(self.core, source.replace("n+1", "next-1"))
        self.compare(exit_code=5)
        require(self.records() != seed, "a second edit kept the checked graph")

    def boolean(self):
        change(self.main, "import core\nmain() uint:\n a uint[2]=[5,9]\n a[core.pick(true)]\n")
        source = "pick(x bool) uint: if x==true: 1 else: 2\n"
        change(self.core, source)
        self.compare(exit_code=9)
        seed = self.records(pin=True)
        require(len(seed) == 3, "missing checked records")
        change(self.core, source.replace("true", "false"))
        self.compare(exit_code=1, trap=b"qq trap 0x05 (bounds) at main.qq:4")
        require(self.records() == seed, "a Boolean edit replaced the checked graph")
        change(self.core, source)
        self.compare(exit_code=9)
        require(self.records() == seed, "reversing a Boolean edit replaced the checked graph")

        pair = "pick(x bool) uint: if x==true: 1 elif x==false: 2 else: 0\n"
        change(self.core, pair)
        self.compare(exit_code=9)
        seed = self.records(pin=True)
        change(self.core, pair.replace("==true", "==false", 1).replace("==false: 2", "==true: 2"))
        self.compare(exit_code=1, trap=b"qq trap 0x05 (bounds) at main.qq:4")
        require(self.records() != seed, "two opposite width changes kept the checked graph")

    def scalar_casts(self):
        change(self.main, "import core\nmain() uint:\n a uint[2]=[5,9]\n a[core.offset()]\n")
        source = "offset() uint:\n n=256\n (n as byte) as uint\n"
        change(self.core, source)
        self.compare(exit_code=5)
        seed = self.records(pin=True)
        require(len(seed) == 3, "missing checked records")
        bounds = b"qq trap 0x05 (bounds) at main.qq:4"
        change(self.core, source.replace("256", "260"))
        self.compare(exit_code=1, trap=bounds)
        require(self.records() == seed, "changed cast operand replaced the checked graph")
        change(self.core, source.replace("byte", "half"))
        self.compare(exit_code=1, trap=bounds)
        require(self.records() != seed, "changed cast target kept the checked graph")

    def replay(self):
        # An unchecked stale return summary would elide the consumer's bounds check.
        change(self.main, "import core\nmain() uint:\n a uint[2]=[5,9]\n a[core.offset()-1]\n")
        self.compare(exit_code=5)
        seed = self.records(pin=True)
        require(len(seed) == 3, "expected a graph and two module records")
        self.compare(exit_code=5)
        require(self.records() == seed, "unchanged build refreshed its records")
        change(self.core, PROVIDER.replace('"on"=="on"', '"no"=="on"'))
        self.compare(exit_code=1, trap=b"qq trap 0x05 (bounds) at main.qq:4")
        require(self.records() == seed, "edited build did not replay the checked records")

        source = "const K=8\noffset() uint:\n x=1\n y=8\n x+(y&0)\n"
        change(self.core, source)
        self.compare(exit_code=5)
        seed = self.records(pin=True)
        require(len(seed) == 3, "expected three checked records")
        for name in ("y", "z", "x", "K"):
            change(self.core, source.replace(" x+", f" {name}+"))
            if name == "z":
                diagnostics, _, _ = self.compare(status=1)
                require(b"E108" in diagnostics[2], diagnostics)
            elif name == "x":
                self.compare(exit_code=5)
            else:
                cached = self.compare(exit_code=1, trap=b"qq trap 0x05 (bounds) at main.qq:4")
                require(self.build(False, "--verify-output") == cached, "changed read produced a different image")
            require((self.records() == seed) == (name != "K"), f"unexpected checked generation after reading {name}")

    def fallback(self):
        self.compare(exit_code=1)
        seed = self.records(pin=True)
        change(self.core, PROVIDER.replace("n=1", "n=2"))
        self.compare(exit_code=2)
        numeric = self.records(pin=True)
        require(numeric.keys() == seed.keys() and numeric != seed,
                "an unadmitted numeric edit reused the checked generation")
        change(self.core, PROVIDER.replace("n=1", "n=z"))
        result, _, _ = self.compare(status=1)
        require(b"E108" in result[2] and b"undefined identifier 'z'" in result[2], result)
        require(self.records() == numeric, "failed checking changed the prior cache generation")
        change(self.core, 'offset() uint: "two".len\n')
        self.compare(exit_code=3)
        seed = self.records(pin=True)
        change(self.core, 'offset() uint: "four".len\n')
        self.compare(exit_code=4)
        require(self.records() != seed, "a folded literal length reused the checked generation")

    def cleanup_sites(self):
        change(self.main, "import core\nmain() uint: core.keep()\n")
        source = """pick(x bool,c byte,other bool) uint: if x!=true: 10 elif c>'a': 10 else: 1
label() str: "x"
struct Leaf: n uint
Leaf.close():
 a uint[3]=[1,2,3]
 n=a[pick(true,'a',false)+label().len]
struct Pair: leaf Leaf
get(x,y uint) uint: x+y
keep() uint:
 use v=Pair{leaf=Leaf{n=2}}
 get(v.leaf.n,3)
"""
        change(self.core, source)
        self.compare(exit_code=5)
        seed = self.records(pin=True)
        require(len(seed) == 3, "missing checked cleanup records")
        edits = (("else: 1", "else: 10"), ("true", "false"),
                 ("'a'", r"'\n'"), (">", ">="), ("x!", "other!"), ('"x"', '"xx"'))
        for old, new in edits:
            change(self.core, source.replace(old, new, 1))
            self.compare(exit_code=1, trap=b"qq trap 0x05 (bounds) at core.qq:6")
            require(self.records() == seed, "a shifted argument offset displaced an unchanged cleanup site")
        change(self.core, source.replace("leaf=Leaf{n=2}", "leaf=Leaf{n=20}"))
        self.compare(exit_code=23)
        require(self.records() != seed, "an edit inside the owning body reused the cleanup graph")

    def literal_width(self):
        change(self.main, """import core
main() uint:
 a uint[4]=[7,11,13,17]
 a[core.pick(core.label().len)]
""")
        source = 'label() str: "ab"\npick(i uint) uint: i\n'
        change(self.core, source)
        self.compare(exit_code=13)
        seed = self.records(pin=True)
        require(len(seed) == 3, f"expected three checked records, found {len(seed)}")

        for text, code, trap in (("", 7, None), ("abcdef", 1, b"qq trap 0x05 (bounds) at main.qq:4"),
                                 ("ab", 13, None)):
            change(self.core, source.replace('"ab"', f'"{text}"'))
            result = self.compare(exit_code=code, trap=trap)
            require(self.records() == seed, "single string edit refreshed the checked generation")
            require(self.build(False, "--verify-output") == result, "verified program differs after a string edit")

        # A wider string moves the second argument without changing its value.
        source = source.replace('"ab"', 'select("ab", 0)') + 'select(s str, i uint) str: if i==0: s else: "xxxx"\n'
        change(self.core, source)
        self.compare(exit_code=13)
        seed = self.records(pin=True)
        wider = source.replace('"ab"', '"abc"')
        change(self.core, wider)
        result = self.compare(exit_code=17)
        require(self.records() == seed, "a shifted argument replaced the checked generation")
        require(self.build(False, "--verify-output") == result,
                "verified program differs after moving a source position")

        change(self.core, wider.replace(", 0)", ", 1)"))
        result = self.compare(exit_code=1, trap=b"qq trap 0x05 (bounds) at main.qq:4")
        require(self.records() != seed, "a second edit reused the original checked generation")
        require(self.build(False, "--verify-output") == result,
                "verified program differs after changing a shifted argument")

    def branches(self):
        change(self.main, """import core
main() uint:
 a uint[4]=[7,11,13,17]
 a[core.name(.green).len]
""")
        source = """enum Color: red,green,blue
name(c Color) str:
 if c==.red: "r"
 elif c in .green,.blue: "ok"
 else: ""
"""
        change(self.core, source)
        self.compare(exit_code=13)
        seed = self.records(pin=True)
        require(len(seed) == 3, "missing checked records")
        for text, code, trap in (("go", 13, None), ("", 7, None), ("green", 1, b"qq trap 0x05 (bounds) at main.qq:4"),
                                 ("ok", 13, None)):
            change(self.core, source.replace('"ok"', f'"{text}"'))
            cached = self.compare(exit_code=code, trap=trap)
            require(self.build(False, "--verify-output") == cached, "verified branch result differs")
            require(self.records() == seed, "changed branch literal replaced the checked graph")

        # Aggregate equality can allocate a helper during lowering.
        change(self.main, """import core
main() uint:
 p=core.Pair{lo=3 hi=5}
 core.name(.green,p,p).len
""")
        aggregate = """struct Pair: lo,hi uint
enum Color: red,green
name(c Color,a,b Pair) str:
 if c==.red: ""
 elif a==b: "ok"
 else: "x"
"""
        change(self.core, aggregate)
        self.compare(exit_code=2)
        seed = self.records(pin=True)
        change(self.core, aggregate.replace('"ok"', '"go"'))
        cached = self.compare(exit_code=2)
        require(self.build(False, "--verify-output") == cached, "aggregate branch result differs")
        require(self.records() != seed, "aggregate comparison reused the checked graph")

        self.return_facts()

    def return_facts(self):
        # Unrelated typed errors require a checked literal edit. A changed
        # relation to the parameter can bring back the caller's check.
        change(self.main, """import core
read(n uint) uint!bad(uint): fail bad(n)
limit(k,n uint) uint req k<=n: k
main() uint uses io:
 n=read(os.argc()) catch bad(v): v
 a uint[2]=[5,9]
 a[limit(core.pick(n),n)]
""")
        previous = self.records()
        source = "pick(n uint) uint: if n<2: 0 else: 2\n"
        change(self.core, source)
        self.compare(exit_code=5)
        seed = self.records(pin=True)
        require(any(p.suffix == ".graph" for p in seed.keys() - previous.keys()), "missing checked graph")
        for bound, code, trap in (("1", 1, b"(req)"), ("3", 5, None), ("2", 5, None)):
            change(self.core, source.replace("<2", "<" + bound))
            cached = self.compare(exit_code=code, trap=trap)
            require(self.build(False, "--verify-output") == cached, "verified return facts differ")
            require(self.records() == seed, "changing a scalar condition replaced the checked graph")

    def resized_locations(self):
        change(self.main, "import core\nmain() uint: core.locations()+core.label().len\n")
        source = """label() str: "ab"
enum Choice: first second
const MARK=8
choose(c Choice) uint:
 match c:
  Choice.first: 7
  Choice.second: 9
classify(n uint) uint: match n { MARK: 1, 10..=12: 2, _: 3 }
lookup(n uint) uint!missing:
 if n==0: fail missing
 n
recover(n uint) uint:
 value=lookup(n) catch { _: 6 }
 value
locations() uint: choose(.first)+classify(10)+recover(0)
"""
        change(self.core, source)
        self.compare(exit_code=17)
        seed = self.records(pin=True)
        require(len(seed) == 3, "expected a graph and two module records")
        for value in ("abcdef", "", "ab"):
            change(self.core, source.replace('"ab"', f'"{value}"'))
            result = self.compare(exit_code=15 + len(value))
            require(self.records() == seed, "moved token offsets refreshed the checked generation")
            require(self.build(False, "--verify-output") == result,
                    "verified output differs after moving token offsets")

        change(self.core, source.replace("10..=12", "11..=12"))
        result = self.compare(exit_code=18)
        require(self.records() != seed, "changed range bounds reused the checked generation")
        require(self.build(False, "--verify-output") == result, "verified output differs after a range edit")

    def location_undo(self):
        source = ROOT / "selfhost/src/mod_cache_offsets_test.qq"
        result = self.call([self.compiler, "test", "--release", "--no-cache", "-t", "x86_64-linux", source],
                           self.settings)
        require(result.returncode == 0, (result.stdout, result.stderr))

    def source_sites(self):
        change(self.main, "import core\nmain() uint: core.offset()\n")
        source = "offset() uint:\n assert(false)\n 1\n"
        change(self.core, source)
        self.compare(exit_code=1, trap=b"qq trap 0x01 (assert) at core.qq:2")
        seed = self.records(pin=True)
        change(self.core, source.replace(" assert", "\n assert"))
        result = self.compare(exit_code=1, trap=b"qq trap 0x01 (assert) at core.qq:3")
        require(self.records() != seed, "a source location edit reused the old native snapshot")
        require(self.build(False, "--verify-output") == result, "verified build differs from the cached build")

    def view_sites(self):
        change(self.main, """import core
main() uint uses alloc:
 x f64=1.0
 x++
 a=core.Pair{n=core.read()}
 b=core.Pair{n=4}
 if str.buf_from("left")=="left"&&str.buf_from("a") in "b","a":
  if x!=2.0: return 6
  if a==b: return 7
  return 9
 0
""")
        source = "struct Pair: n uint\nread() uint: 4\n"
        change(self.core, source)
        self.compare(exit_code=7)
        seed = self.records(pin=True)
        require(sum(p.suffix == ".graph" for p in seed) == 1, "missing checked view graph")
        change(self.core, source.replace(": 4", ": 5"))
        self.compare(exit_code=9)
        require(self.records() == seed, "unrelated literal edit lost the checked view sites")

    def aggregate_helper_order(self):
        # The edited comparison can change which synthesized helper is allocated first.
        change(self.main, """import core
main() uint uses io:
 n=os.argc()
 a=core.A{lo=n}
 b=core.A{lo=1}
 c=core.B{lo=n hi=n+1}
 d=core.B{lo=1 hi=3}
 (if core.step(a,b,c,d): 1 else: 2)+(if core.hold(a,b,c,d): 4 else: 8)
""")
        source = """struct A: lo uint
struct B: lo,hi uint
step(a,b A,c,d B) bool: a==b
hold(a,b A,c,d B) bool:
 q=a==b
 r=c==d
 q!=r
"""
        change(self.core, source)
        self.compare(exit_code=5)
        seed = self.records(pin=True)
        require(sum(path.suffix == ".graph" for path in seed) == 1, "expected one graph record")
        require(sum(path.suffix == ".qmi" for path in seed) >= 2, "expected at least two module records")
        self.compare(exit_code=5)
        require(self.records() == seed, "a replay refreshed the checked generation")
        change(self.core, source.replace("bool: a==b", "bool: c==d"))
        result = self.compare(exit_code=6)
        require(self.records() != seed, "changed helper order reused the checked generation")
        require(self.build(False, "--verify-output") == result, "verified build differs from the cached build")

    def implicit_callers(self):
        change(self.main, "main() uint:\n a uint[2]=[5,9]\n a[core.offset()-1]\n")
        self.compare(exit_code=5)
        seed = self.records(pin=True)
        require(len(seed) == 3, "expected a graph and two module records")
        change(self.core, PROVIDER.replace('"on"=="on"', '"no"=="on"'))
        self.compare(exit_code=1, trap=b"qq trap 0x05 (bounds) at main.qq:3")
        require(self.records() == seed, "a replay refreshed the checked generation")

    def interfaces(self):
        entry = ("import core\nmain() uint:\n p=core.Pair{a=11 b=12}\n"
                 " p.a+core.Pair.size+(core.Mode.on as uint)+core.K+core.width<uint>()\n")
        core = "struct Pair: a,b uint\nenum Mode: off on\nconst K=5\nwidth<T>() uint: T.size\n"
        change(self.main, entry)
        change(self.core, core)
        self.compare(exit_code=41)
        updates = (("a,b uint", "c,a,b uint", 49), ("off on", "on off", 48), ("K=5", "K=8", 51))
        for old, new, answer in updates:
            records = self.records(pin=True)
            core = core.replace(old, new)
            change(self.core, core)
            self.compare(exit_code=answer)
            require(self.records() != records, "an interface change reused the checked generation")
        records = self.records(pin=True)
        change(self.main, entry.replace("width<uint>", "width<byte>"))
        self.compare(exit_code=44)
        require(self.records() != records, "an interface change reused the checked generation")

    def damaged(self):
        self.compare(exit_code=1)
        original = {p: p.read_bytes() for p in self.records()}
        require(len(original) == 3, "expected three records before checking truncated records")
        for path, contents in original.items():
            path.write_bytes(contents[: len(contents) // 2])
            self.compare(exit_code=1)
            require(path.read_bytes() == contents, f"damaged {path.suffix} survived fallback")
        second = self.root / "second"
        self.settings["QQ_CACHE_DIR"] = str(second)
        self.compare(exit_code=1)
        require({p.relative_to(self.cache): data for p, data in original.items()} == {
            p.relative_to(second): p.read_bytes() for p in self.records(cache=second)
        }, "cold checked records were not deterministic")

    def timed_payload(self):
        # Reach the work threshold for recording visits without requesting an executable image.
        change(self.main, 'import core\nmain() uint uses io:\n n=os.argc()\n' + ' n=n^3\n' * 512
               + ' read(n) catch bad(v): v\nread(n uint) uint!bad(uint):\n'
                 ' if core.accepts("green"): fail bad(n+70)\n 97\n')
        change(self.core, 'accepts(s str) bool: s in "red","green"\n')
        fresh = self.build(False, "--mir", "--verify-output")
        timed = self.build(True, "--mir", "--timings")
        require(timed[0][0] == 0 and b"mir: " in timed[0][2] and timed[1:] == fresh[1:], timed[0])
        require(timed[2] == (71, b"", b""), timed[2])
        visits = list(self.cache.rglob("*.xpayload"))
        require(len(visits) == 1 and visits[0].stat().st_size, "timed MIR lost its payload visits")
        require(not list(self.cache.rglob("*.x64image")), "timed MIR saved an executable image")
        record, = visits
        original = record.read_bytes()
        os.utime(record, ns=(0, 0))
        repeated = self.build(True, "--mir", "--timings")
        require(repeated[0][0] == 0 and repeated[1:] == fresh[1:], repeated[0])
        require(record.stat().st_mtime_ns == 0, "repeated emission replaced valid payload visits")
        record.write_bytes(original[:-1])
        self.compare(exit_code=71)
        require(record.read_bytes() == original, "direct emission did not restore incomplete payload visits")

    def image_and_flags(self):
        compiler = self.root / "qq"
        shutil.copy2(self.compiler, compiler)
        self.compiler = compiler
        with compiler.open("ab") as stream:
            stream.write(b"0")
        self.compare(exit_code=1)
        seed = self.records(pin=True)
        stamp = compiler.stat()
        with compiler.open("r+b") as stream:
            stream.seek(-1, 2)
            stream.write(b"1")
        os.utime(compiler, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        self.compare(exit_code=1)
        next_image = self.records(pin=True)
        require(len(next_image) == 2 * len(seed) and seed.items() <= next_image.items(),
                "compiler image did not select a separate generation")
        self.compare("--unchecked", exit_code=1)
        flags = self.records()
        require(len(flags) == 3 * len(seed) and next_image.items() <= flags.items(),
                "changed flags did not select a separate generation")
        for bypass in ("-g", "--strip-traps", "--warn-leaks", "--profile"):
            self.compare(bypass, exit_code=1)
            require(self.records() == flags, f"{bypass} did not bypass the cache")

        opted_in = self.build(True)
        self.settings.pop("QQ_CACHE_DIR")
        require(self.build(True) == opted_in, "the default cache selection changed the result")
        home = self.root / ".cache/qq/check_cache"
        require(len(self.records(cache=home)) == len(seed), "expected one generation under HOME")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        print("SKIP direct build cache test requires x86-64 Linux")
        return
    for case in ("replay", "fallback", "literal_width", "cleanup_sites", "resized_locations", "location_undo",
                 "source_sites", "branches", "local_read", "boolean", "scalar_casts", "aggregate_helper_order",
                 "implicit_callers", "interfaces", "view_sites", "damaged", "timed_payload", "image_and_flags"):
        with tempfile.TemporaryDirectory(prefix="qq_build_modules_") as directory:
            trial = Build(Path(directory).resolve(), args.qq.resolve())
            getattr(trial, case)()
            print(f"PASS {case}", flush=True)


if __name__ == "__main__":
    main()
