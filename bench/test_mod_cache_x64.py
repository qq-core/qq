#!/usr/bin/env python3
"""Compare reused Linux x86-64 function bodies with independently verified executables."""

import argparse
from pathlib import Path
import platform
import shutil
import tempfile

from test_mod_cache_build import Build, change
from test_mod_cache_bundle import ROOT, require
import test_mod_cache_reach as reach


# When whole-image replay is available, use the same emission-only
# fixture that observes the reachability sidecar.
BuildTrial = getattr(reach, "ReachBuild", Build)
watched = reach.watched


def baseline(trial):
    # Exercise the long-entry path without importing a large library.
    main = "main() uint uses alloc mem io:\n v=0\n" + " v+=1\n" * 512 + " check()+v%256\n"
    change(trial.main, trial.main.read_text() + main)
    fresh = trial.build(False, "--verify-output")
    require(fresh[0][0] == 0, fresh[0])
    require(trial.build(True) == fresh, "cold image differs from verified image")
    records = list(trial.cache.rglob("*.xparts"))
    require(len(records) == 1, "expected a native function record")
    record = records[0]
    require(watched(trial, record, True) == fresh, "unchanged replay differs from verified image")
    return record, fresh


def compare(trial, record, before):
    fresh = trial.build(False, "--verify-output")
    require(fresh[0][0] == 0 and fresh[1] != before[1], fresh[0])
    require(watched(trial, record, True) == fresh, "edited replay differs from verified image")
    require(trial.build(True) == fresh, "repeated edit differs from verified image")
    return fresh


def conditional(trial):
    change(trial.main, "import core\ncheck() uint:\n a uint[2]=[7,13]\n a[core.offset(1)]\n")
    source = "offset(n uint) uint:\n return if n<1: 0 elif n==1: 1 else: 0\n"
    change(trial.core, source)
    record, before = baseline(trial)
    require(before[2][0] == 13, before[2])
    seed = trial.records(pin=True)
    require(len(seed) == 3, "missing checked records")
    for old, new, status in (("n<1", "n<2", 7), ("n==1", "n!=1", 7), (": 1", ": 10", 1)):
        change(trial.core, source.replace(old, new))
        after = compare(trial, record, before)
        require(after[2][0] == status, after[2])
        if status == 1:
            require(b"bounds" in after[2][2] and b"main.qq:4" in after[2][2], after[2])
        require(trial.records() == seed, "a scalar branch discarded the checked graph")
        change(trial.core, source)
        require(watched(trial, record, True) == before, "reverting the branch lost the original bounds check")


def conditional_value(trial):
    # A payload in the caller keeps the shared error registry live.
    change(trial.main, """import core
read(n uint) uint!bad(uint): fail bad(n)
check() uint:
 i=read(core.offset(1)) catch bad(n): n
 a uint[2]=[7,13]
 a[i]
""")
    source = "offset(n uint) uint:\n x=if n<2: n else: 2\n x\n"
    change(trial.core, source)
    record, before = baseline(trial)
    require(before[2][0] == 13, before[2])
    seed = trial.records(pin=True)
    change(trial.core, source.replace("n<2", "n<1"))
    after = compare(trial, record, before)
    require(after[2][0] == 1 and b"(bounds) at main.qq:6" in after[2][2], after[2])
    require(len(seed) == 3 and trial.records() == seed, "a conditional value replaced the checked graph")
    change(trial.core, source)
    require(watched(trial, record, True) == before, "reverting the local kept the changed index")


def scalar_call(trial, divide=False):
    # The return stays constant while a changed local reaches another module.
    change(trial.main, "import core\ncheck() uint: core.offset()\n")
    body = " 21/(3-i)" if divide else " a uint[2]=[7,13]\n a[i]"
    change(trial.root / "side.qq", "fetch(i uint) uint:\n" + body + "\n")
    source = "import side\noffset() uint:\n n=1\n x=side.fetch(n)\n x&0\n"
    change(trial.core, source)
    record, before = baseline(trial)
    require(before[2][0] == 0, before[2])
    seed = trial.records(pin=True)
    change(trial.core, source.replace("n=1", "n=3"))
    after = compare(trial, record, before)
    trap = b"(div0) at side.qq:2" if divide else b"(bounds) at side.qq:3"
    require(after[2][0] == 1 and trap in after[2][2], after[2])
    require(trial.records() == seed, "changing a local passed to a helper replaced the checked graph")
    change(trial.core, source)
    require(watched(trial, record, True) == before, "reverting the local changed the result")


def scalar_divisor(trial):
    scalar_call(trial, divide=True)


