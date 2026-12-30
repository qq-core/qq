#!/usr/bin/env python3
"""Build, verify and boot Cortex-M4 flash images with Clang, LLD and QEMU."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from test_thumbv7em import APP, MPS2, ROOT, application, boot
import test_volatile_mmio as mmio
from thumb_fault_trace import handler_pc, wait_for_fault, wait_for_stack
from thumb_shift_cases import check_shift_results


MACHINE = ["qemu-system-arm", "-M", "mps2-an386", "-cpu", "cortex-m4"]
STORAGE = """mut slot=0
main() uses mem state:
 store(0x20000000 as *uint,(&slot) as uint)
"""
# Clang 18 uses ADDW and SUBW for this frame size.
ZEROED = APP.replace("uses mem mmio:", "uses mem mmio panic:").replace(
    " crc word=0xffff",
    """ scratch byte[3075]
 store(0x20000000 as *uint,(&scratch[0]) as uint)
 p=load(0x20000000 as const *uint) as const *byte
 if load(p+(v&63))!=0: trap()
 crc word=0xffff""",
)
WRAPPING = APP.replace("uses mem mmio:", "uses mem mmio panic:").replace(
    " crc word=0xffff",
    """ store(0x20000000 as *uint,~0 as uint)
 store(0x20000008 as *int,0x7fff_ffff_ffff_ffff)
 u=load(0x20000000 as const *uint)
 s=load(0x20000008 as const *int)
 lo=-(0x7fff_ffff_ffff_ffff as int)-1
 if u+1!=0 || s+1!=lo || s*2!=-2 || lo/-1!=lo || lo%-1!=0: trap()
 crc word=0xffff""",
)
STACK_APP = """const CPUID = 0xe000ed00

main() int uses mem mmio:
 if (
  ((load(CPUID as const *word) as uint) << 32 | (load(CPUID as const *word) as uint)) /
  ((load(CPUID as const *word) as uint) << 32 | (load(CPUID as const *word) as uint)) == 1
 ): 0 else: 1
"""
STACK_FIELDS = {"machine_stack_limit_bytes", "machine_stack_peak_bytes", "machine_stack_exception_frames_excluded"}
STACK_RAM = 64 * 1024
ALLOCATORS = (
    ("bounded allocator", "thumbv7em_allocator.qq", tuple(enumerate((b"E\n", b"+\n", b"O\n", b"?\n")))),
    ("record allocator recovery", "thumbv7em_allocator_recovery.qq", ((1, b"S"), (2, b"R"))),
)
TRAPS = (
    (0x05, """main() int uses mem:
 store(0x20000000 as *word,2)
 values byte[2]=[7,9]
 values[load(0x20000000 as const *word)] as int
"""),
    (0x10, """main() int uses mem:
 store(0x20000000 as *word,0)
 (137/load(0x20000000 as const *word)) as int
"""),
    (0x11, """import std/math
main() int!overflow uses mem:
 store(0x20000000 as *uint,~0 as uint)
 sum=math.checked_add_u64(load(0x20000000 as const *uint),1) else fail overflow
 sum as int
"""),
)
WIDE_DIVISIONS = (
    ("wide-constant-divisor", """\
 store(0x20000000 as *uint,0xfedcba9876543217)
 n=load(0x20000000 as const *uint)
 if n/3!=0x54f43e32d21c10b2 || n%3!=1: trap()
 if n/16!=0xfedcba987654321 || n%16!=7: trap()
"""),
    ("wide-proven-divisor", """\
 store(0x20000000 as *uint,0xfedcba9876543217)
 n=load(0x20000000 as const *uint)
 store(0x20000008 as *uint,17)
 d=load(0x20000008 as const *uint)
 if d==0: trap()
 if n/d!=0xefdecdbcab9a897 || n%d!=16: trap()
 if n/16!=0xfedcba987654321 || n%16!=7: trap()
