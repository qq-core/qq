#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Compare direct Win64 environment lookups with the wide Windows API."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
ORACLE = ROOT / "bench/fixtures/win_env_names.c"
PROFILES = ("dev", "release")
LOCALES = {1252: "en_US", 932: "ja_JP"}
SOURCE = """import std/io
import std/os

show(label, name str) uses io:
 io.print(label)
 if value=os.env(name) { io.print("=present:"); io.println(value) }
 else: io.println("=missing")

main() int uses io:
 if os.argc()!=1||os.argv(0).len==0: return 3
 held=os.env("QQ_ENV_PLAIN") ?? ""
"""
BASE = "QQ_ENV_"


def data(cp):
    accent, lower = ("É", "é") if cp == 1252 else ("Я", "я")
    unrepresentable = "雪" if cp == 1252 else "☃"
    rows = [
        ("=C:", "C:\\"),
        (BASE + "CASE_" + accent, "accent"),
        (BASE + "FALLBACK_" + unrepresentable, "unrepresentable"),
        (BASE + "PLAIN", " plain=value "),
        (BASE + "PUNCT＂", "full-width quote"),
        (BASE + "SEP＝TAIL", "full-width equals"),
        (BASE + "VALUE", "left＝雪right"),
        (BASE + "PAREN[", "bracket"),
        ("ZZZ_QQ_ENV_EMPTY", ""),
    ]
    cases = [
        ("accent-exact", BASE + "CASE_" + accent),
        ("accent-fold", BASE + "CASE_" + lower),
        ("empty", "ZZZ_QQ_ENV_EMPTY"),
        ("fallback-alias", BASE + "FALLBACK_?"),
        ("ascii-fold", BASE.lower() + "plain"),
        ("quote-alias", BASE + 'PUNCT"'),
        ("equals-delimiter", BASE + "SEP"),
        ("value", BASE + "VALUE"),
        ("missing", BASE + "MISSING"),
        ("punctuation", BASE + "PAREN{"),
    ]
    if cp == 932:
        rows.append((BASE + "PAIR_ソ表ャ", "ソ表ャ"))
        cases.extend([("exact-pair", BASE + "PAIR_ソ表ャ"), ("exact-fullwidth", BASE + "SEP＝TAIL")])
    for n in (128, 129):
        key = BASE + "q" * (n - len(BASE) - 1)
        rows.append((key + "X", f"length {n}"))
        cases.extend([(f"hit-{n}", key + "x"), (f"miss-{n}", key + "Y")])
    wide = BASE + "WIDE_" + accent * 192
    rows.append((wide, "heap conversion"))
    cases.append(("wide-heap", wide.lower()))
    # The public qq wrapper rejects empty and embedded NUL names.
    # Drive pseudo-variables have always been omitted by the direct runtime.
    cases.extend([("empty-name", b""), ("embedded-nul", (BASE + "PLAIN\0extra").encode()), ("drive", b"=C:")])
    if cp == 932:
        cases.append(("invalid-heap", b"x" * 128 + b"\x83"))
    return sorted(rows, key=lambda row: row[0].upper()), cases


def generate(root, cp):
    rows, cases = data(cp)

    def wide(text):
        return "L" + json.dumps(text, ensure_ascii=False)


    c_rows = [wide(k + "=" + v)[:-1] + r'\0"' for k, v in rows]
    c_cases = [f'    {{"{label}", {wide(name) if isinstance(name, str) else "NULL"}}},'
               for label, name in cases]
    lines = [f"#define PROBE_CP {cp}u", "static const wchar_t probe_env[] =", *c_rows, ";",
             "static const struct probe probes[] = {", *c_cases, "};"]
    (root / "win_env_cases.h").write_text("\n".join(lines) + "\n", encoding="utf-8")
    qq = [SOURCE.rstrip()]
    for label, name in cases:
        b = name.encode(f"cp{cp}") if isinstance(name, str) else name
        raw = "".join(f"\\x{ch:02x}" for ch in b)
        qq.append(f' show("{label}","{raw}")')
    qq.extend([' io.print("borrowed-repeat=present:")', ' io.println(held)', ' 0'])
    path = root / "lookup.qq"
    path.write_text("\n".join(qq) + "\n", encoding="ascii")
    return path


def inherited():
    keys = ("PATH", "TMPDIR", "TEMP", "TMP", "SystemRoot", "WINDIR", "COMSPEC")
    return {key: os.environ[key] for key in keys if key in os.environ}