def proof_sites(trial):
    # Both versions have the same number of bounds proofs. The retained
    # check moves between two unedited functions with identical sources.
    change(trial.main, """import core
import left
import right
check() uint:
 a uint[2]=[0,0]
 x=core.offset()
 left.fetch(x)+right.fetch(4-x)+a[x&1]
""")
    for module in ("left", "right"):
        change(trial.root / (module + ".qq"), "fetch(i uint) uint:\n a uint[2]=[7,13]\n a[i]\n")
    source = "// first\n// offset\noffset() uint: 1\n"
    change(trial.core, source)
    record, before = baseline(trial)
    require(b"right.qq:3" in before[2][2], before[2])
    change(trial.core, source.replace(": 1", ": 0x1"))
    require(watched(trial, record, True) == before, "a respelled integer changed the trap or lost native rows")
    comment = source.replace("first", "other")
    change(trial.core, comment)
    require(watched(trial, record, True) == before, "comment edit changed the trap or lost native rows")
    change(trial.core, comment.replace(": 1", ": 3"))
    after = compare(trial, record, before)
    require(b"left.qq:3" in after[2][2], after[2])
    # The tokens have identical sites, but a physical newline moved.
    change(trial.core, comment.replace("// other\n// offset", "// offset\n// other"))
    require(watched(trial, record, False) == before, "a shifted newline used the original native rows")
    change(trial.core, source.replace("first\n", "firs\r\n"))
    require(watched(trial, record, False) == before, "a new carriage return used the original native rows")


def adjacent_comments(trial):
    # A second edited module may have identical tokens. Preserve the
    # single recheck slot for the actual body edit.
    entry = "import core\nimport side\n// old\ncheck() uint:\n a uint[3]=[0,1,2]\n a[core.offset()+side.delta()]\n"
    side = trial.root / "side.qq"
    other = 'delta() uint: if "//on"=="//on": 0x0a-10 else: 1\n// old\n'
    change(trial.main, entry)
    change(side, other)
    source = "offset() uint: 1\n"
    change(trial.core, source)
    record, before = baseline(trial)
    seed = trial.records(pin=True)
    require(len(seed) == 4, "expected a graph and three module records")
    change(trial.core, source.replace("1", "2"))
    change(trial.main, trial.main.read_text().replace("// old", "// new"))
    edited = other.replace("// old", "// new")
    change(side, edited)
    result = compare(trial, record, before)
    require(result[2] == (2, b"", b"") and trial.records() == seed, "comments displaced the scalar recheck")
    spelling = edited.replace("0x0a", "0x0A")
    change(side, spelling)
    require(trial.compare(exit_code=2) == result, "a spelling change affected code generation")
    require(trial.records() != seed, "equal values hid a token spelling change")
    seed = trial.records(pin=True)
    change(trial.core, source)
    change(side, spelling.replace("//on", "//no", 1))
    trial.compare(exit_code=2)
    require(trial.records() != seed, "a quoted slash pair hid a second token edit")


def closure_calls(trial):
    # Only f runs. Both the initial walk and the closure recheck must
    # skip the calls under sizeof.
    change(trial.main, """import core
const _VALUES uint[3]=[9,11,13]
_dead() uint: _VALUES[1]
check() uint uses alloc io:
 x=os.argc()
 z=move || { _dead()+x }
 _=sizeof(z()+_dead())
 f=move || { core.offset()+x }
 f()
""")
    change(trial.core, "offset() uint: 3\n")
    record, before = baseline(trial)
    change(trial.core, "offset() uint: 5\n")
    result = compare(trial, record, before)
    require(result[2] == (6, b"", b""), result[2])


