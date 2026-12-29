#!/usr/bin/env python3
"""Compare Darwin ARM64 extern calls to a Clang caller of the same C callee."""
import argparse
import importlib.util
from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile

from direct_host import direct_runner, unique_fields
from verify_receipts import build_probe, check_receipt_schema, replay_counts

ROOT = Path(__file__).resolve().parents[1]
TARGET = "aarch64"


@dataclass(frozen=True)
class Case:
    name: str
    qq: str
    signature: str
    body: str
    caller: str
    expect: int
    link_name: str = "probe"


CASES = (
    # Bits above W0 may be unspecified even when W0 is already extended.
    *(Case(
        f"bool_result_{value}",
        f"extern probe(n uint) bool\n\nmain() int uses mem: if probe({value}): 71 else: 72\n",
        "__attribute__((naked)) _Bool probe(unsigned long long n)",
        r'__asm__("and w0, w0, #1\nmovk x0, #0x8000, lsl #48\nret");',
        f"return probe({value}) ? 71 : 72;",
        71 if value else 72,
    ) for value in (0, 1)),
    Case(
        "indirect_bool_result",
        "extern probe() *byte\n\nmain() int uses mem:\n p=probe() as fn(uint) bool\n"
        " (p(0) as int) | (((!p(1)) as int) << 1)\n",
        "__attribute__((naked)) void *probe(void)",
        r'__asm__("adr x0, 1f\nret\n1: and w0, w0, #1\nmovk x0, #0x8000, lsl #48\nret");',
        "_Bool (*p)(unsigned long long) = (_Bool (*)(unsigned long long))probe(); "
        "return (p(0) ? 1 : 0) | (p(1) ? 0 : 2);",
        0,
    ),
    Case(
        "eight_floats",
        """extern probe(a,b,c,d,e,f,g,h f64) f64

main() int uses mem:
 (probe(1.0,2.0,3.0,4.0,5.0,6.0,7.0,8.0) as int)
""",
        "double probe(double a, double b, double c, double d, double e, double f, double g, double h)",
        "return h;",
        "return (int)probe(1., 2., 3., 4., 5., 6., 7., 8.);",
        8,
    ),
    Case(
        "ninth_float",
        """extern probe(a,b,c,d,e,f,g,h,i f64) f64

main() int uses mem:
 (probe(1.0,2.0,3.0,4.0,5.0,6.0,7.0,8.0,9.0) as int)
""",
        "double probe(double a, double b, double c, double d, double e, double f, double g, double h, double i)",
        "return i;",
        "return (int)probe(1., 2., 3., 4., 5., 6., 7., 8., 9.);",
        9,
    ),
    Case(
        "narrow_registers",
        """extern probe(a i8, b byte, c i16, d half, e bool) i32

main() int uses mem:
 probe(-17, 240, -2017, 62000, true) as int
""",
        "int probe(signed char a, unsigned char b, short c, unsigned short d, _Bool e)",
        "return a + b == 223 && c + d == 59983 && e ? 67 : 90;",
        "return probe(-17, 240, -2017, 62000, 1);",
        67,
    ),
    Case(
        "split_registers",
        """extern probe(a,b,c,d,e,f,g,h f32, i,j,k,l,m,n,o,p uint) i32

main() int uses mem:
 probe(1.0,2.0,3.0,4.0,5.0,6.0,7.0,8.0,19,20,21,22,23,24,25,26) as int
""",
        "int probe(float a, float b, float c, float d, float e, float f, float g, float h, "
        "unsigned long long i, unsigned long long j, unsigned long long k, unsigned long long l, "
        "unsigned long long m, unsigned long long n, unsigned long long o, unsigned long long p)",
        "return a == 1.f && h == 8.f && i == 19 && p == 26 ? 71 : 94;",
        "return probe(1.f, 2.f, 3.f, 4.f, 5.f, 6.f, 7.f, 8.f, 19, 20, 21, 22, 23, 24, 25, 26);",
        71,
    ),
    Case(
        "record_single_gp",
        """struct Pair: a,b i32
extern probe(p Pair) Pair

main() int uses mem:
 p = probe(Pair{17,-8})
 if p.a != -11 || p.b != 22: return 95
 81
""",
        "struct Pair { int a, b; }; struct Pair probe(struct Pair p)",
        "return (struct Pair){p.b - 3, p.a + 5};",
        "struct Pair p = probe((struct Pair){17, -8}); return p.a == -11 && p.b == 22 ? 81 : 95;",
        81,
    ),
    Case(
        "record_two_gp",
        """struct Pair: a uint, b i32
extern probe(p Pair, n uint) Pair

main() int uses mem:
 p = probe(Pair{12,-8}, 6)
 if p.a != 18 || p.b != -9: return 95
 82
""",
        "struct Pair { unsigned long long a; int b; }; struct Pair probe(struct Pair p, unsigned long long n)",
        "return (struct Pair){p.a + n, p.b - 1};",
        "struct Pair p = probe((struct Pair){12, -8}, 6); return p.a == 18 && p.b == -9 ? 82 : 95;",
        82,
    ),
    Case(
        "packed_record",
        """packed struct Packet: tag byte, n i32
extern probe(p Packet) Packet

main() int uses mem:
 p = probe(Packet{9,-40})
 if p.tag != 12 || p.n != 41: return 95
 83
""",
        "struct __attribute__((packed)) Packet { unsigned char tag; int n; }; struct Packet probe(struct Packet p)",
        "return (struct Packet){p.tag + 3, 1 - p.n};",
        "struct Packet p = probe((struct Packet){9, -40}); return p.tag == 12 && p.n == 41 ? 83 : 95;",
        83,
    ),
    Case(
        "nested_hfa",
        """struct Inner: v f32[2]
struct H: a Inner, b,c f32
extern probe(h H, n f64) H

main() int uses mem:
 h = probe(H{Inner{[1.0,2.0]},4.0,8.0}, 16.0)
 if h.a.v[0] != 18.0 || h.a.v[1] != 4.0 || h.b != 8.0 || h.c != 1.0: return 95
 84
""",
        "struct Inner { float v[2]; }; struct H { struct Inner a; float b, c; }; struct H probe(struct H h, double n)",
        "return (struct H){{{h.a.v[1] + (float)n, h.b}}, h.c, h.a.v[0]};",
        """struct H h = probe((struct H){{{1., 2.}}, 4., 8.}, 16.);
return h.a.v[0] == 18.f && h.a.v[1] == 4.f && h.b == 8.f && h.c == 1.f ? 84 : 95;""",
        84,
    ),
    Case(
        "large_hfa",
        """struct H: a,b,c f64
extern probe(h H, t f64) H

main() int uses mem:
 h = probe(H{1.0,2.0,4.0}, 8.0)
 if h.a != 10.0 || h.b != 4.0 || h.c != 2.0: return 95
 90
""",
        "struct H { double a, b, c; }; struct H probe(struct H h, double t)",
        "return (struct H){h.b + t, h.c, h.a * 2.};",
        """struct H h = probe((struct H){1., 2., 4.}, 8.);
return h.a == 10. && h.b == 4. && h.c == 2. ? 90 : 95;""",
        90,
    ),
    Case(
        "hfa_spill",
        """packed struct Pair: x,y f32
extern probe(a,b,c,d,e,f,g f32, i,j,k,l,m,n,o,p uint, first byte, h Pair, tail f32, last i8) i32

main() int uses mem:
 probe(1.0,2.0,3.0,4.0,5.0,6.0,7.0,11,12,13,14,15,16,17,18,19,Pair{8.0,9.0},10.0,-20) as int
""",
        "struct __attribute__((packed)) Pair { float x, y; }; "
        "int probe(float a, float b, float c, float d, float e, float f, float g, "
        "unsigned long long i, unsigned long long j, unsigned long long k, unsigned long long l, "
        "unsigned long long m, unsigned long long n, unsigned long long o, unsigned long long p, "
        "unsigned char first, struct Pair h, float tail, signed char last)",
        "return a == 1.f && g == 7.f && i == 11 && p == 18 && first == 19 && h.x == 8.f && h.y == 9.f "
        "&& tail == 10.f && last == -20 ? 85 : 95;",
        "return probe(1., 2., 3., 4., 5., 6., 7., 11, 12, 13, 14, 15, 16, 17, 18, 19, "
        "(struct Pair){8., 9.}, 10., -20);",
        85,
    ),
    Case(
        "gp_aggregate_spill",
        """struct Pair: x,y uint
packed struct Small: x byte, y i32
extern probe(a,b,c,d,e,f,g uint, p Pair, s Small, tiny i8, score f32) i32

main() int uses mem: probe(1,2,3,4,5,6,7,Pair{8,9},Small{10,-22},-11,12.0) as int
""",
        "struct Pair { unsigned long long x, y; }; struct __attribute__((packed)) Small { unsigned char x; int y; }; "
        "int probe(unsigned long long a, unsigned long long b, unsigned long long c, unsigned long long d, "
        "unsigned long long e, unsigned long long f, unsigned long long g, struct Pair p, struct Small s, "
        "signed char tiny, float score)",
        "return a == 1 && g == 7 && p.x == 8 && p.y == 9 && s.x == 10 && s.y == -22 "
        "&& tiny == -11 && score == 12.f ? 86 : 95;",
        "return probe(1, 2, 3, 4, 5, 6, 7, (struct Pair){8, 9}, (struct Small){10, -22}, -11, 12.);",
        86,
    ),
    Case(
        "indirect_argument_and_result",
        """struct Triple: x,y,z uint
extern probe(a Triple, b const *Triple, n uint) Triple

main() int uses mem:
 p = Triple{1,2,3}
 p = probe(p, &p, 4)
 if p.x != 7 || p.y != 9 || p.z != 6: return 95
 87
""",
        "struct Triple { unsigned long long x, y, z; }; "
        "struct Triple probe(struct Triple a, const struct Triple *b, unsigned long long n)",
        "return (struct Triple){a.z + n, b->y + a.x + 6, b->x + a.y + b->z};",
        """volatile unsigned long long first = 1;
struct Triple p = {first, first + 1, first + 2};
p = probe(p, &p, 4);
return p.x == 7 && p.y == 9 && p.z == 6 ? 87 : 95;""",
        87,
    ),
    Case(
        "snapshot_and_spilled_indirect_argument",
        """struct Triple: x,y,z uint
extern probe(a,b,c,d,e,f,g,h uint, p Triple, tail byte) i32

later(p *Triple) byte uses mem:
 p.x = 13
 11

main() int uses mem:
 p = Triple{8,9,10}
 rc = probe(p=p, tail=later(&p), a=1, b=2, c=3, d=4, e=5, f=6, g=7, h=12)
 if p.x != 13: return 96
 rc as int
""",
        "struct Triple { unsigned long long x, y, z; }; "
        "int probe(unsigned long long a, unsigned long long b, unsigned long long c, unsigned long long d,"
        " unsigned long long e, unsigned long long f, unsigned long long g, unsigned long long h, "
        "struct Triple p, unsigned char tail)",
        "return a == 1 && g == 7 && h == 12 && p.x == 8 && p.y == 9 && p.z == 10 && tail == 11 ? 88 : 95;",
        """volatile unsigned long long first = 8;
return probe(1, 2, 3, 4, 5, 6, 7, 12, (struct Triple){first, first + 1, first + 2}, 11);""",
        88,
    ),
    Case(
        "str_record",
        """extern probe(s str, skip uint) str

main() int uses mem:
 s = probe("abc", 1)
 if s.len != 2 || *s.ptr != 'b': return 95
 89
""",
        "struct Text { const unsigned char *ptr; unsigned long long len; }; "
        "struct Text probe(struct Text s, unsigned long long skip)",
        "return (struct Text){s.ptr + skip, s.len - skip};",
        """volatile unsigned char first = 'a';
unsigned char s[3] = {first, first + 1, first + 2};
struct Text t = probe((struct Text){s, 3}, 1);
return t.len == 2 && t.ptr[0] == 'b' && t.ptr[1] == 'c' ? 89 : 95;""",
        89,
    ),
    Case(
        "mixed_spills",
        """extern probe(a,b,c,d,e,f,g,h f64, i f32, tag i8, j f32, a0 half,
 a1,a2,a3,a4,a5,a6 uint, low byte, k f64, hi half, tail f32) f64

main() int uses mem:
 probe(1.0,2.0,3.0,4.0,5.0,6.0,7.0,8.0,9.0,-19,10.0,65000,22,23,24,25,26,27,31,11.0,41,12.0) as int
""",
        "double probe(double a, double b, double c, double d, double e, double f, double g, double h, "
        "float i, signed char tag, float j, unsigned short a0, unsigned long long a1, "
        "unsigned long long a2, unsigned long long a3, unsigned long long a4, unsigned long long a5, "
        "unsigned long long a6, unsigned char low, double k, unsigned short hi, float tail)",
        """if (a != 1. || h != 8. || tag != -19 || a0 != 65000 || a6 != 27 || low != 31 || hi != 41)
    return -1.;
return i == 9.f && j == 10.f && k == 11. && tail == 12.f ? 42. : -1.;""",
        "return (int)probe(1., 2., 3., 4., 5., 6., 7., 8., 9.f, -19, 10.f, 65000, "
        "22, 23, 24, 25, 26, 27, 31, 11., 41, 12.f);",
        42,
    ),
    Case(
        "named_void_and_integer_spills",
        """extern probe(out *uint, a,b,c,d,e,f,g uint, lo i8, hi half, tail f32)

mark(seq *uint, next uint) uint uses mem:
 *seq = *seq * 10 + next
 next

main() int uses mem:
 out uint = 0
 seq uint = 0
 probe(out=&out, g=mark(&seq,1), hi=mark(&seq,2) as half, lo=-(mark(&seq,3) as i8),
  a=mark(&seq,4), b=5, c=6, d=7, e=8, f=9, tail=7.0)
 if seq != 1234: return 91
 out as int
""",
        "void probe(unsigned long long *out, unsigned long long a, unsigned long long b, "
        "unsigned long long c, unsigned long long d, unsigned long long e, unsigned long long f, "
        "unsigned long long g, signed char lo, unsigned short hi, float tail)",
        "*out = a == 4 && b == 5 && c == 6 && d == 7 && e == 8 && f == 9 && g == 1 "
        "&& lo == -3 && hi == 2 && tail == 7. ? 73 : 93;",
        "unsigned long long out = 0; probe(&out, 4, 5, 6, 7, 8, 9, 1, -3, 2, 7.); return (int)out;",
        73,
    ),
    Case(
        "leading_underscore",
        """extern "_probe" probe(n i16) i32 uses mem

main() int uses mem:
 probe(-17) as int
""",
        "int _probe(short n)",
        "return n == -17 ? 81 : 95;",
        "return _probe(-17);",
        81,
        "_probe",
    ),
)


