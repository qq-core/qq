#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Verify Win64 directory operations on CP932 filenames containing backslash bytes."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from direct_host import verified_artifact

ROOT = Path(__file__).resolve().parents[1]
SOURCE = r'''import std/fs
import std/io
import std/os
import std/str

probe(path, label, self_name str) int uses io alloc:
 entries = fs.list_dir(path) !io:
  io.println(f"{label} listing error")
  return 1
 seen = 0
 for i..entries.len():
  name = entries.name(i)
  kind = entries.kind(i)
  if name == "leaf\x95\x5c" && kind == fs.PK_FILE: seen |= 1
  elif name == "nested" && kind == fs.PK_DIR: seen |= 2
  elif name == self_name && kind == fs.PK_DIR: seen |= 4
  elif name == f"{self_name}.decoy" && kind == fs.PK_FILE: seen |= 8
 if entries.len() == 2 && seen == 3:
  io.println(f"{label} children leaf:file nested:dir")
  return 0
 if entries.len() == 2 && seen == 12:
  io.println(f"{label} siblings self:dir decoy:file")
  return 1
 io.println(f"{label} unexpected entries={entries.len()} seen={seen}")
 1

reject_listing(path str) bool uses io alloc:
 use entries = fs.list_dir(path) !_: return true
 false

kinds(path str) bool uses io alloc:
 file = f"{path}\\leaf\x95\x5c"
 missing = f"{path}\\missing\x95\x5c"
 if fs.path_kind(path) != fs.PK_DIR || fs.path_kind(file) != fs.PK_FILE: return false
 if fs.path_kind(missing) != fs.PK_MISSING: return false
 use empty = fs.list_dir(f"{path}\\nested") !_: return false
 empty.len() == 0 && reject_listing(file) && reject_listing(missing)

suite(root, label str) int uses io alloc:
 trail_backslash = "\x83\x5c"
 trail_lead_value = "\x83\x83"
 first = f"{root}\\{trail_backslash}"
 second = f"{root}\\{trail_lead_value}"
 bare = probe(first, f"{label}-bare", trail_backslash)
 separated = probe(f"{first}\\", f"{label}-real-separator", trail_backslash)
 after_pair = probe(f"{second}\\", f"{label}-separator-after-pair", trail_lead_value)
 if !kinds(first) || !kinds(second):
  io.println(f"{label} wrong path kind or listing result")
  return 1
 failed = bare + separated + after_pair
 for scope in ["replacement", "best-fit"]:
  path = f"{root}\\{scope}"
  if fs.path_kind(f"{path}\\leaf\x95\x5c") != fs.PK_FILE || !reject_listing(path):
   io.println(f"{label} {scope} listing must fail")
   failed += 1
 failed

mkdir_cases(root str, extended bool) int uses io alloc:
 for suffix in ["terminal\\\x83\x5c", "trailing\\\x95\x5c\\", "parent\\\x83\x5c\\child", "interior\\\x83\x5cword\\child", "pair\\\x83\x83\\child"]:
  dst = f"{root}\\{suffix}"
  fs.mkdir_all(dst.as_str()) !io: return 1
 parent = f"{root}\\parent\\\x83\x5c"
 if !extended:
  leaf = f"{parent.as_str()}\\direct"
  fs.make_dir(leaf.as_str()) !io: return 2
 entries = fs.walk_dir(parent.as_str()) !io: return 3
 sep = if extended: "\\" else: "/"
 if entries.len() != (if extended: 1 else: 2) || entries.name(0) != f"{parent.as_str()}{sep}child": return 4
 if !extended && entries.name(1) != f"{parent.as_str()}{sep}direct": return 4
 remove = f"{root}\\removed\\\x83\x5c"
 fs.remove_all(remove.as_str()) !io: return 5
 return 0

main() int uses io alloc:
 plain = suite("tree", "ordinary")
 cwd = os.cwd() !io: return 3
 extended = str.buf_from("\\\\?\\")
 for byte in cwd.as_str(): extended.push_byte(if byte == '/': '\\' else: byte)
 base = extended.len
 extended.push("\\tree")
 long = suite(extended.as_str(), "extended")
 if plain + long != 0: return 2
 extended.truncate(base)
 extended.push("\\mkdir-extended")
 plain_mkdir = mkdir_cases("mkdir-ordinary", false)
 extended_mkdir = mkdir_cases(extended.as_str(), true)
 if plain_mkdir + extended_mkdir != 0:
  io.println(f"directory operations ordinary={plain_mkdir} extended={extended_mkdir}")
  return 4
 0
'''