def signal_closure(trial):
    from test_signal_linux import interrupt

    # The reader precedes the installer. Constructing its closure only
    # adds an impact edge. Invoking it also changes the startup code.
    source = """import core
// old
pending() int uses io sync: signal_take() as int
main() int uses io net mem sync alloc:
 v=os.argc()
""" + " v=v+1\n" * 512 + """ if v==513: return core.offset() as int
 install=move || { signal_install()+v }
 if install()==v: return 91
 fds int[1]
 events uint[1]
 ready uint[1]
 puts("READY")
 _=poll_fds(fds.ptr,events.ptr,ready.ptr,0,-1)
 pending()
"""
    for active in (False, True):
        program = source if active else source.replace("if install()==v: return 91", "_=install")
        for flags in ((), ("--mir",)):
            root = trial.root / f"install-{int(active)}-{len(flags)}"
            root.mkdir()
            build = BuildTrial(root, trial.compiler)
            change(build.main, program)
            change(build.core, "offset() uint: 1\n")
            fresh = reach.reference(build, 1, *flags)
            require(build.build(True, *flags) == fresh, "cold signal image differs from verified output")
            mask, = build.cache.rglob("*.xreach")
            require(mask.read_bytes()[32] == active, "signal installation did not follow closure invocation")
            record, = build.cache.rglob("*.xparts")
            checked = build.records(pin=True)
            pinned = record.stat()
            change(build.main, program.replace("// old", "// new"))
            change(build.core, "offset() uint: 2\n")
            edited = reach.reference(build, 2, *flags)
            require(watched(build, record, True, *flags) == edited, "signal replay differs from verified output")
            now = record.stat()
            require(checked and build.records() == checked, "the edit displaced checked records")
            require((now.st_ino, now.st_mtime_ns) == (pinned.st_ino, pinned.st_mtime_ns),
                    "the edit displaced native rows")
            if active:
                interrupt([build.out, "wait"], ready_fd=False)


def scalar_returns(trial):
    # An unobserved bool and an integer return summary can share a module.
    # Only the latter changes a proof in the unchanged caller.
    change(trial.main, """import core
steady(i uint) uint:
 a uint[2]=[0,0]
 a[i]
check() uint uses io:
 a uint[2]=[3,4]
 extra=if core.choose(os.argc()): 0 else: 1
 a[core.offset()]+extra+steady(os.argc()&1)
""")
    source = "choose(x uint) bool: x>=0x01&&x<0x02\noffset() uint: 0x00+0x01\n"
    change(trial.core, source)
    record, before = baseline(trial)
    require(before[2] == (4, b"", b""), before[2])
    change(trial.core, source.replace("x<0x02", "x<0x01"))
    leaf = compare(trial, record, before)
    require(leaf[2] == (5, b"", b""), leaf[2])
    change(trial.core, source.replace("x>=0x01&&x<0x02", "x>=0x02&&x<0x03"))
    pair = compare(trial, record, before)
    require(pair[2] == (5, b"", b""), pair[2])
    change(trial.core, source.replace("0x00+0x01", "0x01+0x02"))
    summary = compare(trial, record, before)
    require(b"main.qq:8" in summary[2][2], summary[2])
    change(trial.core, source)
    require(watched(trial, record, True) == before, "restored scalar bodies changed the image")


def array_proofs(trial):
    # Two generated equality loops move when the rechecked leaf is appended.
    change(trial.main, """import core
struct Pair: a byte[17],b uint[2], tail byte[4]
check() uint uses io:
 x=Pair{}
 y=Pair{}
 a uint[2]=[3,4]
 if core.flip(os.argc()): x.a[2]=1
 if x==y: return a[core.offset()]
 7
""")
    source = "flip(n uint) bool: n>1\noffset() uint: 1\n"
    change(trial.core, source)
    record, before = baseline(trial)
    require(before[2] == (4, b"", b""), before[2])
    seed = trial.records(pin=True)
    # Reading the file alone cannot distinguish restored decisions from
    # full emission. Check both operand identities for each array helper.
    data = record.read_bytes()

    def num(pos):
        return int.from_bytes(data[pos:pos + 4], "little")

    pos = 36
    for _ in range(num(32)):
        pos += 4 + 4 * num(pos)
    end = pos + 4 + num(pos)
    pos += 8 + num(pos + 4)
    pos += 4 + 16 * num(pos)
    sites = [num(i) for i in range(pos, end, 4) if num(i) >= 1 << 31]
    require(len(sites) == 4 and sites[0] < sites[2] and all(sites[i] ^ 1 == sites[i + 1] for i in (0, 2)),
            "array helper proofs retained expression IDs")
    change(trial.core, source.replace("n>1", "n>0"))
    leaf = compare(trial, record, before)
    require(leaf[2] == (7, b"", b"") and trial.records() == seed, "array comparison lost the scalar edit")
    change(trial.core, source.replace(": 1", ": 2"))
    summary = compare(trial, record, before)
    require(b"main.qq:8" in summary[2][2] and trial.records() == seed, "array proof displaced a caller check")


