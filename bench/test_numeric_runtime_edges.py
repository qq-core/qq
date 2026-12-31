#!/usr/bin/env python3
"""Check integer and float edge behavior across interpreters and runtime targets."""

import argparse
from fractions import Fraction
from itertools import zip_longest
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile

from direct_host import OutputMismatch, direct_runner
from direct_linux import TARGETS, fixture_receipt, programs
from elf64_text import parse_elf64_text
from emu_smoke import HAS_UNICORN, run_raw_rv32_kernel

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "tests/qq/numeric_runtime_edges.qq"
FUZZ_SOURCE = ROOT / "tests/qq/print_f_g15_edges.qq"
EXPECTED = (
    b"nan\nnan\nnan\nnan\nnan\ninf\n-inf\n0\n-0\n1.23456789012346\n4.94065645841247e-324\n1e+308\n"
    b"-134230117523190\n134230117523192\n8.51030949818698e-262\n0.0001\n1e+15\n"
    b"999999999999999\n1e+15\n-1e+15\n1.79769313486232e+308\n"
    b"-2.38418579101562e-07\n1e+15\n1.00000000000001e+15\n1e+16\n1.00000000000001e+16\n1e+15\n"
)


# In round_peak the first update leaves a finite operand in the scratch register used for y.
ROUNDING_SOURCE = '''
import std/math

round_tree(x, seed f64) f64:
 acc = seed
 acc += math.trunc(x) + math.ceil(x)
 acc *= math.floor(x) + math.round(x)
 acc

round_peak(x, y, seed f64) f64:
 acc = seed
 acc min= math.round(x)
 acc max= math.round(y)
 acc

main() uses io:
 for bits in [@BITS@]:
  x = math.f64_from_bits(bits)
  print_u(math.f64_bits(math.trunc(x)))
  print_u(math.f64_bits(math.floor(x)))
  print_u(math.f64_bits(math.ceil(x)))
  print_u(math.f64_bits(math.round(x)))
 x = if args_len() == 1: 1.5 else: 2.75
 print_f(round_tree(x, 5.25))
 print_f(round_tree(-x, 5.25))
 snan = math.f64_from_bits(0xfff0_0000_0000_0012)
 print_u(math.f64_bits(math.abs_f(snan)))
 print_u(math.f64_bits(math.sqrt(snan)))
 print_f(round_peak(x, snan, 1.25))
 inf = math.f64_from_bits(0x7ff0_0000_0000_0000)
 print_f(round_peak(x, inf, 1.25))
'''


def verified_profiles(selfhost, source, target, profiles):
    digest = None
    for name, flags in profiles:
        artifact = source.parent / name
        result = subprocess.run(
            [selfhost, "build", *flags, "-t", target, "--verify-output", "--receipt", "-", "-o", artifact, source],
            cwd=ROOT, check=True, stdout=subprocess.PIPE, timeout=60,
        )
        proof = fixture_receipt(result.stdout, artifact, target, "--release" in flags)
        # The RV32 division image contains only four-byte instructions, with no trailing data.
        if target == "riscv32-raw" and proof["verified_instructions"] * 4 != proof["artifact_bytes"]:
            raise ValueError(f"{source}: instruction count does not cover the raw image")
        if digest is not None and digest != proof["source_sha256"]:
            raise ValueError(f"{source} {target}: source digest changed between profiles")
        digest = proof["source_sha256"]
        yield artifact


def check_f32_literals(selfhost, directory, profiles):
    # A source decimal rounds through binary64, then to binary32, even at a halfway point.
    decimals = ("-0.0", "0.0", "-0.1", "0.1", "1.0000000596046448", "1.000000178813934326171875",
                "3.4028234663852886e38", "1.401298464324817e-45", "-7.006492321624085e-46")
    rounded = (struct.unpack("<f", struct.pack("<f", float(s)))[0] for s in decimals)
    expected = b"".join(b"%d\n" % struct.unpack("<Q", struct.pack("<d", x)) for x in rounded)
    names = [f"V{i}" for i in range(len(decimals))]
    sizes = {}
    for kind, values in (("named", names), ("inline", decimals)):
        lines = ["import std/math"]
        if kind == "named":
            lines.extend(f"const {name} f32 = {s}" for name, s in zip(names, decimals))
        lines.append("value(i uint) f32:")
        lines.extend(f" if i == {i}: return {s}" for i, s in enumerate(values[:-1]))
        lines.extend((f" {values[-1]}", "main() uses io:", f" for i..{len(values)}: print_u(math.f64_bits(value(i)))"))
        source = directory / f"{kind}.qq"
        source.write_text("\n".join(lines) + "\n")
        for target in TARGETS:
            runner = direct_runner(target, ROOT)
            if runner is None:
                raise RuntimeError(f"no runner available for {target}")
            for artifact in verified_profiles(selfhost, source, target, profiles):
                tag = f"{target} {artifact.name} f32 literals"
                compare([*runner, artifact], f"{tag} {kind}", expected)
                _, size = parse_elf64_text(artifact.read_bytes())
                if kind == "named":
                    sizes[tag] = size
                elif size > sizes[tag]:
                    raise AssertionError(f"{tag}: inline .text {size} bytes exceeds named {sizes[tag]}")