"""),
)

LAYOUT_APP = r'''import board

struct Row:
 base const *byte
 n byte

enum Payload: Empty, Values(base const *byte, n byte)

struct Wrapper:
 head byte
 value ?const *byte
 tail byte

packed struct Packed:
 head byte
 base const *byte
 n byte

read_row(r Row) uint uses mem: (*r.base as uint) + (r.n as uint)
read_payload(v Payload) uint uses mem:
 match v:
  .Values(p,n): (*p as uint) + (n as uint)
  .Empty: 0
read_wrapper(w const *Wrapper) uint uses mem:
 if p=w.value: return (*p as uint) + (w.tail as uint)
 0

verify_layouts() bool uses mem:
 a=2 as byte
 b=4 as byte
 rows=[Row{base=&a n=1},Row{base=&b n=3}]
 if Row.size!=16 || Row.align!=8: return false
 if ((&rows[1]) as uint)-((&rows[0]) as uint)!=16: return false
 if read_row(rows[0])!=3 || read_row(rows[1])!=7: return false
 item=Payload.Values(&a,5 as byte)
 if Payload.size!=24 || Payload.align!=8 || read_payload(item)!=7: return false
 w=Wrapper{head=3 value=&b tail=2}
 if ((&w.tail) as uint)-((&w) as uint)!=24 || read_wrapper(&w)!=6: return false
 w.value=none
 if read_wrapper(&w)!=0: return false
 pck=Packed{head=3 base=&b n=2}
 if Packed.size!=10 || Packed.align!=1: return false
 if ((&pck.n) as uint)-((&pck) as uint)!=9: return false
 if *pck.base+pck.n!=6: return false
 true

main() word uses mem mmio:
 board.init()
 if !verify_layouts():
  board.put('!')
  board.done()
  return 1
 board.put('?')
 v=board.get() as word
 crc word=0xffff
 for _..8:
  mix=(crc^v)&1
  crc>>=1
  if mix!=0: crc^=0xa001
  v>>=1
 for _..4:
  d=(crc>>12)&15
  crc<<=4
  board.put((if d<10: d+48 else: d+87) as byte)
 board.put('\n')
 board.done()
 0
'''
POISON_APP = r'''import board

struct Slot:
 value const *byte

verify_slot() bool uses mem:
 item='!'
 slot=Slot{value=&item}
 addr=(&slot) as uint
 store((addr+4) as *word,0xdeadbeef as word)
 slot.value=&item
 if (load(addr as const *uint)>>32)!=0: return false
 if *slot.value!='!': return false
 bytes byte[2]=[load(slot.value),'C']
 bytes[..]=="!C"

main() word uses mem mmio:
 board.init()
 if !verify_slot():
  board.put('!')
  board.done()
  return 1
 board.put('.')
 board.done()
 0
'''

RESET_APP = r'''import board

_reset(slot *?const *byte): *slot=none

main() word uses mem mmio:
 board.init()
 item='!'
 slot ?const *byte=&item
 high=((&slot) as uint)+4
 store(high as *word,0xa5a5a5a5 as word)
 _reset(&slot)
 board.put(if slot!=none: 'l' elif load(high as const *word)!=0: 'o' else: '.')
 board.done()
 0
'''


UNPACK_APP = r'''import board

_pair(p const *byte) (const *byte,byte): (p,7)

verify_unpack() byte uses mem:
 item='V'
 slot ?const *byte=none
 high=((&slot) as uint)+4
 store(high as *word,0xfedcba98 as word)
 slot,_=_pair(&item)
 if p=slot:
  if *p!='V': return 'v'
  if load(high as const *word)!=0: return 'h'
  return '.'
 'n'

main() word uses mem mmio:
 board.init()
 board.put(verify_unpack())
 board.done()
 0
'''


def boot_poison(work, image):
    command = [*MACHINE, "-display", "none", "-monitor", "none", "-serial", "stdio",
               "-no-reboot", "-kernel", image.name]
    result = subprocess.run(command, cwd=work, input=b"", capture_output=True, timeout=10)
    require(result.returncode == 0 and result.stdout == b".", result)

NEGATIVE_LAYOUTS = {
    'pointer-array.qq': ('main() int uses mem:\n a=1 as byte\n b=2 as byte\n'
                         ' values=[&a,&b]\n values[0] as int\n',
                         'Thumb C11 does not support arrays with pointer elements'),
    'pointer-pointer.qq': ('read(p const **byte) byte uses mem: **p\n'
                           'main() int uses mem:\n x=7 as byte\n p=&x\n'
                           ' if read(&p)!=7: return 1\n 0\n',
                           'Thumb C11 does not support pointers to pointer values'),
}


def run(work, *args, status=0, diagnostic="", settings=None):
    result = subprocess.run(args, cwd=work, env=settings, capture_output=True, text=True, timeout=45)
    require(result.returncode == status and diagnostic in result.stderr, result)
    return result


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def report(work, raw, release, limit=STACK_RAM):
    r = json.loads((work / "image.json").read_text())
    require(r["target"] == "thumbv7em-raw" and r["release"] == release and r["backend_verified"], r)
    require(r["artifact_bytes"] == len(raw) and r["artifact_sha256"] == hashlib.sha256(raw).hexdigest(), r)
    require(1 < r["verified_functions"] and 0 < 2 * r["verified_instructions"] < len(raw), r)
    require(r["verified_syscalls"] == r["reachable_extern_count"] == r["verified_indirect_calls"] == 0, r)
    require(r["machine_stack_limit_bytes"] == limit and r["machine_stack_exception_frames_excluded"] is True, r)
    require(0 <= r["machine_stack_peak_bytes"] <= limit, r)
    return r


def trace_stack(work, raw):
    trace = work / "trace.log"
    command = [
        *MACHINE, "-display", "none", "-monitor", "none", "-serial", "none", "-singlestep",
        "-D", trace, "-kernel", "image.bin", "-d", "cpu",
    ]
    wait_for_stack(work, command, trace, handler_pc(raw))
    return trace.read_text()


def fault(work, raw, reason):
    udf = [i for i in range(64, len(raw) - 1, 2) if raw[i:i + 2] == b"\x00\xde"]
    if not udf:
        raise AssertionError(f"{work}: missing UDF for trap {reason:#04x}")
    handler = handler_pc(raw)
    filters = ",".join(f"0x{i:x}+2" for i in (*udf, handler))
    trace = work / "trace.log"
    command = [*MACHINE, "-display", "none", "-monitor", "none", "-serial", "stdio", "-singlestep",
               "-no-reboot", "-d", "int,cpu,in_asm,exec,nochain", "-dfilter", filters, "-D", trace,
               "-kernel", "image.bin"]
    result = wait_for_fault(work, command, trace, handler)
    log = trace.read_text()
    if result.stdout or not re.search(rf"(?mi)^R00={reason:08x}\b", log):
        raise AssertionError(f"{work}: missing trap {reason:#04x} or unexpected UART data {result.stdout!r}\n{log}")
    require("Undefined Instruction" in log and "loading from element 3" in log, log)


def wide_shifts(work, build, verified, release):
    source = Path(__file__).parent / "fixtures" / "thumbv7em_wide_shift.qq"
    (work / source.name).write_bytes(source.read_bytes())
    image = work / "image.bin"
    run(work, *build, source.name)
    raw = image.read_bytes()
    run(work, *verified, source.name)
    require(image.read_bytes() == raw, "ordinary and verified images differ")
    report(work, raw, release)
    check_shift_results(work, MACHINE, release)


def stack_budget(work, build, verified, release):
    image, receipt = work / "image.bin", work / "image.json"
    run(work, *build, "--receipt", receipt, "stack.qq")
    raw = image.read_bytes()
    unchecked = json.loads(receipt.read_text())
    require(not unchecked["backend_verified"] and not STACK_FIELDS.intersection(unchecked), unchecked)
    run(work, *verified, "stack.qq")
    require(image.read_bytes() == raw, "ordinary and verified images differ")
    default = report(work, raw, release)
    require(default["machine_stack_peak_bytes"] == 32, default)
    run(work, *verified, "--stack-limit", str(STACK_RAM + 1), "stack.qq")
    require(image.read_bytes() == raw, "ordinary and verified images differ")
    require(report(work, raw, release) == default, "raising the stack limit changed the default receipt")
    run(work, *verified, "--stack-limit", "32", "stack.qq")
    require(image.read_bytes() == raw, "ordinary and verified images differ")
    r = report(work, raw, release, limit=32)
    require(r["machine_stack_peak_bytes"] == 32, r)
    previous = raw, receipt.read_bytes()
    for rejected, mode in ((16, [*build, "--receipt", receipt]), (31, verified)):
        diagnostic = f"error[E136]: Thumb machine stack requires 32 bytes, exceeding --stack-limit {rejected}"
        run(work, *mode, "--stack-limit", str(rejected), "stack.qq", status=1, diagnostic=diagnostic)
        require(previous == (image.read_bytes(), receipt.read_bytes()), "rejection changed the image or receipt")
    log = trace_stack(work, raw)
    registers = re.findall(r"R13=([\da-f]{8}) R14=[\da-f]{8} R15=[\da-f]{8}\nXPSR=([\da-f]{8})", log)
    require(registers and all(int(psr, 16) & 0x1ff == 0 for _, psr in registers), log[-2000:])
    require(0x20010000 - min(int(sp, 16) for sp, _ in registers) == r["machine_stack_peak_bytes"], r)
    print(f"PASS Cortex-M4 {'release' if release else 'debug'} stack: default and explicit limits, observed 32 bytes")


def bounded_allocator(work, verified, release, name, fixture, cases):
    source = Path(__file__).parent / "fixtures" / fixture
    (work / "allocator.qq").write_bytes(source.read_bytes())
    image, receipt = work / "image.bin", work / "image.json"
    run(work, *verified, "--stack-limit", "4096", "allocator.qq")
    raw, receipt_data = image.read_bytes(), receipt.read_bytes()
    r = report(work, raw, release, limit=4096)
    trace = work / "allocator.trace"
    args = [*MACHINE, "-display", "none", "-monitor", "none", "-serial", "stdio", "-no-reboot",
            "-kernel", image.name, "-singlestep", "-d", "cpu", "-dfilter", f"0+{len(raw)}", "-D", trace]
    for value, expected in cases:
        data = f"loader,addr=0x20001000,data={value},data-len=4"
        result = subprocess.run([*args, "-device", data], cwd=work, input=b"", capture_output=True, timeout=10)
        require((result.returncode, result.stdout) == (0, expected), result)
        traces = re.findall(r"R13=([\da-f]{8}) R14=[\da-f]{8} R15=[\da-f]{8}\nXPSR=([\da-f]{8})", trace.read_text())
        thread = [int(sp, 16) for sp, psr in traces if int(psr, 16) & 0x1ff == 0]
        require(thread and thread[0] == 0x20010000, result)
        require(0 < thread[0] - min(thread) <= r["machine_stack_peak_bytes"], r)
    run(work, *verified, "--stack-limit", "1", "allocator.qq", status=1, diagnostic="error[E136]")
    require((image.read_bytes(), receipt.read_bytes()) == (raw, receipt_data), "rejection changed the image or receipt")
    print(f"PASS Cortex-M4 {'release' if release else 'debug'} {name} and verified stack")


def mutated_link(work, clang):
    tools = work / "fixture-bin"
    tools.mkdir()
    wrapper = tools / "clang"
    wrapper.write_text(f"#!{sys.executable}\n" + r"""import os