def pools(trial):
    # The caller inlines through an intermediate module. An independent
    # formatted append still needs the original string and aligned floats.
    change(trial.main, """import middle
import display
check() uint uses alloc mem io:
 io.println(middle.label())
 display.show(os.argc())
""")
    change(trial.root / "middle.qq", "import core\nlabel() str: core.label()\n")
    change(trial.root / "display.qq", """show(n uint) uint uses alloc mem io:
 use b=str.buf_new()
 b.push(f"same{n}tail")
 io.println(b.as_str())
 ((n as f64+1.25)*2.75) as uint
""")
    source = 'label() str: "same"\n'
    change(trial.core, source)
    record, before = baseline(trial)
    data = record.read_bytes()
    stamp = record.stat()
    for text in ("tail", "else", "some longer text"):
        change(trial.core, source.replace("same", text))
        result = compare(trial, record, before)
        require(result[2][1] == f"{text}\nsame1tail\n".encode(), result[2])
        require(record.stat().st_mtime_ns == stamp.st_mtime_ns, "edited build displaced the original record")
    record.write_bytes(data[:-1])
    require(trial.build(True) == result, "short record changed the edited image")
    change(trial.core, source)
    require(trial.build(True) == before and record.read_bytes() == data, "failed deterministic cold repair")
    require(watched(trial, record, False, "--verify-output") == before, "verified build used cached bodies")


def decoded_length(trial):
    # A plain two-byte string and a newline escape have equal token widths.
    # Propagating the old length through this chain would remove a bounds check.
    change(trial.main, """import middle
import consumer
check() uint: consumer.get(middle.text().len)
""")
    change(trial.root / "middle.qq", "import core\ntext() str: core.label()\n")
    change(trial.root / "consumer.qq", "get(n uint) uint:\n a uint[2]=[7,13]\n a[3-n]\n")
    change(trial.core, 'label() str: "aa"\n')
    record, before = baseline(trial)
    require(before[2] == (13, b"", b""), before[2])
    change(trial.core, 'label() str: "\\n"\n')
    fresh = trial.build(False, "--verify-output")
    require(fresh[0][0] == 0 and b"consumer.qq:3" in fresh[2][2], fresh[0::2])
    require(watched(trial, record, False) == fresh, "old length changed the consumer bounds check")
    require(trial.build(True) == fresh, "repeated edit retained an obsolete length")


def contract(trial):
    change(trial.main, "import core\ncheck() uint: core.label().len\n")
    change(trial.core, 'label() str ens ret.len==2: "aa"\n')
    record, before = baseline(trial)
    require(before[2] == (2, b"", b""), before[2])
    change(trial.core, 'label() str ens ret.len==2: "a"\n')
    fresh = trial.build(False, "--verify-output")
    require(fresh[0][0] == 0 and b"core.qq:1" in fresh[2][2], fresh[0::2])
    require(watched(trial, record, False) == fresh, "obsolete postcondition proof changed the image")
    require(trial.build(True) == fresh, "repeated edit changed the postcondition")


def interfaces(trial):
    change(trial.main, """import core
check() uint:
 p=core.Pair{a=11 b=12}
 q=core.Pair{a=11 b=12}
 if p!=q: return 255
 p.a+core.Pair.size+(core.Mode.on as uint)+core.K+core.width<uint>()
""")
    change(trial.core, """struct Pair: a,b uint
enum Mode: off on
const K=5
width<T>() uint: T.size
""")
    record, result = baseline(trial)
    require(result[2] == (41, b"", b""), result[2])

    def changed(previous, code, *flags):
        old = set(trial.cache.rglob("*.xparts"))
        control = trial.build(False, "--verify-output", *flags)
        require(control[0][0] == 0 and control[2] == (code, b"", b""), control[0::2])
        require(watched(trial, previous, False, *flags) == control, "incompatible native record was reused")
        current, = set(trial.cache.rglob("*.xparts")) - old
        require(watched(trial, current, True, *flags) == control, "new native record failed replay")
        return current

    for path, old, new, code in (
            (trial.core, "a,b uint", "b,c,a uint", 49),
            (trial.core, "off on", "on off", 48),
            (trial.core, "K=5", "K=8", 51),
            (trial.main, "width<uint>", "width<byte>", 44)):
        change(path, path.read_text().replace(old, new))
        record = changed(record, code)

    changed(record, 44, "--unchecked")
    compiler = trial.root / "other-qq"
    shutil.copy2(trial.compiler, compiler)
    with compiler.open("ab") as image:
        image.write(b"other")
    trial.compiler = compiler
    record = changed(record, 44)
    change(trial.core, trial.core.read_text().replace("T.size", "missing<T>()"))
    failed = trial.build(False)
    require(failed[0][0] != 0 and failed[1] is None, failed[0])
    require(watched(trial, record, False) == failed, "invalid generic reused a native record")