def windows_runner(root, wine):
    if os.name == 'nt':
        import ctypes
        api = ctypes.windll.kernel32
        code_page = api.GetACP() if api.AreFileApisANSI() else api.GetOEMCP()
        if code_page != 932:
            raise RuntimeError('This fixture requires Windows file code page 932')
        return [], None, None
    wine = wine or shutil.which('wine64') or '/usr/lib/wine/wine64'
    wine = Path(wine).resolve(strict=True)
    locales = root / 'locales'
    locales.mkdir()
    subprocess.run(['localedef', '--no-archive', '-i', 'ja_JP', '-f', 'UTF-8',
                    locales / 'ja_JP.UTF-8'], check=True, timeout=30)
    home = root / 'home'
    home.mkdir()
    settings = dict(os.environ, LANG='ja_JP.UTF-8', LC_ALL='ja_JP.UTF-8', LOCPATH=str(locales),
                    HOME=str(home), XDG_CONFIG_HOME=str(home / 'config'), XDG_DATA_HOME=str(home / 'data'),
                    XDG_CACHE_HOME=str(home / 'cache'), WINEPREFIX=str(root / 'wine'), WINEARCH='win64',
                    WINEDEBUG='-all', WINEDLLOVERRIDES='winemenubuilder.exe,mscoree,mshtml=')
    for key in ('DISPLAY', 'WAYLAND_DISPLAY'):
        settings.pop(key, None)
    subprocess.run([wine, 'cmd', '/c', 'exit'], cwd=root, env=settings,
                   capture_output=True, check=True, timeout=80)
    server = shutil.which('wineserver') or wine.with_name('wineserver64')
    return [wine], settings, server


def prepare(case_dir, _base):
    for name in ("ソ", "ャ"):
        directory = case_dir / "tree" / name
        (directory / "nested").mkdir(parents=True)
        (directory / "leaf表").write_bytes(b"child")
        (directory.parent / f"{name}.decoy").write_bytes(b"sibling")
    # CP932 cannot encode these names exactly. A partial listing would hide a child.
    for scope, name in (("replacement", "z-😀"), ("best-fit", "z-é")):
        directory = case_dir / "tree" / scope
        directory.mkdir()
        (directory / "leaf表").touch()
        (directory / name).touch()
    for name in ("mkdir-ordinary", "mkdir-extended"):
        (case_dir / name / "interior").mkdir(parents=True)
        (case_dir / name / "removed" / "ソ" / "child").mkdir(parents=True)
    return [f"{scope}-{case} children leaf:file nested:dir".encode()
            for scope in ("ordinary", "extended")
            for case in ("bare", "real-separator", "separator-after-pair")]


def check_trees(case_dir):
    expected = {"terminal/ソ", "trailing/表", "parent/ソ/child", "parent/ソ/direct",
                "interior/ソword/child", "pair/ャ/child", "removed"}
    expected |= {p.as_posix() for name in expected for p in Path(name).parents if p != Path(".")}
    for name in ("mkdir-ordinary", "mkdir-extended"):
        base = case_dir / name
        want = expected if name == "mkdir-ordinary" else expected - {"parent/ソ/direct"}
        actual = {p.relative_to(base).as_posix() if p.is_dir() else f"{p.relative_to(base)} (file)"
                  for p in base.rglob("*")}
        if actual != want:
            raise AssertionError(f"{case_dir.name} {name} missing {sorted(want - actual)} "
                                 f"extra {sorted(actual - want)}")