def read_macho(data):
    """Read the segments and sections used by these freestanding ARM64 fixtures."""
    magic, cpu, _, _, count = struct.unpack_from("<IIIII", data)
    assert (magic, cpu) == (0xFEEDFACF, 0x0100000C), "expected a Mach-O ARM64 image"
    sections, segments = {}, {}
    entry = None
    imports = []
    pos = 32
    for _ in range(count):
        cmd, size = struct.unpack_from("<II", data, pos)
        if cmd == 0x19:  # LC_SEGMENT_64
            name, addr, length, fileoff, filesz, _, _, nsects = struct.unpack_from("<16sQQQQiiI", data, pos + 8)
            segments[name.rstrip(b"\0")] = (addr, length, data[fileoff:fileoff + filesz])
            for i in range(nsects):
                section_pos = pos + 72 + i * 80
                name, _, addr, length, fileoff, _, reloff, nrel = struct.unpack_from("<16s16sQQIIII", data, section_pos)
                relocs = [struct.unpack_from("<II", data, reloff + j * 8) for j in range(nrel)]
                sections[name.rstrip(b"\0")] = addr, data[fileoff:fileoff + length], relocs
        elif cmd == 0x80000028:  # LC_MAIN
            entry = struct.unpack_from("<Q", data, pos + 8)[0]
        elif cmd == 0x80000034:  # LC_DYLD_CHAINED_FIXUPS
            start, _ = struct.unpack_from("<II", data, pos + 8)
            _, _, table, names, count, fmt, compressed = struct.unpack_from("<7I", data, start)
            assert fmt == 1 and compressed == 0
            for i in range(count):
                encoded, = struct.unpack_from("<I", data, start + table + 4 * i)
                name = start + names + (encoded >> 9)
                imports.append(data[name:data.index(b"\0", name)])
        pos += size
    return segments, sections, entry, imports