from pathlib import Path
import struct
import subprocess
import sys

args = sys.argv[1:]
subprocess.run([os.environ["QQ_TEST_REAL_CLANG"], *args], check=True)
path = Path(args[args.index("-o") + 1])
elf = bytearray(path.read_bytes())
ph, = struct.unpack_from("<I", elf, 28)
offset, = struct.unpack_from("<I", elf, ph + 4)
case = os.environ["QQ_TEST_THUMB_CASE"]
if case == "arm":
    struct.pack_into("<H", elf, 18, 62)
elif case == "segment":
    struct.pack_into("<I", elf, ph + 24, 7)
elif case == "vector":
    struct.pack_into("<I", elf, offset + 4, 0x40)
elif case == "opcode":
    struct.pack_into("<H", elf, offset + 76, 0xdefe)
elif case == "branch":
    struct.pack_into("<H", elf, offset + 76, 0xe3ff)
else:
    raise ValueError(case)
path.write_bytes(elf)
""")
    wrapper.chmod(0o700)
    return dict(os.environ, PATH=str(tools) + os.pathsep + os.environ["PATH"], QQ_TEST_REAL_CLANG=clang)


def check(work, qq, clang):
    application(work, MPS2)
    (work / "zeroed.qq").write_text(ZEROED)
    (work / "layouts.qq").write_text(LAYOUT_APP)
    (work / "wrapping.qq").write_text(WRAPPING)
    (work / "stack.qq").write_text(STACK_APP)
    dirty = work / "dirty.bin"
    dirty.write_bytes(b"\xa5" * 4096)
    image = work / "image.bin"
    receipt = work / "image.json"
    build = [qq, "build", "--freestanding", "-t", "thumbv7em-raw", "-o", image]
    verified = [*build, "--verify-output", "--receipt", receipt]
    for release in (False, True):
        profile = ["--release" if release else "--debug"]
        stack_budget(work, [*build, *profile], [*verified, *profile], release)
        for allocator in ALLOCATORS:
            bounded_allocator(work, [*verified, *profile], release, *allocator)
        run(work, *build, *profile, "--stack-limit", "4096", "main.qq")
        clean = image.read_bytes()
        run(work, *verified, *profile, "--stack-limit", "4096", "main.qq")
        require(clean == image.read_bytes(), "ordinary and verified images differ")
        report(work, clean, release, limit=4096)
        boot(work, MACHINE, image.name)
        run(work, *verified, *profile, "--stack-limit", "4096", "zeroed.qq")
        report(work, image.read_bytes(), release, limit=4096)
        boot(work, [*MACHINE, "-device", f"loader,file={dirty},addr=0x2000f000,force-raw=on"], image.name)
        run(work, *verified, *profile, "layouts.qq")
        report(work, image.read_bytes(), release)
        boot(work, MACHINE, image.name)
        for name, source in (("slot-write", POISON_APP), ("slot-reset", RESET_APP), ("slot-unpack", UNPACK_APP)):
            path = work / f"{name}.qq"
            path.write_text(source)
            run(work, *verified, *profile, path.name)
            report(work, image.read_bytes(), release)
            boot_poison(work, image)
        print(f"PASS Cortex-M4 {'release' if release else 'debug'} aggregate layouts, pointer writes and resets")
        wide_shifts(work, [*build, *profile], [*verified, *profile], release)
        run(work, *verified, *profile, "wrapping.qq")
        report(work, image.read_bytes(), release)
        boot(work, MACHINE, image.name)
        for reason, source in TRAPS:
            (work / "fault.qq").write_text(source)
            limit = 256 if reason == 0x05 else None
            stack = ["--stack-limit", str(limit)] if limit is not None else []
            run(work, *verified, *profile, *stack, "fault.qq")
            raw = image.read_bytes()
            report(work, raw, release, limit=limit if limit is not None else STACK_RAM)
            fault(work, raw, reason)
        for name, statements in WIDE_DIVISIONS:
            source = APP.replace("uses mem mmio:", "uses mem mmio panic:").replace(
                " crc word=0xffff", statements + " crc word=0xffff")
            (work / f"{name}.qq").write_text(source)
            run(work, *verified, *profile, f"{name}.qq")
            raw = image.read_bytes()
            report(work, raw, release)
            boot(work, MACHINE, image.name)
        print(f"PASS Cortex-M4 {'release' if release else 'debug'} 64-bit constant and proven division with remainders")
        print(f"PASS Cortex-M4 {'release' if release else 'debug'} UART, stack zeroing, wrapping and three traps")
    previous = image.read_bytes(), receipt.read_bytes()
    (work / "hosted.qq").write_text("main() uses io: exit(1)\n")
    (work / "storage.qq").write_text(STORAGE)
    run(work, *verified, "hosted.qq", status=1, diagnostic="error[E135]")
    run(work, *verified, "--stack-limit", "1", "main.qq", status=1, diagnostic="error[E136]")
    run(work, *verified, "storage.qq", status=1, diagnostic="no initialized or zeroed RAM")
    for name, (source, diagnostic) in NEGATIVE_LAYOUTS.items():
        (work / name).write_text(source)
        run(work, *verified, name, status=1, diagnostic=diagnostic)
        require(previous == (image.read_bytes(), receipt.read_bytes()), "rejection changed the image or receipt")
    require(previous == (image.read_bytes(), receipt.read_bytes()), "rejection changed the image or receipt")
    run(work, qq, "build", "-t", "thumbv7em-raw", "main.qq", status=2, diagnostic="requires --freestanding")
    run(work, *build[:-1], "image.bin", "--receipt", "./image.bin", "main.qq",
        status=2, diagnostic="artifact and receipt paths must be distinct")
    require(previous == (image.read_bytes(), receipt.read_bytes()), "rejection changed the image or receipt")
    settings = mutated_link(work, clang)
    for case in ("arm", "segment", "vector", "opcode", "branch"):
        settings["QQ_TEST_THUMB_CASE"] = case
        text = "error[verify-output]" if case in ("branch", "opcode") else "invalid Thumb ELF"
        run(work, *verified, "main.qq", status=1, diagnostic=text, settings=settings)
        require(previous == (image.read_bytes(), receipt.read_bytes()), "rejection changed the image or receipt")
    print("PASS malformed ELF and instruction rejection, with previous output and receipt preserved")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--require-emu", action="store_true")
    args = parser.parse_args()
    missing = [tool for tool in ("clang", "ld.lld", MACHINE[0]) if not shutil.which(tool)]
    if missing:
        if args.require_emu:
            parser.error("missing " + ", ".join(missing))
        print("SKIP missing " + ", ".join(missing))
    else:
        os.environ.setdefault("QQ_STD", str(ROOT / "std"))
        with tempfile.TemporaryDirectory(prefix="qq-thumb-raw-") as root:
            qq = args.qq.resolve()
            check(Path(root, "app"), qq, shutil.which("clang"))
            trace = Path(root, "mmio")
            for width in (1, 2, 4):
                mmio.suite(trace, qq, mmio.M4, width, verified_thumb=True)
            for width in (2, 4, 8):
                mmio.reject_access(trace, qq, mmio.M4, width, width != 8, verified_thumb=True)
            print("PASS verified Cortex-M4 MMIO traps before register access")
