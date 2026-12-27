#!/usr/bin/env python3
"""Check executable identity independently of PATH, argv[0] and local SDKs."""
import argparse
import json
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def check(compiler, std, legacy):
    with tempfile.TemporaryDirectory(prefix="qq-exec-path-") as tmp:
        root = Path(tmp).resolve()
        # A direct launch reaches the Darwin buffer-resize case.
        sdk = root.joinpath(*(["long path " + "x" * 54] * 4), ".sdk-discovery")
        real = sdk / "libexec/qq"
        real.parent.mkdir(parents=True)
        shutil.copy2(compiler, real)
        shutil.copytree(std, sdk / "std")
        (sdk / ".qq-installed").touch()
        updater = sdk / "bin/qqup"
        updater.parent.mkdir()
        updater.write_text("""#!/bin/sh
[ "$#" -eq 2 ] && [ "$1" = --check ] && [ "$2" = --json ] || exit 41
printf '%s\\n' '{"ok":true,"available":"0.0.0"}'
""")
        updater.chmod(0o755)

        alias = root / "path entry/qq"
        alias.parent.mkdir()
        alias.symlink_to(real)
        work = root / "unrelated"
        work.mkdir()
        (work / "qq.toml").write_text('name = "sdk_discovery"\nversion = "0.0.0"\n')
        (work / "probe.qq").write_text("import std/math\n\nmain(): assert(math.sqrt(9.0)==3.0)\n")
        settings = {"PATH": f"{alias.parent}:/usr/bin:/bin", "HOME": str(work), "LC_ALL": "C"}

        def invoke(argv0, *args, exe=None):
            return subprocess.run([argv0, *args], executable=exe, cwd=work, env=settings,
                                  capture_output=True, text=True, timeout=30)

        cases = [
            (str(real), None, False),
            ("qq", None, True),
            (str(alias), None, False),
            ("other/argv0", str(real), True),
            ("other/argv0", str(alias), True),
        ]
        for argv0, exe, needs_identity in cases:
            want = not legacy or not needs_identity
            source = invoke(argv0, "check", "--no-cache", "probe.qq", exe=exe)
            if source.returncode < 0 or (source.returncode == 0) != want:
                raise AssertionError((argv0, exe, source))
            if not want and "std/math" not in source.stderr:
                raise AssertionError(source)
            result = invoke(argv0, "update", "--check", "--json", exe=exe)
            if result.returncode < 0 or (result.returncode == 0) != want:
                raise AssertionError((argv0, exe, result))
            report = json.loads(result.stdout)
            expected = {"ok": True, "available": "0.0.0"} if want else {"ok": False, "err": "unmanaged_install"}
            if report != expected:
                raise AssertionError((argv0, exe, report))
        print("SDK and updater discovery passed in all five launch modes")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    parser.add_argument("--legacy", action="store_true", help="Expect pre-fix Darwin lookup")
    args = parser.parse_args()
    if args.legacy and platform.system() != "Darwin":
        parser.error("legacy lookup requires Darwin")
    check(args.compiler.resolve(), args.std.resolve(), args.legacy)


if __name__ == "__main__":
    main()
