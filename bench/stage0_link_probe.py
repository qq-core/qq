"""Observe C compiler invocations during Stage 0 link tests."""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path


def run(qqc: Path, args: list[str], cwd: Path, env: dict[str, str], code: int = 0):
    p = subprocess.run([str(qqc), *args], cwd=cwd, env=env, text=True, capture_output=True, timeout=60)
    if p.returncode != code:
        raise AssertionError((args, p.returncode, p.stdout, p.stderr))
    return p


def check_payload(tool, output, cwd, env, expected):
    printed = run(output, [], cwd, env).stdout
    if printed != expected:
        raise AssertionError(
            f"{tool.name} ran {output} and printed a different payload "
            f"({len(printed)} characters, expected {len(expected)})"
        )


def split_fixture(payload, probe):
    functions = []
    for i in range(24):
        start = f"split_{i - 1}(n)" if i else "n"
        functions.append(f"split_{i}(n int) int:\n p = {start}\n" + " p += 1\n" * 48 + " p\n")
    return (
        probe + "".join(functions) + 'main() int uses io mem:\n'
        ' if probe()!=7 || split_23(0)!=1152: return 1\n'
        f' io.print("{payload}")\n'
        ' 0\n'
    )


def _compiler_calls(tool, root, source, env, extra_args, output):
    out = root / output
    if os.name != "posix":
        run(tool, ["build", "-t", "native", *extra_args, "-o", str(out), str(source)], root, env)
        return out, []
    clang = shutil.which("clang")
    if not clang:
        raise AssertionError("clang is required to inspect split compiler calls")
    wrapper_dir = root / "compiler wrapper"
    wrapper_dir.mkdir(exist_ok=True)
    wrapper = wrapper_dir / "clang"
    log = wrapper_dir / "calls.jsonl"
    log.unlink(missing_ok=True)
    caller_temp = wrapper_dir / "caller temp"
    caller_temp.mkdir(exist_ok=True)
    wrapper.write_text(
        "#!/usr/bin/env python3\nimport json, os, sys\n"
        "values = [os.getenv(key) for key in ('TMPDIR', 'TMP', 'TEMP')]\n"
        "with open(os.environ['QQ_COMPILER_LOG'], 'ab', buffering=0) as log:\n"
        "    log.write((json.dumps([sys.argv[1:], values]) + '\\n').encode())\n"
        f"os.execv({clang!r}, [{clang!r}, *sys.argv[1:]])\n"
    )
    wrapper.chmod(0o755)
    probe_env = dict(env, QQ_COMPILER_LOG=str(log), TMPDIR=str(caller_temp), TMP=str(caller_temp),
                     TEMP=str(caller_temp), PATH=f"{wrapper_dir}{os.pathsep}{env.get('PATH', os.defpath)}")
    run(tool, ["build", "-t", "native", *extra_args, "-o", str(out), str(source)], root, probe_env)
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    for args, values in calls:
        staged = Path(args[args.index("-o") + 1]).resolve().parent
        if values != [str(staged)] * 3 or staged == caller_temp.resolve():
            raise AssertionError((tool, args, values))
        if staged.exists():
            raise AssertionError((tool, staged))
    if any(caller_temp.iterdir()):
        raise AssertionError(caller_temp)
    return out, calls


def _check_compiler_debug_args(args, *, debug, split, optimized):
    staged = Path(args[args.index("-o") + 1]).parent
    if ("-g" in args) != debug:
        raise AssertionError(args)
    maps = [arg for arg in args if arg.startswith(("-ffile-prefix-map=", "-fdebug-prefix-map="))]
    required_maps = []
    if (debug and "=" not in str(staged)) or (split and not debug):
        required_maps.append(f"-ffile-prefix-map={staged}=.")
    if debug and "=" not in str(staged):
        required_maps.append(f"-fdebug-prefix-map={staged}=.")
    if maps != required_maps:
        raise AssertionError((maps, required_maps, args))
    shrink = any(pair == ("-mllvm", "-enable-shrink-wrap=false") for pair in zip(args, args[1:]))
    if shrink != (debug and optimized and sys.platform == "linux"):
        raise AssertionError(args)

def single_link_configs(tool, root, source, env, runtime_env, extra_args, equal_root):
    equal_source = equal_root / source.name
    equal_source.write_text(source.read_text())
    for directory, fixture, flags in (
        (root, source, ("-g", "-O0")),
        (root, source, ("-g", "--release", "-O2")),
        (root, source, ("--release", "-O2")),
        (equal_root, equal_source, ("-g", "--release", "-O2")),
    ):
        out, calls = _compiler_calls(tool, directory, fixture, env, (*flags, *extra_args), "single-linked-app")
        if len(calls) != 1 or "-c" in calls[0][0]:
            raise AssertionError(calls)
        _check_compiler_debug_args(calls[0][0], debug="-g" in flags, split=False, optimized="-O2" in flags)
        run(out, [], directory, runtime_env)


def _check_split_debug_rows(out, root, source, env):
    readelf = shutil.which("readelf")
    if not readelf:
        return
    with out.open("rb") as image:
        if image.read(4) != b"\x7fELF":
            return
    rows = run(Path(readelf), ["--debug-dump=decodedline", str(out)], root, env).stdout
    matches = re.findall(r"^large\.qq\s+(\d+)\s+(0x[0-9a-fA-F]+)\b", rows, re.M)
    if not matches:
        raise AssertionError(rows[:512])
    if "=" in str(root):
        addr2line = shutil.which("addr2line") or shutil.which("llvm-addr2line")
        if addr2line:
            row, addr = matches[0]
            resolved = run(Path(addr2line), ["-e", str(out), addr], root, env).stdout.strip()
            if resolved.split(" (discriminator ", 1)[0] != f"{source.resolve()}:{row}":
                raise AssertionError((source, row, resolved))
        return
    if "qq_link_" in rows:
        raise AssertionError(rows[:512])
    mapped = {int(row) for row, _ in matches}
    starts = [n for n, line in enumerate(source.read_text().splitlines(), 1)
              if line.startswith(("split_", "main("))]
    missing = [lo for lo, hi in zip(starts, starts[1:]) if not any(lo <= row < hi for row in mapped)]
    if len(starts) != 25 or missing:
        raise AssertionError((starts, missing))


def split_compiler_env(tool, root, source, env, extra_args=(), *, stage0=False, debug=False):
    out, calls = _compiler_calls(tool, root, source, env, extra_args, "split-linked-app")
    if os.name != "posix":
        return out
    unit_names = [Path(args[args.index("-c") + 1]).stem for args, _ in calls if "-c" in args]
    links = [args for args, _ in calls if "-c" not in args]
    split_units = sum(s.startswith("u") and s[1:].isdigit() for s in unit_names)
    if split_units < 2 or len(links) != 1:
        raise AssertionError((tool, calls))
    if stage0 or debug:
        for args, _ in calls:
            if "-c" in args:
                _check_compiler_debug_args(args, debug=debug, split=True, optimized="-O2" in extra_args)
            elif "-enable-shrink-wrap=false" in args or any(
                arg.startswith(("-ffile-prefix-map=", "-fdebug-prefix-map=")) for arg in args
            ):
                raise AssertionError(args)
    if debug and ("-O0" in extra_args or "=" in str(root)):
        _check_split_debug_rows(out, root, source, env)
    return out