def emulate(image, callee, *, clang_caller=False):
    from unicorn import Uc, UC_ARCH_ARM64, UC_HOOK_CODE, UC_MODE_ARM
    from unicorn.arm64_const import UC_ARM64_REG_LR, UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_W0

    segments, sections, entry, _ = read_macho(image)
    _, code, relocs = read_macho(callee)[1][b"__text"]
    assert not relocs, "C fixture callee must be self-contained"
    emu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    callee_addr, stack_addr, stop = 0x100100000, 0x20000000, 0x30000000
    stack_top = stack_addr + 0x10000
    emu.mem_map(callee_addr, 0x10000)
    emu.mem_write(callee_addr, code)
    emu.mem_map(stack_addr, 0x10000)
    emu.mem_write(stack_addr, b"\xa5" * 0x10000)
    if clang_caller:
        # The caller object has one ARM64_RELOC_BRANCH26 targeting probe.
        _, code, relocs = sections[b"__text"]
        (offset, info), = relocs
        branch = struct.unpack_from("<I", code, offset)[0]
        assert info >> 28 == 2 and branch in (0x14000000, 0x94000000)
        start = callee_addr + 0x1000
        branch |= ((callee_addr - start - offset) // 4) & 0x03FFFFFF
        emu.mem_write(start, code[:offset] + struct.pack("<I", branch) + code[offset + 4:])
    else:
        # Provide the sole dyld import. The executable uses its original entry and stub.
        for name, (addr, size, code) in segments.items():
            if name != b"__PAGEZERO":
                emu.mem_map(addr, size)
                if code:
                    emu.mem_write(addr, code)
        addr, got, _ = sections[b"__got"]
        assert len(got) == 8, "expected exactly one imported symbol"
        emu.mem_write(addr, struct.pack("<Q", callee_addr))
        start = segments[b"__TEXT"][0] + entry
    call_stack = []

    def record_sp(uc, _addr, _size, _data):
        call_stack.append(uc.reg_read(UC_ARM64_REG_SP))

    emu.hook_add(UC_HOOK_CODE, record_sp, begin=callee_addr, end=callee_addr)
    emu.reg_write(UC_ARM64_REG_LR, stop)
    emu.reg_write(UC_ARM64_REG_SP, stack_top)
    emu.emu_start(start, stop, timeout=2_000_000, count=100_000)
    assert len(call_stack) == 1 and call_stack[0] % 16 == 0, "callee requires 16-byte stack alignment"
    assert emu.reg_read(UC_ARM64_REG_PC) == stop, "caller did not return"
    assert emu.reg_read(UC_ARM64_REG_SP) == stack_top, "caller did not restore SP"
    return emu.reg_read(UC_ARM64_REG_W0) & 0xFF


def run_case(case, qq, clang, folder, release, probe, settings):
    folder.mkdir()
    qq_src = folder / "main.qq"
    qq_src.write_text(case.qq)
    callee_src = folder / "callee.c"
    callee_src.write_text(f"{case.signature} {{\n{case.body}\n}}\n")
    oracle_src = folder / "caller.c"
    oracle_src.write_text(f"{case.signature};\nint main(void) {{\n{case.caller}\n}}\n")
    callee, oracle = folder / "callee.o", folder / "caller.o"
    for source, obj in ((callee_src, callee), (oracle_src, oracle)):
        subprocess.run(
            [clang, "--target=arm64-apple-macos11", "-O2", "-ffreestanding", "-fno-stack-protector",
             "-c", str(source), "-o", str(obj)], check=True, timeout=30,
        )
    callee_bytes = callee.read_bytes()
    expected = emulate(oracle.read_bytes(), callee_bytes, clang_caller=True)
    assert expected == case.expect, f"Clang oracle {case.name}: {expected} != {case.expect}"
    out, plain, receipt = folder / "out", folder / "plain", folder / "receipt.json"
    build = [qq, "build", "-t", TARGET, *(["--release"] if release else []), qq_src]
    subprocess.run([*build, "--verify-output", "--receipt", receipt, "-o", out],
                   cwd=folder, env=settings, check=True, timeout=60)
    report = json.loads(receipt.read_bytes(), object_pairs_hook=unique_fields)
    check_receipt_schema(report, out, TARGET, True)
    if report["release"] is not release:
        raise ValueError(f"{folder.name} has the wrong receipt profile")
    replay_counts(probe, TARGET, out, report)
    subprocess.run([*build, "-o", plain], cwd=folder, env=settings, check=True, timeout=60)
    image = out.read_bytes()
    if image != plain.read_bytes():
        raise ValueError(f"{folder.name}: --verify-output changed the Mach-O image")
    expected_import = f"_{case.link_name}".encode()
    imports = read_macho(image)[3]
    assert imports == [expected_import], (case.name, imports, expected_import)
    return emulate(image, callee_bytes), expected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", default=os.environ.get("QQ_BIN", str(ROOT / "bin" / "qq")))
    parser.add_argument("--clang", default="clang")
    parser.add_argument("--out-dir", type=Path, help="keep artifacts in this directory")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Mach-O and ABI checks require Python assertions")
    clang = shutil.which(args.clang)
    if clang is None:
        parser.error("Clang with the ARM64 Darwin target is required")
    if importlib.util.find_spec("unicorn") is None:
        parser.error("the Unicorn Python package is required to run the ARM64 machine code")
    qq_path = shutil.which(args.qq)
    if qq_path is None:
        parser.error(f"compiler is not executable: {args.qq}")
    qq = str(Path(qq_path).resolve())

    settings = dict(os.environ, QQ_STD=str(ROOT / "std"))

    def check(folder, probe):
        failures = 0
        for case in CASES:
            for profile in ("checked", "release"):
                name = f"{case.name}-{profile}"
                got, expected = run_case(case, qq, clang, folder / name, profile == "release", probe, settings)
                print(f"{name}: qq {got}, Clang {expected}")
                failures += got != expected
        runs = 2 * len(CASES)
        print(f"{runs - failures}/{runs} Darwin ARM64 ABI and verifier receipt checks passed")
        return bool(failures)

    with tempfile.TemporaryDirectory(prefix="qq-a64-darwin-abi-") as name:
        work = Path(name).resolve()
        probe = build_probe(qq, ROOT, work, settings, direct=direct_runner("x86_64-linux", ROOT) == ())
        folder = args.out_dir.resolve() if args.out_dir is not None else work / "runs"
        folder.mkdir(parents=True, exist_ok=True)
        return check(folder, probe)


if __name__ == "__main__":
    raise SystemExit(main())
