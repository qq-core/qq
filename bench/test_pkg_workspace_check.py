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
        if data["ok"] != (status == 0):
            raise AssertionError((tool, roots, data))
        return data

    def path_set(data):
        return {Path(row["file"]) for row in data["errors"]}

    ancestor = case / "quoted-keys"
    standalone = write(ancestor, "app/main.qq", "main() int: 0\n")
    write(ancestor, "app/qq.toml", 'name = "app"\n"workspace.note" = "metadata"\n')
    write(ancestor, "sibling/qq.toml", 'name = "sibling"\n')
    doc = write(ancestor, "qq.toml", "")
    tools = tuple(dict.fromkeys(t for t in (qq, seed) if t))
    # The member path limit does not end the ancestor search for an unlisted package.
    deep = ancestor.joinpath(*(["d"] * 65))
    write(deep, "qq.toml", 'name = "deep"\n')
    entry = write(deep, "main.qq", "main() int: 0\n")
    doc.write_text('[workspace]\nmembers = ["app"]\n', encoding="utf-8")
    for tool in tools:
        data = check(tool, outside, entry, status=1)
        if "workspace_package_missing" not in data["errors"][0]["msg"]:
            raise AssertionError(data)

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
                if len(errors) != 1 or "workspace_package_missing" not in errors[0]["msg"]:
                    raise AssertionError(errors)
    syntax = "bad_workspace_manifest"
    table = "workspace_bad_table"
    explicit = '[workspace]\nmembers = ["app"]\n'
    dotted = 'workspace.members = ["app"]\n'
    cases = []
    for workspace, prefix in ((dotted, "workspace."), (explicit, "")):
        # Decoded keys are unique. A literal dot stays in its segment.
        for fields, suffix, diagnostic in (
            (('label = "blue"',), "", None),
            (('label = "blue"', r'"label\u002ecolor" = "blue"'), "", None),
            (('"label".color = "blue"',), "", table),
            (('label = "blue"', r'"l\u0061bel" = "red"'), "", syntax),
            ((r'"memb\u0065rs" = ["app"]',), "", syntax),
            ((), "[workspace.extra]\n", table),
            ((), "[[workspace.extra]]\n", table),
            ((), "[workspace.extra..color]\n", syntax),
            (('label = "blue"',), r'[workspace."l\u0061bel".color]' + "\n", syntax),
            (('label = "blue"', 'label.color = "red"'), "", syntax),
            (('label = { color = "blue" }', 'label.color = "red"'), "", syntax),
        ):
            cases.append((workspace + "".join(f"{prefix}{field}\n" for field in fields) + suffix, diagnostic))
    cases.extend((
        (r'["\u0077orkspace"' + '\nmembers = ["app"]\n', syntax),
        (r'note = "\q"' + '\n[workspace# unfinished header\n', syntax),
        ('"workspace.members = ["app"\n', syntax),
        ('[ [workspace]]\nmembers = ["app"]\n', syntax),
        (r'[ [ "\u0077orkspace"]]' + '\nmembers = ["app"]\n', syntax),
        ('\u00a0[workspace]\n', None),
        ('broken = 01\n' + r'["workspace.\u0000"]' + "\n", syntax),
        ('broken = 01\n["workspace.\x7f"]\n', None),
        # Escaped NUL is valid in opaque metadata. Package paths have separate checks.
        (explicit + r'label = "a\u0000b"' + "\n", None),
        (dotted + r'[other."a\u0000b"]' + "\n" + r'key = { label = ["\U00000000"] }' + "\n", None),
        (explicit + r'label = "\ud800"' + "\n", syntax),
        ('src = "a\\u0000b"\n' + explicit, syntax),
        (dotted + r'"z\u0000".note = 1' + "\n", None),
        (dotted + r'workspace."z\u0000" = 1' + "\n", syntax),
        (r'workspace.members = ["a\u0000pp"]' + "\n", "workspace_unsafe_member"),
        # The entire document must parse before member lookup.
        ('label = "x"\n"label" = "y"\n' + explicit, syntax),
        ('amount = 01\n' + explicit, syntax),
        ('amount = 1\n[amount.unit]\n' + explicit, syntax),
        (explicit + '[other]\n[other]\n', syntax),
        (explicit + '[other]\nx = [{ count = 01 }]\n', syntax),
        (dotted + '[other]\nx = 1\n"\\u0078" = 2\n', syntax),
        (dotted + '[[data]]\n[data.options]\na = 1\n[[data]]\n[data.options]\na = 2\n', None),
        (dotted + 'note = 1\u00a0\n', syntax),
        (dotted + '# valid\tcomment\r\n', None),
        (dotted + '# invalid\rcomment\n', syntax),
        (dotted + '# invalid\x7fcomment\n', syntax),
        (explicit + 'workspace = { label = "blue" }\n', None),
        ('workspace = { members = ["app"] }\n', table),
        ('workspace = { label = "blue", label = "red" }\n', syntax),
        ("workspace = { label = { color = 'blue' }, label.color = 'red' }\n", syntax),
        (explicit + 'label = { colors = [\n "blue", "red",\n] }\n', None),
        (explicit + 'label = [{ color = "blue", color = "red" }]\n', syntax),
        ('[workspace]\nmembers = ["app" "sibling"]\n', syntax),
        ('workspace = { members = ["app"] }\n' + explicit, syntax),
        ('workspace = { members = ["app"] }\n' + dotted, syntax),
        (dotted + 'workspace = { label = "blue" }\n', syntax),
        (explicit + "[workspace]\n", syntax),
        ("[workspace.extra]\n[workspace.extra]\n", syntax),
        ("[workspace.extra]\n[[workspace.extra]]\n", syntax),
        ("[workspace.extra]\na = 1\na = 2\n", syntax),
        ("[[workspace.extra]]\n[workspace.extra]\n", syntax),
        ("[[workspace.extra]]\nn = 1\n[[workspace.extra]]\nn = 2\n", table),
        ("[workspace.extra.child]\n[workspace.extra]\n", table),
        ('workspace.extra.color = "blue"\n[workspace.extra]\n', syntax),
        ('workspace.extra.color = "blue"\nworkspace.extra.shade = "dark"\n', table),
        ("[[workspace]\n", syntax),
        ("[[workspace] ]\n", syntax),
        ("[[[workspace]]]\n", syntax),
        (explicit + "label = [true, -0, 0x7f_ff, 1_000.25e-4, +inf, 2024-02-29, 13:04:05.09]\n", None),
        (explicit + "label = { end = 2016-12-31 23:59:60Z, min = -9_223_372_036_854_775_808 }\n", None),
    ))
    # An unknown metadata key still requires a valid TOML value.
    cases.extend((explicit + f"label = {value}\n", syntax) for value in (
        "01", "1__2", "+0x10", "1e+", "9223372036854775808",
        "2025-02-29", "2024-02-29T23:59:58+24:00", "[{ shade = 01 }]",
    ))
    # Dotted keys in long sections share a stored selector only when the parent matches.
    section = dotted + "[" + "aux" * 100 + "]\n"
    cases.extend((
        (section + "".join(f"q{i}.x=1\n" for i in range(18)), None),
        (section + "".join(f"q{i}.x=1\n" for i in range(19)), syntax),
        (section + "".join(f"q0.x{i}=1\n" for i in range(40)), None),
    ))
    for content, diagnostic in cases:
        doc.write_text(content, encoding="utf-8")
        status = int(diagnostic is not None)
        for tool in tools:
            data = run(tool, outside, "check", "--json", "--no-cache", standalone, status=status)
            errors = data.get("errors", ())
            if data["ok"] != (not status) or len(errors) != status:
                raise AssertionError((content, tool, data))
            if diagnostic and (errors[0]["code"] != "E001" or diagnostic not in errors[0]["msg"]):
                raise AssertionError((content, tool, data))

    # An invalid local manifest cannot become valid just because its workspace text is quoted.
    local = write(ancestor, "main.qq", "main() int: 0\n")
    doc.write_text('description = """\n[workspace]\n"""\nbroken = 01\n', encoding="utf-8")
    for tool in tools:
        check(tool, outside, standalone)
        check(tool, outside, local, status=1)

    # An implicit entry still depends on the document that selected it.
    for prefix in ("junk = 01", "junk = 1\njunk = 2"):
        doc.write_text(prefix + '\nentry = "app/main.qq"\n', encoding="utf-8")
        for tool in tools:
            check(tool, outside, standalone)
            data = check(tool, ancestor, status=2)
            if "bad_manifest" not in data["errors"][0]["msg"]:
                raise AssertionError(data)

    # Only manifest indentation can end the prefix before the entry changes package scope.
    for header in ("[other]", '[workspace]\nmembers = ["app"]'):
        for indent in (" \t", "\v", "\f", "\u00a0", "\u2003"):
            doc.write_text(f'entry = "app/main.qq"\n{indent}{header}\n', encoding="utf-8")
            for tool in tools:
                status = 0 if indent == " \t" else 2
                data = check(tool, ancestor, status=status)
                if status and "bad_manifest" not in data["errors"][0]["msg"]:
                    raise AssertionError((ascii(indent), header, data))

    # The lookahead skips blank lines and comments only when they lead to a table.
    for gap in ("\r", "\r \n", "# note\x01\n"):
        for tail in ("[other]\n", "value = 1\n[other]\n", ""):
            doc.write_bytes(f'entry = "app/main.qq"\n{gap}{tail}'.encode())
            for tool in tools:
                check(tool, ancestor, status=0 if tail.startswith("[") else 2)

    # A directory is ignored during ancestor discovery. A declared member still needs a file.
    doc.unlink()
    doc.mkdir()
    for tool in tools:
        check(tool, outside, standalone)
    doc.rmdir()
    for marker in (b"", b"# [workspace]\n", explicit.encode(), dotted.encode()):
        doc.write_bytes(marker + b"# \xff\n")
        for tool in tools:
            check(tool, outside, standalone, status=int(marker in (explicit.encode(), dotted.encode())))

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
            if [row["code"] for row in expected] != ["E001"]:
                raise AssertionError(expected)
            for roots in permutations((uses_loose, broken, loose)):
                grouped = check(tool, outside, *roots, status=1)
                if grouped["errors"] != expected:
                    raise AssertionError((manifest, roots, grouped))
        write(broken_root, "qq.toml", 'src = "../outside"\n')
        roots = (broken, bad_table, bad_loose)
        expected = [row for path in roots for row in check(tool, outside, path, status=1)["errors"]]
        for order in (roots, roots[::-1]):
            grouped = check(tool, outside, *order, status=1)
            if grouped["errors"] != (expected if order == roots else expected[::-1]):
                raise AssertionError(grouped)
        separate = check(tool, outside, uses_loose, loose, beta, status=1)
        if path_set(separate) != {uses_loose}:
            raise AssertionError(separate)
        # SDK trust still uses the explicit root's own manifest discovery.
        default_std = env["QQ_STD"]
        env["QQ_STD"] = str(broken_root)
        try:
            for roots in ((beta, broken, alpha, loose), (beta, loose, alpha, broken)):
                bad_sdk = check(tool, outside, *roots, status=1)
                if [row["code"] for row in bad_sdk["errors"]] != ["E001"]:
                    raise AssertionError(bad_sdk)
        finally:
            env["QQ_STD"] = default_std

        # Other packages may appear between two roots that need a shared search path.
        check(tool, outside, pair, status=1)
        check(tool, outside, helper, beta, pair, alpha)
        check(tool, outside, pair, beta, helper)
        isolated = check(tool, outside, cross, foreign, status=1)
        if path_set(isolated) != {cross}:
            raise AssertionError(isolated)
        if not any(row["code"] == "E108" for row in isolated["errors"]):
            raise AssertionError(isolated)

        # A clean cached group must leave later diagnostics visible in the same response.
        check(tool, outside, alpha, cache=True)
        bad_beta = write(ws, "apps/beta/cmd/bad_beta.qq", "broken() int: missing_beta\n")
        first = check(tool, outside, alpha, bad_beta, cache=True, status=1)
        if path_set(first) != {bad_beta}:
            raise AssertionError(first)
        bad_alpha = write(ws, "apps/alpha/cmd/bad_alpha.qq", "broken() int: missing_alpha\n")
        both = check(tool, outside, bad_beta, bad_alpha, status=1)
        if path_set(both) != {bad_beta, bad_alpha}:
            raise AssertionError(both)
        if Path(both["errors"][0]["file"]) != bad_beta:
            raise AssertionError(both)
        repair_alpha = write(ws, "apps/alpha/cmd/repair_alpha.qq",
                             'import numbers\nalpha_job(): puts("alpha")\n')
        repair_beta = write(ws, "apps/beta/cmd/repair_beta.qq",
                            'import values\nbeta_job(): puts("β")\n')
        originals = [p.read_bytes() for p in (repair_alpha, repair_beta)]
        fixed = run(tool, outside, "check", "--json", "--fix", "--atomic", "--no-cache", repair_alpha, repair_beta)
        if not fixed["ok"] or fixed["fixed"] != 2 or fixed.get("errors"):
            raise AssertionError(fixed)
        for p, original in zip((repair_alpha, repair_beta), originals):
            if p.read_bytes() != original.replace(b"():", b"() uses io:", 1):
                raise AssertionError(p)

        repair_alpha.write_bytes(originals[0])
        repair_beta.write_text('import values\nbeta_job() bool: 3\n', encoding="utf-8")
        rejected = [p.read_bytes() for p in (repair_alpha, repair_beta)]
        failed_fix = run(tool, outside, "check", "--json", "--fix", "--atomic", "--no-cache",
                         repair_alpha, repair_beta, status=1)
        if failed_fix["ok"] or failed_fix.get("fixed", 0) != 0 or failed_fix.get("edits"):
            raise AssertionError(failed_fix)
        if path_set(failed_fix) != {repair_alpha, repair_beta}:
            raise AssertionError(failed_fix)
        if [p.read_bytes() for p in (repair_alpha, repair_beta)] != rejected:
            raise AssertionError("failed atomic fix rewrote source")
        if (lock.read_bytes(), lock.stat().st_mtime_ns) != saved:
            raise AssertionError("check rewrote the shared lock")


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