def build(qq, sdk, root, cp, prefix):
    src = generate(root, cp)
    settings = {**inherited(), "QQ_STD": str(sdk), "QQ_NO_CACHE": "1"}
    images = []
    for profile in PROFILES:
        flags = ["--release"] if profile == "release" else []
        key = f"{prefix}-{profile}"
        exe = root / f"{key}.exe"
        cmd = [qq, "build", "-t", "x86_64-windows", *flags, src]
        receipt = root / f"{key}.json"
        subprocess.run([*cmd, "--verify-output", "--receipt", receipt, "-o", exe],
                       env=settings, check=True, timeout=60)
        ordinary = root / f"{key}-ordinary.exe"
        subprocess.run([*cmd, "-o", ordinary], env=settings, check=True, timeout=60)
        check_artifact(receipt, exe, ordinary, profile)
        images.append(exe)
    return images


def check_artifact(receipt, exe, ordinary, profile):
    meta = json.loads(receipt.read_bytes())
    image = exe.read_bytes()
    if meta["target"] != "x86_64-windows" or meta["backend_verified"] is not True:
        raise AssertionError(meta)
    if meta["release"] is not (profile == "release") or meta["artifact_sha256"] != hashlib.sha256(image).hexdigest():
        raise AssertionError(meta)
    if ordinary.read_bytes() != image:
        raise AssertionError(f"verified and ordinary builds differ for {exe.name}")


def check_probe(result):
    result.check_returncode()
    diagnostics = result.stderr.lower()
    if b"page fault" in diagnostics or b"unhandled exception" in diagnostics:
        raise AssertionError(result.stderr)


def check_output(cp, exe, expected, result):
    if result != expected:
        raise AssertionError((cp, exe, expected, result))


def wine_settings(root, cp):
    locales = root / "locales"
    home = root / "home"
    locales.mkdir(exist_ok=True)
    home.mkdir(exist_ok=True)
    loc = LOCALES[cp] + ".UTF-8"
    subprocess.run(["localedef", "--no-archive", "-i", LOCALES[cp], "-f", "UTF-8", locales / loc],
                   check=True, timeout=30)
    settings = dict(inherited(), LANG=loc, LC_ALL=loc, LOCPATH=str(locales), HOME=str(home),
                    XDG_CONFIG_HOME=str(home / "config"), XDG_DATA_HOME=str(home / "data"),
                    XDG_CACHE_HOME=str(home / "cache"), WINEPREFIX=str(root / "wine"), WINEARCH="win64",
                    WINEDEBUG="-all", WINEDLLOVERRIDES="winemenubuilder.exe,mscoree,mshtml=")
    return settings


def oracle(cc, root, runner, settings, programs):
    exe = root / "oracle.exe"
    subprocess.run([cc, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-municode",
                    "-I", root, ORACLE, "-o", exe], check=True, timeout=60)
    outputs = []
    for image in [exe, *programs]:
        output = root / f"{image.stem}.out"
        result = subprocess.run([*runner, exe, ".\\" + image.name, output.name], cwd=root, env=settings,
                                capture_output=True, timeout=90)
        check_probe(result)
        outputs.append(output.read_bytes())
    return outputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / ("qq.exe" if os.name == "nt" else "qq"))
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    parser.add_argument("--wine", type=Path)
    parser.add_argument("--cc")
    parser.add_argument("--allow-build-only", action="store_true")
    args = parser.parse_args()
    cc = args.cc or shutil.which("x86_64-w64-mingw32-gcc")
    profiles, runner, server = list(LOCALES), [], None
    if os.name == "nt":
        import ctypes
        profiles = [ctypes.windll.kernel32.GetACP()]
        if profiles[0] not in LOCALES:
            cc, profiles = None, [1252]
    else:
        wine = args.wine or shutil.which("wine64") or Path("/usr/lib/wine/wine64")
        if Path(wine).is_file() and shutil.which("localedef"):
            runner = [Path(wine).resolve()]
            server = shutil.which("wineserver")
        else:
            cc = None
    if not cc and not args.allow_build_only:
        parser.error("runtime checks require MinGW and supported Windows or Wine code pages")
    with tempfile.TemporaryDirectory(prefix="qq_win_env_") as temp:
        for cp in profiles:
            root = Path(temp) / str(cp)
            root.mkdir()
            programs = build(args.qq.resolve(), args.std.resolve(), root, cp, "direct")
            if not cc:
                print(f"PASS verified CP{cp} PE builds. Runtime checks skipped.")
                continue
            settings = wine_settings(root, cp) if runner else None
            try:
                expected, *direct = oracle(cc, root, runner, settings, programs)
                for exe, result in zip(programs, direct, strict=True):
                    check_output(cp, exe, expected, result)
            finally:
                if server:
                    subprocess.run([server, "-k"], env=settings, capture_output=True, timeout=15)
            print(f"PASS Win64 CP{cp} environment names and retained values in development and release")


if __name__ == "__main__":
    main()