def check_rounding_payloads(selfhost, directory):
    sign, inf, one, half = 1 << 63, 0x7ff0000000000000, 0x3ff0000000000000, 0x3fe0000000000000
    quiet, signal = inf | (1 << 51), inf | 0x12
    special = (signal, sign | signal, quiet | 0x15, sign | quiet | 0x15, inf, sign | inf, sign)
    cases = [(bits, (bits,) * 4) for bits in special]
    cases.extend((
        (sign | 1, (sign, sign | one, sign, sign)),
        (half - 1, (0, 0, one, 0)),
        (half, (0, 0, one, one)),
        (sign | half, (sign, sign | one, sign, sign | one)),
    ))
    directory.mkdir()
    source = directory / "rounding_payloads.qq"
    source.write_text(ROUNDING_SOURCE.replace("@BITS@", ", ".join(hex(bits) for bits, _ in cases)))
    prefix = "".join(f"{value}\n" for _, values in cases for value in values)
    suffix = f"{signal}\n{quiet}\n1.25\ninf\n"
    target = "aarch64-linux"
    runner = direct_runner(target, ROOT)
    if runner is None:
        raise RuntimeError(f"no runner available for {target}")
    profiles = (("checked", ()), ("release", ("--release", "-O3")))
    check_f32_literals(selfhost, directory, profiles)
    for artifact in verified_profiles(selfhost, source, target, profiles):
        profile = artifact.name
        compare([*runner, artifact], f"{target} {profile} rounding payloads",
                (prefix + "24.75\n-13\n" + suffix).encode())
        compare([*runner, artifact, "alt"], f"{target} {profile} rounding tree",
                (prefix + "51.25\n-7.5\n" + suffix).encode())


