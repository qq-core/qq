#!/usr/bin/env python3
"""Check explicit roots from a workspace with independent package scopes."""
import argparse
import json
import os
import subprocess
import tempfile
from itertools import permutations
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def write(root, name, text):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def check_workspace(qq, seed, case):
    ws = case / "workspace"
    outside = case / "outside"
    outside.mkdir()
    write(ws, "qq.toml", '[workspace]\nmembers = ["apps/alpha", "apps/beta"]\n')
    entries = []
    for member, dep, value in (("alpha", "numbers", 17), ("beta", "values", 31)):
        project = ws / "apps" / member
        write(project, "qq.toml", f'name = "{member}"\nentry = "cmd/launch.qq"\n'
              f'[deps]\n{dep} = {{ path = "../../libs/{dep}" }}\n')
        entries.append(write(project, "cmd/launch.qq", f"import {dep}\nrun() int: {dep}.value()\n"))
        write(ws, f"libs/{dep}/qq.toml", f'name = "{dep}"\nversion = "1.0.0"\n')
        write(ws, f"libs/{dep}/lib.qq", f"value() int: {value}\n")
    alpha, beta = entries
    pair = write(ws, "apps/alpha/cmd/pair.qq", "import sibling\ncombined() int: sibling.value()\n")
    helper = write(ws, "apps/alpha/extra/sibling.qq", "value() int: 19\n")
    write(ws, "apps/alpha/extra/qq.toml", "")
    foreign = write(ws, "apps/beta/extra/foreign.qq", "value() int: 23\n")
    cross = write(ws, "apps/alpha/cmd/cross.qq", "import foreign\ncross() int: foreign.value()\n")
    loose = write(outside, "loose.qq", "value() int: 29\n")
    uses_loose = write(ws, "apps/alpha/cmd/uses_loose.qq", "import loose\ncombined() int: loose.value()\n")
    broken = write(case, "broken/src/unrelated.qq", "unrelated() int: 0\n")
    broken_root = broken.parent.parent
    write(broken_root, "qq.toml", 'src = "../outside"\n')
    bad_table = write(case, "bad_table/src/unrelated.qq", "unrelated() int: 0\n")
    write(bad_table.parent.parent, "qq.toml", '[deps]\nthing = 42\n')
    bad_loose = write(outside, "bad_loose.qq", "unrelated() int: missing_loose\n")
    env = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_HOME=str(case / "home"),
               QQ_CACHE=str(case / "packages"), QQ_CACHE_DIR=str(case / "checks"))

    def run(tool, cwd, *args, status=0):
        p = subprocess.run([str(tool), *map(str, args)], cwd=cwd, env=env,
                           text=True, capture_output=True, timeout=60)
        if p.returncode != status or p.stderr:
            raise AssertionError((tool, args, p.returncode, p.stdout, p.stderr))
        return json.loads(p.stdout)

    def check(tool, cwd, *roots, status=0, cache=False):
        flags = () if cache else ("--no-cache",)
        data = run(tool, cwd, "check", "--json", *flags, *roots, status=status)
        assert data["ok"] == (status == 0), (tool, roots, data)
        return data

    def path_set(data):
        return {Path(row["file"]) for row in data["errors"]}

    ancestor = case / "quoted-keys"
    standalone = write(ancestor, "app/main.qq", "main() int: 0\n")
    write(ancestor, "app/qq.toml", 'name = "app"\n"workspace.note" = "metadata"\n')
    write(ancestor, "sibling/qq.toml", 'name = "sibling"\n')
    doc = write(ancestor, "qq.toml", "")
    tools = tuple(dict.fromkeys(t for t in (qq, seed) if t))
    # A quoted literal dot stays within one key segment, even when the value is incomplete.
    literal = '"workspace.members" = ["sibling"]\n'
    for manifest in (
        literal,
        r'"workspace\u002enote" = "metadata"' + '\n',
        '["workspace.note"]\nvalue = 1\n',
        r'["workspace\u002enote"]' + '\nvalue = 1\n',
        r'"workspace\u002enote" = [' + '\n',
        '"workspace.members = [" = [\n',
    ):
        doc.write_text(manifest, encoding="utf-8")
        for tool in tools:
            check(tool, outside, standalone)
        synced = run(qq, standalone.parent, "sync", "--locked", "--json")
        if not synced["ok"]:
            raise AssertionError(synced)
    for member, status in (("app", 0), ("sibling", 1)):
        name = r'"\u0077orkspace"."memb\u0065rs"'
        doc.write_text(literal + f'{name} = ["{member}"]\n', encoding="utf-8")
        for tool in tools:
            data = check(tool, outside, standalone, status=status)
            if status:
                errors = data["errors"]
                assert len(errors) == 1 and "workspace_package_missing" in errors[0]["msg"], errors
    for manifest in (
        r'["\u0077orkspace"' + '\nmembers = ["app"]\n',
        r'note = "\q"' + '\n[workspace# unfinished header\n',
        '"workspace.members = ["app"\n',
    ):
        doc.write_text(manifest, encoding="utf-8")
        for tool in tools:
            data = check(tool, outside, standalone, status=1)
            errors = data["errors"]
            assert len(errors) == 1 and "bad_workspace_manifest" in errors[0]["msg"], errors

    for workspace, prefix in (
        ('workspace.members = ["app"]\n', "workspace."),
        ('[workspace]\nmembers = ["app"]\n', ""),
    ):
        # A flat metadata key may contain a dot. A nested path defines another table.
        for metadata, status in (
            ('label = "blue"', 0),
            (r'"label\u002ecolor" = "blue"', 0),
            ('"label".color = "blue"', 1),
        ):
            doc.write_text(workspace + prefix + metadata + "\n", encoding="utf-8")
            for tool in tools:
                data = run(tool, outside, "check", "--json", "--no-cache", standalone, status=status)
                errors = data.get("errors", ())
                if status:
                    if data["ok"] or len(errors) != 1 or "workspace_bad_table" not in errors[0]["msg"]:
                        raise AssertionError((metadata, tool, data))
                elif not data["ok"] or errors:
                    raise AssertionError((metadata, tool, data))

    synced = run(qq, ws, "sync", "--json")
    if not synced["ok"]:
        raise AssertionError(synced)
    lock = ws / "qq.lock"
    saved = (lock.read_bytes(), lock.stat().st_mtime_ns)
    for tool in tools:
        for entry in entries:
            check(tool, outside, entry)
        relative = [p.relative_to(ws) for p in entries]
        check(tool, ws, *relative)
        check(tool, ws, *reversed(relative))
        check(tool, outside, beta, alpha)
        check(tool, outside, uses_loose, loose)
        check(tool, outside, alpha, "std/math.qq")

        # Broken manifests are isolated while valid roots keep their shared search path.
        for manifest in ('src = "../outside"\n', '[deps]\nthing = 42\n', '[workspace]\nmembers = [42]\n'):
            write(broken_root, "qq.toml", manifest)
            expected = check(tool, outside, broken, status=1)["errors"]
            assert [row["code"] for row in expected] == ["E001"], expected
            for roots in permutations((uses_loose, broken, loose)):
                grouped = check(tool, outside, *roots, status=1)
                assert grouped["errors"] == expected, (manifest, roots, grouped)
        write(broken_root, "qq.toml", 'src = "../outside"\n')
        roots = (broken, bad_table, bad_loose)
        expected = [row for path in roots for row in check(tool, outside, path, status=1)["errors"]]
        for order in (roots, roots[::-1]):
            grouped = check(tool, outside, *order, status=1)
            assert grouped["errors"] == (expected if order == roots else expected[::-1]), grouped
        separate = check(tool, outside, uses_loose, loose, beta, status=1)
        assert path_set(separate) == {uses_loose}, separate
        # SDK trust still uses the explicit root's own manifest discovery.
        default_std = env["QQ_STD"]
        env["QQ_STD"] = str(broken_root)
        try:
            for roots in ((beta, broken, alpha, loose), (beta, loose, alpha, broken)):
                bad_sdk = check(tool, outside, *roots, status=1)
                assert [row["code"] for row in bad_sdk["errors"]] == ["E001"], bad_sdk
        finally:
            env["QQ_STD"] = default_std

        # Other packages may appear between two roots that need a shared search path.
        check(tool, outside, pair, status=1)
        check(tool, outside, helper, beta, pair, alpha)
        check(tool, outside, pair, beta, helper)
        isolated = check(tool, outside, cross, foreign, status=1)
        assert path_set(isolated) == {cross}, isolated
        assert any(row["code"] == "E108" for row in isolated["errors"]), isolated

        # A clean cached group must leave later diagnostics visible in the same response.
        check(tool, outside, alpha, cache=True)
        bad_beta = write(ws, "apps/beta/cmd/bad_beta.qq", "broken() int: missing_beta\n")
        first = check(tool, outside, alpha, bad_beta, cache=True, status=1)
        assert path_set(first) == {bad_beta}, first
        bad_alpha = write(ws, "apps/alpha/cmd/bad_alpha.qq", "broken() int: missing_alpha\n")
        both = check(tool, outside, bad_beta, bad_alpha, status=1)
        assert path_set(both) == {bad_beta, bad_alpha}, both
        assert Path(both["errors"][0]["file"]) == bad_beta, both
        repair_alpha = write(ws, "apps/alpha/cmd/repair_alpha.qq",
                             'import numbers\nalpha_job(): puts("alpha")\n')
        repair_beta = write(ws, "apps/beta/cmd/repair_beta.qq",
                            'import values\nbeta_job(): puts("β")\n')
        originals = [p.read_bytes() for p in (repair_alpha, repair_beta)]
        fixed = run(tool, outside, "check", "--json", "--fix", "--atomic", "--no-cache", repair_alpha, repair_beta)
        assert fixed["ok"] and fixed["fixed"] == 2 and not fixed.get("errors"), fixed
        for p, original in zip((repair_alpha, repair_beta), originals):
            assert p.read_bytes() == original.replace(b"():", b"() uses io:", 1)

        repair_alpha.write_bytes(originals[0])
        repair_beta.write_text('import values\nbeta_job() bool: 3\n', encoding="utf-8")
        rejected = [p.read_bytes() for p in (repair_alpha, repair_beta)]
        failed_fix = run(tool, outside, "check", "--json", "--fix", "--atomic", "--no-cache",
                         repair_alpha, repair_beta, status=1)
        assert not failed_fix["ok"] and failed_fix.get("fixed", 0) == 0 and not failed_fix.get("edits"), failed_fix
        assert path_set(failed_fix) == {repair_alpha, repair_beta}, failed_fix
        assert [p.read_bytes() for p in (repair_alpha, repair_beta)] == rejected
        assert (lock.read_bytes(), lock.stat().st_mtime_ns) == saved


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", "--seed", type=Path, help="Stage 0 compiler")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-workspace-check-") as tmp:
        qqc = args.qqc.resolve() if args.qqc else None
        check_workspace(args.qq.resolve(), qqc, Path(tmp).resolve())
    print("Workspace check passed for each compiler")


if __name__ == "__main__":
    main()
