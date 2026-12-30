"""Check runtime shift counts and all three 64-bit shift results."""
import struct
import subprocess


def check_shift_results(work, machine, release):
    cmd = [*machine, "-display", "none", "-monitor", "none", "-serial", "stdio", "-no-reboot",
           "-kernel", "image.bin", "-device", "loader,file=shift-input.bin,addr=0x20001000,force-raw=on"]
    mask = (1 << 64) - 1
    for value in (0x8123456789abcdef, 0x7123456789abcdef):
        signed = value if value < (1 << 63) else value - (1 << 64)
        for count in (0, 1, 31, 32, 33, 63, 64, 97, (1 << 32) + 32):
            (work / "shift-input.bin").write_bytes(struct.pack("<QQ", value, count))
            n = count & 63
            expected = struct.pack("<QQq", (value << n) & mask, value >> n, signed >> n)
            p = subprocess.run(cmd, cwd=work, input=b"", capture_output=True, check=True, timeout=10)
            if p.stdout != expected:
                raise AssertionError((value, count, p.stdout.hex(), expected.hex()))
    print(f"PASS Cortex-M4 {'release' if release else 'debug'} variable 64-bit shifts and masked counts")