def check_scales(binary):
    """Check the direct_float table and rounding margin for all binary64 exponents."""
    data = binary.read_bytes()
    fine = [10**r << (64 - (10**r).bit_length()) for r in range(16)]
    start = data.index(struct.pack("<16Q", *fine)) + 128
    two, ten = Fraction(2), Fraction(10)
    for b in range(-1074, 1024):
        q = b * 78913 >> 18
        if not ten**q <= two**b < ten**(q + 1):
            raise ValueError(f"{binary}: wrong decimal exponent at {b}")
        k = 14 - q
        j, r = divmod(k, 16)
        off = start + 16 * (j + 19)
        coarse = int.from_bytes(data[off:off + 16], "little")
        c = coarse * fine[r] >> 64
        shift = 50 - b - (k * 217706 >> 16) + (c >> 127)
        if not 1 <= shift <= 5:
            raise ValueError(f"{binary}: invalid scale shift {shift} at {b}")
        scale = ten**k * two**(b - 52 + shift)
        # A 53-bit significand amplifies the positive error by less than 2^53.
        if not 0 <= Fraction(c, 1 << 128) - scale < two**-121:
            raise ValueError(f"{binary}: scale error exceeds rounding margin at {b}")
        # Continued fraction convergents minimize |m*scale - n| up to the next
        # denominator. For exact multiples, gcd gives the smallest nonzero residue.
        d = scale.denominator
        a, z = d, scale.numerator % d
        prev, m = 0, 1
        while z and prev + (a // z) * m < 1 << 53:
            prev, m = m, prev + (a // z) * m
            a, z = z, a % z
        if (z or a) << 62 <= d:
            raise ValueError(f"{binary}: insufficient rounding margin at {b}")


def output(command):
    result = subprocess.run(command, cwd=ROOT, capture_output=True, timeout=60)
    if result.returncode or result.stderr:
        raise OutputMismatch(command, result.returncode, result.stdout, result.stderr)
    return result.stdout


def assert_bytes(tag, got, expected):
    if got == expected:
        return
    pairs = zip_longest(expected.splitlines(True), got.splitlines(True))
    diff = [(i, a, b) for i, (a, b) in enumerate(pairs, 1) if a != b]
    raise AssertionError(f"{tag}: {len(diff)} mismatched lines: {diff[:8]}")


def compare(command, tag, expected):
    assert_bytes(tag, output(command), expected)


def python_g15_reference():
    mask = (1 << 64) - 1
    seed = 0x7a5b2231d9
    lines = []
    for _ in range(1000):
        seed = (seed ^ (seed << 13)) & mask
        seed = (seed ^ (seed >> 7)) & mask
        seed = (seed ^ (seed << 17)) & mask
        value = struct.unpack("<d", struct.pack("<Q", seed))[0]
        lines.append(format(value, ".15g"))
    return ("\n".join(lines) + "\n").encode("ascii")


def check_source(stage0, selfhost, source, expected, directory):
    directory.mkdir()
    tag = source.stem
    compare([stage0, "run", "-O3", "-t", "c11", source], f"Stage 0 C11 {tag}", expected)
    for target in ("interp", "wasm32"):
        compare([selfhost, "run", "-t", target, source], f"Selfhost {target} {tag}", expected)
    c_file, exe = directory / "prog.c", directory / "prog"
    subprocess.run([selfhost, "build", "--release", "-t", "c11", "-o", c_file, source],
                   cwd=ROOT, check=True, timeout=60)
    subprocess.run([shutil.which("cc") or "cc", "-O3", c_file, "-lm", "-lpthread", "-o", exe],
                   cwd=ROOT, check=True, timeout=60)
    compare([exe], f"Selfhost C11 {tag}", expected)
    for target, command in zip(TARGETS, programs(str(selfhost), directory, (tag,))):
        compare(command, f"Selfhost {target} {tag}", expected)
        if source == FUZZ_SOURCE:
            check_scales(Path(command[-1]))


def check_float_precision(selfhost, directory):
    gcc = shutil.which("gcc")
    if not gcc:
        return
    flags = [gcc, "-std=c11", "-mfpmath=387", "-fexcess-precision=standard"]
    macros = subprocess.run([*flags, "-dM", "-E", "-x", "c", "-"], input=b"", capture_output=True, timeout=10)
    if macros.returncode or b"__SSE2__" not in macros.stdout or b"__FLT_EVAL_METHOD__ 2" not in macros.stdout:
        return
    # Halfway rounds to even. The extra term disappears if the sum is rounded to x87 precision first.
    source = directory / "halfway.qq"
    source.write_text("""rounded(i uint) int:
 x=i as f64
 half=x/9007199254740992.0
 if x+half!=x: return 1
 if x+(half+half/4096.0)==x: return 2
 0

main() int: rounded(1)
""", encoding="utf-8")
    c_file, exe = directory / "halfway.c", directory / "halfway"
    for mode in ([], ["--mir"]):
        output([selfhost, "build", "--release", *mode, "-t", "c11", "-o", c_file, source])
        output([*flags, "-O0", c_file, "-o", exe])
        compare([exe], f"C11 rounding {mode}", b"")


def check_rv32_division(selfhost, directory):
    directory.mkdir()
    source = directory / "wide_division.qq"
    source.write_text('''signed_ok(n, d, q, r int) bool: n / d == q && n % d == r
unsigned_ok(n, d, q, r uint) bool: n / d == q && n % d == r

main() int:
 if !signed_ok(-3000000007, 7, -428571429, -4): return 1
 if !signed_ok(7, -3000000007, 0, 7): return 2
 if !signed_ok(-8, -3, 2, -2): return 3
 low = -9223372036854775807 - 1
 if !signed_ok(low, -1, low, 0): return 4
 if !unsigned_ok(0xffff_ffff_ffff_ffff, 0x1_0000_0000, 0xffff_ffff, 0xffff_ffff): return 5
 0
''', encoding="utf-8")
    profiles = (("dev.raw", ("--freestanding",)), ("release.raw", ("--freestanding", "--release")))
    for image in verified_profiles(selfhost, source, "riscv32-raw", profiles):
        if HAS_UNICORN:
            outcome = run_raw_rv32_kernel(image, aligned_reads=True, aligned_writes=True)
            if outcome != (b"", 0):
                raise ValueError(f"{image}: unexpected division result {outcome!r}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    os.environ["QQ_STD"] = str(ROOT / "std")
    os.environ["QQ_NO_CACHE"] = "1"
    stage0, selfhost = args.stage0.resolve(), args.selfhost.resolve()
    compare([stage0, "run", "-t", "interp", SOURCE], "Stage 0 interp", EXPECTED)
    reference = output([stage0, "run", "-t", "interp", FUZZ_SOURCE])
    assert_bytes("Stage 0 interp Python .15g oracle", reference, python_g15_reference())
    with tempfile.TemporaryDirectory(prefix="qq-numeric-edges-") as directory:
        temp = Path(directory).resolve()
        check_float_precision(selfhost, temp)
        check_rv32_division(selfhost, temp / "division")
        check_source(stage0, selfhost, SOURCE, EXPECTED, temp / "edges")
        check_source(stage0, selfhost, FUZZ_SOURCE, reference, temp / "patterns")
        check_rounding_payloads(selfhost, temp / "rounding")
    print("PASS numeric edge parity across Stage 0 and Selfhost targets")


if __name__ == "__main__":
    main()