def mir_choices(trial):
    # The two address-taken functions begin identical. Changing only one
    # splits the fold and invalidates the caller in a third module.
    source = "mix(v uint) uint:\n x=v\n x^=23\n x+=x*58\n x\n"
    change(trial.core, source)
    change(trial.root / "side.qq", source)
    change(trial.root / "nested.qq", "import core\ncall(x uint) uint: core.mix(x)^31\n")
    change(trial.main, """import core
import side
import nested
main() uint uses io:
 v=os.argc()
""" + " v+=1\n" * 512 + """ f fn(uint) uint=core.mix
 g fn(uint) uint=side.mix
 (f(v)+g(v)+nested.call(v))&255
""")
    fresh = reach.reference(trial, 49, "--mir")
    require(trial.build(True, "--mir") == fresh, "cold MIR image differs")
    record, = trial.cache.rglob("*.xparts")
    # The final offset precedes the content tag. Require two actual
    # candidates so ordinary emission alone cannot satisfy the check.
    data = record.read_bytes()[:-32]
    pos = int.from_bytes(data[-4:], "little")
    choices = []
    while pos + 4 <= len(data) - 4:
        size = int.from_bytes(data[pos:pos + 4], "little")
        pos += 4
        if size not in (0, 0xffffffff):
            choices.append(data[pos:pos + size])
            pos += size
    require(pos == len(data) - 4 and len(choices) >= 2 and choices[0] == choices[1],
            "missing matching pre-fold MIR candidates")
    require(watched(trial, record, True, "--mir") == fresh, "folded MIR image differs")
    change(trial.core, source.replace("23", "24"))
    after = reach.reference(trial, 177, "--mir")
    require(watched(trial, record, True, "--mir") == after, "edited MIR choice reused a folded body")
    require(trial.build(True, "--mir") == after, "repeated edit retained a folded body")
    change(trial.core, source)
    require(watched(trial, record, True, "--mir") == fresh, "MIR revert lost the original fold")


def mir_sites(trial):
    # Identical reasons at different lines need the original expression and
    # statement identities after the preceding function changes.
    change(trial.main, """import core
import math
main() uint uses io:
 v=0
""" + " v+=1\n" * 512 + """ f fn(uint,uint,uint) uint=math.compound
 f(arg(1).len,arg(2).len,arg(3).len)+core.offset()+v%256
""")
    change(trial.root / "math.qq", """compound(a,b,c uint) uint:
 x=120
 x/=a
 x%=b
 x+(35%c)
""")
    source = "offset() uint: 1\n"
    change(trial.core, source)
    plain = trial.build(False, "--verify-output")
    fresh = trial.build(False, "--verify-output", "--mir")
    require(fresh[0][0] == 0 and fresh[1] != plain[1], fresh[0::2])
    require(trial.build(True) == plain, "ordinary image differs")
    direct, = trial.cache.rglob("*.xparts")
    require(watched(trial, direct, False, "--mir") == fresh, "MIR used the ordinary record")
    record, = set(trial.cache.rglob("*.xparts")) - {direct}
    require(watched(trial, record, True, "--mir") == fresh, "MIR replay changed the image")
    require(watched(trial, record, False) == plain, "direct replay used a MIR record")
    change(trial.core, source.replace("1", "2"))
    edited = trial.build(False, "--verify-output", "--mir")
    require(edited[0][0] == 0 and edited[1] != fresh[1], edited[0::2])
    require(watched(trial, record, True, "--mir") == edited, "edited MIR replay changed the image")
    for args, line in [(("", "x", "x"), 3), (("x", "", "x"), 4), (("x", "x", ""), 5)]:
        run = trial.call([trial.out, *args], trial.settings)
        require(run.returncode == 1 and f"math.qq:{line}".encode() in run.stderr, run)
    change(trial.core, source)
    require(watched(trial, record, True, "--mir") == fresh, "MIR revert displaced the original")
    require(watched(trial, record, False, "--mir", "--verify-output") == fresh, "verified build used MIR rows")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if platform.system() != "Linux" or platform.machine() not in ("x86_64", "amd64"):
        print("SKIP native x86-64 Linux required")
        return
    for case in (proof_sites, adjacent_comments, closure_calls, signal_closure, scalar_returns, array_proofs, pools,
                 decoded_length, contract, interfaces, mir_choices, mir_sites, scalar_call, scalar_divisor,
                 conditional, conditional_value):
        with tempfile.TemporaryDirectory() as tmp:
            trial = BuildTrial(Path(tmp).resolve(), args.qq.resolve())
            case(trial)
        print("PASS", case.__name__)


if __name__ == "__main__":
    main()