def cp932_builds(args, root, label, fixture, libs=()):
    source = root / f"{label}.qq"
    source.write_text(fixture, encoding="ascii")
    qq, qqc, sdk = args.qq.resolve(), args.qqc.resolve(), args.std.resolve()
    profiles = [("debug", ()), ("release", ("--release",))]
    env = dict(os.environ, QQ_STD=str(sdk), QQ_NO_CACHE="1")
    cc = shutil.which("gcc" if os.name == "nt" else "x86_64-w64-mingw32-gcc")
    builds = []
    for name, flags in profiles:
        exe, receipt = (root / f"{name}{suffix}" for suffix in (".exe", ".json"))
        subprocess.run([qq, "build", "-t", "x86_64-windows", *flags, "--verify-output",
                        "--receipt", receipt, "-o", exe, source], env=env, check=True, timeout=50)
        verified_artifact(receipt.read_bytes(), exe, "x86_64-windows", bool(flags))
        builds.append(exe)
        if cc:
            for tag, compiler in (("stage0", qqc), ("selfhost", qq)):
                generated = root / f"{tag}-{name}.c"
                binary = generated.with_suffix(".exe")
                subprocess.run([compiler, "build", "-t", "c11", *flags, "-o", generated, source],
                               env=env, check=True, timeout=50)
                subprocess.run([cc, "-std=c11", "-O2", "-Werror=implicit-function-declaration",
                                generated, "-o", binary, *libs], check=True, timeout=60)
                builds.append(binary)
    if not cc:
        print(f"SKIP Windows C11 {label} requires MinGW")
    return builds


def cp932_runner(args, root):
    if os.name != "nt" and args.allow_no_wine and args.wine is None and not shutil.which("wine64"):
        if not Path("/usr/lib/wine/wine64").is_file():
            return None, None, None
    return windows_runner(root, args.wine)


def run_cp932(args, root, label, fixture, prepare, verify):
    builds = cp932_builds(args, root, label, fixture)
    runner, settings, server = cp932_runner(args, root)
    if runner is None:
        print(f"PASS {len(builds)} Win64 {label} builds. Wine unavailable for CP932 execution.")
        return
    try:
        failures = []
        for exe in builds:
            name = exe.stem
            case_dir = (root / "wine" / "drive_c" if runner else root) / f"{label}-{name}"
            base = f"C:/{case_dir.name}" if runner else case_dir.as_posix()
            expected = prepare(case_dir, base)
            output = subprocess.run([*runner, exe], cwd=case_dir, env=settings,
                                    capture_output=True, timeout=40)
            if output.returncode or output.stderr or output.stdout.splitlines() != expected:
                failures.append(f"{name} exit {output.returncode}\n{output.stdout!r}\n{output.stderr!r}")
            elif verify:
                verify(case_dir)
        if failures:
            raise AssertionError("\n".join(failures))
    finally:
        if server and Path(server).is_file():
            subprocess.run([server, "-k"], env=settings, capture_output=True, timeout=15)
    print(f"PASS {len(builds)} Win64 CP932 {label} runs")


def cp932_args(description):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / ("qq.exe" if os.name == "nt" else "qq"))
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release" / ("qqc.exe" if os.name == "nt" else "qqc"))
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    parser.add_argument("--wine", type=Path)
    parser.add_argument("--allow-no-wine", action="store_true")
    return parser.parse_args()


def cp932_suite(description, label, fixture, prepare, verify=None):
    args = cp932_args(description)
    with tempfile.TemporaryDirectory(prefix=f"qq_win_{label}_") as tmp:
        run_cp932(args, Path(tmp).resolve(), label, fixture, prepare, verify)


if __name__ == "__main__":
    cp932_suite(__doc__, "read_dir", SOURCE, prepare, check_trees)
