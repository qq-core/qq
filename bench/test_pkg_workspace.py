#!/usr/bin/env python3
"""Exercise workspace discovery, shared resolution, dependency paths, and vendor materialization."""
import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path

from pkg_workspace_cases import expect, no_locks, output, passed
from test_invocation_errors import usage_error

ROOT = Path(__file__).resolve().parents[1]


def check(qq: Path, root: Path, qqc: Path | None = None) -> None:
    app = root / "apps" / "app"
    core = root / "libs" / "core"
    leaf = root / "libs" / "leaf"
    fixture = root / "tools" / "fixture"
    for package in (app, core, leaf, fixture):
        (package / "src").mkdir(parents=True)
    (root / "qq.toml").write_text('[workspace]\nmembers = ["./apps/app/", "libs/core", "libs/leaf", "tools/fixture"]\n')
    (app / "qq.toml").write_text(
        'name = "app"\nversion = "0.1.0"\nentry = "src/main.qq"\n'
        '[deps]\ncore = { path = "../../libs/core" }\nleaf = { path = "../../libs/leaf" }\n'
        '[dev-deps]\nfixture = { path = "../../tools/fixture" }\n'
    )
    (core / "qq.toml").write_text('name = "core"\nversion = "1.0.0"\n')
    (leaf / "qq.toml").write_text('name = "leaf"\nversion = "1.0.0"\n')
    (fixture / "qq.toml").write_text('name = "fixture"\nversion = "1.0.0"\n')
    (core / "src" / "lib.qq").write_text("value() int: 1\n")
    (fixture / "src" / "lib.qq").write_text("fixture_value() int: 2\n")
    (leaf / "src" / "main.qq").write_text("main() int: 0\n")
    (leaf / "src" / "leaf_test.qq").write_text('test "leaf member is discovered": assert(true)\n')
    (app / "src" / "main.qq").write_text(
        'import core\n'
        'test "app member imports a dependency from the workspace lock": assert(core.value() == 1)\n'
    )
    (app / "src" / "dev_fixture_test.qq").write_text(
        'import fixture\n'
        'test "app tests import a dev dependency from the workspace lock": assert(fixture.fixture_value() == 2)\n'
    )
    (core / "src" / "core_test.qq").write_text('test "core member is discovered": assert(true)\n')
    (fixture / "src" / "fixture_test.qq").write_text('test "dev member is discovered": assert(true)\n')

    env = dict(os.environ, QQ_HOME=str(root / "home"), QQ_CACHE=str(root / "cache"), QQ_STD=str(ROOT / "std"))

    def run(*args: str, cwd: Path = root, code: int = 0) -> str:
        return output(qq, cwd, env, *args, code=code, timeout=60)

    def report(*args: str, cwd: Path = root, code: int = 0):
        return json.loads(run(*args, cwd=cwd, code=code))

    result = report("sync", "--json")
    expect(result, {"ok": True, "n": 3, "cached": 0, "fetched": 3})
    lock = (root / "qq.lock").read_text()
    for dependency in ("core", "fixture", "leaf"):
        if f'name = "{dependency}"' not in lock:
            raise AssertionError((dependency, lock))
    (app / "qq.lock").write_text("# qq.lock v1\n")
    all_tests = report("test", "--workspace", "--json")
    passed(all_tests, 5)
    dev_main = app / "src" / "dev_only_main.qq"
    dev_main.write_text("import fixture\nmain() int: fixture.fixture_value()\n")
    rejected = subprocess.run(
        [str(qq), "build", "-t", "native", "-o", str(app / "dev-only"), "src/dev_only_main.qq"],
        cwd=app, env=env, text=True, capture_output=True, timeout=60
    )
    message = rejected.stdout + rejected.stderr
    if rejected.returncode == 0 or "fixture" not in message:
        raise AssertionError(rejected)
    with tempfile.TemporaryDirectory(prefix="qq-shared-dev-") as tmp:
        case = Path(tmp).resolve()
        project = case / "app"
        dep = case / "core"
        (project / "src").mkdir(parents=True)
        (dep / "src").mkdir(parents=True)
        (project / "qq.toml").write_text(
            'name = "shared-deps"\nversion = "0.1.0"\n'
            '[deps]\ncore = { path = "../core" }\n'
            '[dev-deps]\ncore = { path = "../core" }\n'
        )
        (dep / "qq.toml").write_text('name = "core"\nversion = "1.0.0"\n')
        (dep / "src" / "lib.qq").write_text("value() int: 7\n")
        (project / "src" / "main.qq").write_text("import core\nmain() int: core.value()\n")
        (project / "src" / "test_case.qq").write_text(
            'import core\ntest "regular and dev edges share a package": assert(core.value() == 7)\n'
        )
        run("sync", "--json", cwd=project)
        run("run", "-t", "interp", "src/main.qq", cwd=project, code=7)
        tests = report("test", "-t", "interp", "--json", "src/test_case.qq", cwd=project)
        passed(tests, 1)
    for name in ("fixture", "leaf"):
        expect(report("why", name, "--json"), {"ok": True, "path": [name]})
    run("pkg-verify", "--json")
    run("vendor")
    for source in ("core/src/lib.qq", "leaf/src/main.qq", "fixture/src/lib.qq"):
        if not (root / "vendor" / source).is_file():
            raise AssertionError(("missing vendored source", source))
    run("vendor")
    expect(report("sync", "--locked", "--json"), {
        "ok": True, "n": 3, "cached": 3, "fetched": 0
    })
    expect(report("test", "--workspace", "--json", cwd=app), all_tests)
    extra = root / "extra"
    (extra / "src").mkdir(parents=True)
    (extra / "qq.toml").write_text('name = "extra"\nversion = "1.0.0"\n')
    run("add", "../../extra", cwd=app)
    if 'extra = { path = "../../extra" }' not in (app / "qq.toml").read_text():
        raise AssertionError("missing extra dependency")
    if 'name = "extra"' not in (root / "qq.lock").read_text():
        raise AssertionError("missing extra pin")
    expect(report("why", "extra", "--json", cwd=app), {
        "ok": True, "path": ["extra"]
    })
    run("add", "./extra", "--as", "root_extra")
    previous_lock = (root / "qq.lock").read_bytes()
    run("sync")
    expect((root / "qq.lock").read_bytes(), previous_lock)
    # A path argument starts at the caller. The saved declaration starts at the project.
    manifest = (app / "qq.toml").read_text() + '[tool.build]\noptions = ["keep"]'
    before = manifest.replace("\n", "\r\n").encode()
    (app / "qq.toml").write_bytes(before)
    run("add", "../../../extra", "--as", "nested_extra", cwd=app / "src")
    if 'nested_extra = { path = "../../extra" }' not in (app / "qq.toml").read_text():
        raise AssertionError("nested add used the wrong path")
    run("rm", "nested_extra", cwd=app / "src")
    expect((app / "qq.toml").read_bytes(), before)
    expect((root / "qq.lock").read_bytes(), previous_lock)
    bad = subprocess.run(
        [str(qq), "test", "--workspace", "src/main.qq"], cwd=app, env=env,
        text=True, capture_output=True, timeout=60
    )
    if bad.returncode != 2 or "do not pass explicit files" not in bad.stderr:
        raise AssertionError(bad)

    workspace_test = ("test", "--workspace", "-t", "interp", "--json")

    def reject_test(cwd: Path, reason: str) -> None:
        result = subprocess.run(
            [str(qq), *workspace_test],
            cwd=cwd, env=env, text=True, capture_output=True, timeout=60,
        )
        if reason not in usage_error(result):
            raise AssertionError(result)

    def reject_workspace(body: str, expected: str | None, make_member: bool = False) -> None:
        with tempfile.TemporaryDirectory(prefix="qq-workspace-invalid-", dir=root) as tmp:
            case = Path(tmp).resolve()
            (case / "qq.toml").write_text(body)
            if make_member:
                (case / "apps" / "api").mkdir(parents=True)
            result = report("sync", "--json", cwd=case, code=1)
            if expected is None:
                expected = f"missing:{case / 'apps' / 'api' / 'qq.toml'}"

            expect(result, {"ok": False, "err": expected})
            if expected == "workspace_missing_members":
                (case / "qq.lock").write_text("# qq.lock v1\n")
                for args in (("why", "fixture", "--json"), ("vendor", "--json")):
                    expect(report(*args, cwd=case, code=1), {"ok": False, "err": expected})

    reject_workspace('[workspace]\nmembers = ["../outside"]\n', "workspace_unsafe_member:../outside")
    reject_workspace(
        '[workspace]\nmembers = ["apps/api", "./apps/api"]\n',
        "workspace_duplicate_member:./apps/api",
    )
    reject_workspace('[workspace]\nversion = "1.0.0"\n', "workspace_missing_members")
    reject_workspace('[workspace]\nmembers = [1]\n', "workspace_bad_members")
    reject_workspace('[[workspace]]\nmembers = ["apps/api"]\n', "workspace_bad_table")
    reject_workspace('[workspace.extra]\nmembers = ["apps/api"]\n', "workspace_bad_table")
    reject_workspace('[workspace]\nmembers = ["apps/api"]\n', None, True)
    too_many = ",".join(f'"member-{i}"' for i in range(513))
    reject_workspace(f"[workspace]\nmembers = [{too_many}]\n", "workspace_member_count")

    # More than 512 requirements can resolve to just two distinct packages.
    with tempfile.TemporaryDirectory(prefix="qq-workspace-wide-", dir=root) as tmp:
        case = Path(tmp).resolve()
        members = [f"member{i}" for i in range(257)]
        (case / "qq.toml").write_text(f"[workspace]\nmembers = {json.dumps(members)}\n")
        for name in members:
            (case / name).mkdir()
            (case / name / "qq.toml").write_text(
                '[deps]\ncore={path="../../libs/core"}\nleaf={path="../../libs/leaf"}\n')
        expect(report("sync", "--json", cwd=case)["n"], 2)
        expect(report("sync", "--locked", "--json", cwd=case)["cached"], 2)

    # The single-line dependency editor must never leave a value continuation behind.
    for quote in ('"' * 3, "'" * 3):
        with tempfile.TemporaryDirectory(prefix="qq-workspace-value-") as tmp:
            case = Path(tmp).resolve()
            manifest = f'[deps]\r\ncore={quote}\r\n1.0.0{quote}\r\n[metadata]\r\ntag="keep"'
            (case / "qq.toml").write_bytes(manifest.encode())
            lock_bytes = b"# qq.lock v1\n"
            (case / "qq.lock").write_bytes(lock_bytes)
            for args in (("add", "core@1.1.0"), ("rm", "core")):
                result = report(*args, "--json", cwd=case, code=1)
                expect(result, {"ok": False, "err": "bad_spec:core"})
                expect((case / "qq.toml").read_bytes(), manifest.encode())
                expect((case / "qq.lock").read_bytes(), lock_bytes)

    for manifest in (
        "[ workspace\nmembers = [\"apps/api\"]\n",
        "workspace.members = [\"apps/api\"\n",
        "workspace = { members = [\"apps/api\"\n",
        "[\"workspace\"\nmembers = [\"apps/api\"]\n",
        "\"workspace\".members = [\"apps/api\"\n",
        "[\"workspace\nmembers = [\"apps/api\"]\n",
        "\"workspace.members = [\"apps/api\"\n",
        "\"\\u0077orkspace\".members = [\"apps/api\"\n",
    ):
        with tempfile.TemporaryDirectory(prefix="qq-workspace-malformed-parent-", dir=root) as tmp:
            case = Path(tmp).resolve()
            member = case / "apps" / "api"
            member.mkdir(parents=True)
            (case / "qq.toml").write_text(manifest)
            (member / "qq.toml").write_text('name = "api"\nversion = "1.0.0"\n')
            expect(report("sync", "--json", cwd=member, code=1), {"ok": False, "err": "bad_workspace_manifest"})

    with tempfile.TemporaryDirectory(prefix="qq-workspace-malformed-unrelated-") as tmp:
        case = Path(tmp).resolve()
        child = case / "apps" / "standalone"
        child.mkdir(parents=True)
        (case / "qq.toml").write_text("name = [oops\n")
        (child / "qq.toml").write_text('name = "standalone"\nversion = "0.1.0"\n')
        result = report("sync", "--json", cwd=child)
        if not result["ok"] or result["n"] != 0:
            raise AssertionError(result)
        no_locks(child, case)

    with tempfile.TemporaryDirectory(prefix="qq-workspace-nonmember-", dir=root) as tmp:
        case = Path(tmp).resolve()
        member = case / "apps" / "app"
        unlisted = case / "tools" / "unlisted"
        member.mkdir(parents=True)
        unlisted.mkdir(parents=True)
        (case / "qq.toml").write_text('[workspace]\nmembers = ["apps/app"]\n')
        (member / "qq.toml").write_text('name = "app"\nversion = "0.1.0"\n')
        (unlisted / "qq.toml").write_text('name = "unlisted"\nversion = "0.1.0"\n')
        (unlisted / "src").mkdir()
        (unlisted / "src" / "main.qq").write_text("main() int: 0\n")
        expect(report("sync", "--json", cwd=unlisted, code=1), {"ok": False, "err": "workspace_package_missing"})
        no_locks(unlisted, case)
        p = subprocess.run(
            [str(qq), "check", "--dead", "src/main.qq"], cwd=unlisted, env=env,
            text=True, capture_output=True, timeout=60
        )
        if p.returncode != 1 or "workspace_package_missing" not in p.stderr:
            raise AssertionError(p)
        (member / "src").mkdir()
        (member / "src/main.qq").write_text('test "listed": assert(true)\n')
        reject_test(unlisted / "src", "workspace_package_missing")

    with tempfile.TemporaryDirectory(prefix="qq-workspace-symlink-manifest-", dir=root) as tmp:
        case = Path(tmp).resolve()
        workspace = case / "workspace"
        member = workspace / "apps" / "app"
        member.mkdir(parents=True)
        target = case / "workspace-target.toml"
        target.write_text('[workspace]\nmembers = ["apps/app"]\n')
        (workspace / "qq.toml").symlink_to(target)
        (member / "qq.toml").write_text('name = "app"\nversion = "0.1.0"\n')
        result = report("sync", "--json", cwd=member, code=1)
        if not (result["ok"] is False and result["err"].startswith("symlink:")):
            raise AssertionError(result)
        no_locks(member)

    with tempfile.TemporaryDirectory(prefix="qq-workspace-root-package-", dir=root) as tmp:
        case = Path(tmp).resolve()
        member = case / "apps" / "app"
        (case / "src").mkdir(parents=True)
        (member / "src").mkdir(parents=True)
        (case / "qq.toml").write_text('[workspace]\nmembers = ["apps/app"]\n')
        (member / "qq.toml").write_text('name = "app"\nversion = "0.1.0"\n')
        (member / "src" / "main.qq").write_text("main() int: 0\n")
        (case / "src" / "main.qq").write_text('test "root package is discovered": assert(true)\n')
        (member / "src" / "app_test.qq").write_text('test "workspace member is discovered": assert(true)\n')
        for cwd in (case, member):
            tests = report(*workspace_test, cwd=cwd)
            passed(tests, 2)
            expect({row["name"] for row in tests["cases"]}, {
                "root package is discovered", "workspace member is discovered",
            })
        (case / "src" / "qq.toml").write_text('name = "standalone"\nversion = "0.1.0"\n')
        tests = report(*workspace_test, cwd=case)
        passed(tests, 1)
        expect(tests["cases"][0]["name"], "workspace member is discovered")

        manifest = (member / "qq.toml").resolve()
        manifest.write_text("")
        reject_test(member, f"missing:{manifest.as_posix()}")
        expect(report("sync", "--json", cwd=member, code=1)["err"], f"missing:{manifest.as_posix()}")
        for body in ("", "# No package metadata\n"):
            manifest.write_text(body)
            if qqc:
                p = subprocess.run([qqc, "check", "src/main.qq"], cwd=member, env=env,
                                   capture_output=True, text=True, timeout=60)
                expect(p.returncode, int(not body))
                expect("workspace_missing_member:apps/app" in p.stderr, not body)
        passed(report(*workspace_test, cwd=case), 1)

    with tempfile.TemporaryDirectory(prefix="qq-workspace-library-", dir=root) as tmp:
        case = Path(tmp).resolve()
        lib = case / "lib"
        src = lib / "code"
        src.mkdir(parents=True)
        workspace = '[workspace]\nmembers=["lib"]\n'
        package = 'name="lib"\nsrc="code"\n'
        (case / "qq.toml").write_text(workspace)
        (lib / "qq.toml").write_text(package)
        (src / "lib.qq").write_text('answer() int: 7\ntest "library": assert(answer()==7)\n')
        (src / "sibling.qq").write_text('test "sibling": assert(true)\n')
        tests = report(*workspace_test, "--affected", "answer", cwd=src)
        expect(tests["cases"], [{"file": str(src.resolve() / "lib.qq"), "name": "library", "ok": True}])
        # A library entry and an executable outside its source directory share the member name.
        (lib / "run.qq").write_text('start() int: 2\ntest "run": assert(start()==2)\n')
        (lib / "qq.toml").write_text(package + 'entry="run.qq"\n')
        tests = report(*workspace_test, "--affected", "lib.start", cwd=src)
        expect(tests["cases"], [{"file": str(lib / "run.qq"), "name": "run", "ok": True}])
        # Even an explicitly selected default path must exist.
        (lib / "qq.toml").write_text(package + '"entry" = "src/main.qq"\n')
        reject_test(case, "missing project entry")
        (lib / "qq.toml").write_text(package)
        (case / "qq.toml").write_text('entry="missing.qq"\n' + workspace)
        reject_test(lib, "missing.qq")
        (case / "qq.toml").write_text('name="suite"\n' + workspace)
        (case / "src").mkdir()
        (case / "src/lib.qq").write_text('test "root library": assert(true)\n')
        tests = report(*workspace_test, cwd=lib)
        expect([row["name"] for row in tests["cases"]], ["library", "sibling", "root library"])

    # A flat library can use either of the entry names accepted by imports.
    with tempfile.TemporaryDirectory(prefix="qq-workspace-flat-", dir=root) as tmp:
        case = Path(tmp).resolve()
        lib = case / "package"
        lib.mkdir()
        (case / "qq.toml").write_text('[workspace]\nmembers=["package"]\n')
        manifest = 'name="units"\n'
        (lib / "sibling.qq").write_text('test "sibling": assert(true)\n')
        for folder in ("vendor", "nested"):
            (lib / folder).mkdir()
            (lib / folder / "skip.qq").write_text('test "outside": assert(false)\n')
        (lib / "nested/qq.toml").write_text('name="nested"\n')
        for entry in ("lib.qq", "units.qq"):
            (lib / "qq.toml").write_text(manifest)
            (lib / entry).write_text('test "library": assert(true)\n')
            tests = report(*workspace_test, cwd=case)
            expect(sorted(row["name"] for row in tests["cases"]), ["library", "sibling"])
            (lib / "qq.toml").write_text(manifest + f'entry="{entry}"\n')
            expect(report(*workspace_test, cwd=case), tests)
            (lib / "qq.toml").write_text(manifest + 'entry="absent.qq"\n')
            reject_test(case, "absent.qq")
            (lib / entry).unlink()

    # One imported definition reaches both clients and its own test. File identity
    # distinguishes equal labels in different roots.
    with tempfile.TemporaryDirectory(prefix="qq-workspace-affected-", dir=root) as tmp:
        case = Path(tmp).resolve()
        (case / "qq.toml").write_text('[workspace]\nmembers=["front","units","other"]\n')
        for name in ("front", "units", "other"):
            (case / name / "src").mkdir(parents=True)
            deps = '[deps]\nunits={path="../units"}\n' if name == "front" else ""
            (case / name / "qq.toml").write_text(f'name="{name}"\n' + deps)
        lib = case / "units/src/lib.qq"
        lib.write_text('scale() int: 7\ntest "library": assert(scale()==7)\n')
        (case / "other/src/main.qq").write_text('test "unrelated": assert(true)\n')
        expected = [(str(lib), "library")]
        for name in ("main.qq", "sibling.qq"):
            path = case / "front/src" / name
            path.write_text('import units as u\ntest "client": assert(u.scale()==7)\n')
            expected.append((str(path), "client"))
        run("sync", "--json", cwd=case)
        # An unrelated private module can have the same name as the member.
        (case / "other/src/units.qq").write_text('scale() int: 9\ntest "private": assert(false)\n')
        for selector in ("u.scale", "units.scale", "lib.scale"):
            tests = report(*workspace_test, "--affected", selector, cwd=case)
            passed(tests, len(expected))
            expect(sorted((row["file"], row["name"]) for row in tests["cases"]), sorted(expected))
        (case / "other/src/units.qq").unlink()
        passed(report(*workspace_test, "--affected", "scale", cwd=case), 3)
        missing = subprocess.run(
            [qq, *workspace_test, "--affected", "absent"], cwd=case, env=env,
            text=True, capture_output=True, timeout=60,
        )
        if not (missing.returncode == 1 and missing.stderr.count("function not found: absent") == 1):
            raise AssertionError(missing)
        tests = json.loads(missing.stdout)
        if not (tests["total"] == tests["failed"] == 1 and tests["cases"][0]["name"] == "<affected>"):
            raise AssertionError(tests)

    # Member, alias, receiver and nested-module names can collide independently.
    with tempfile.TemporaryDirectory(prefix="qq-workspace-affected-collisions-", dir=root) as tmp:
        case = Path(tmp).resolve()
        members = ("Widget", "Widget2", "app", "fx", "unit", "Widget/src/nested")
        (case / "qq.toml").write_text('[workspace]\nmembers=[' + ",".join(f'"{m}"' for m in members) + "]\n")
        for name in members:
            (case / name / "src").mkdir(parents=True)
        for name in ("Widget", "app", "fx", "unit"):
            (case / name / "qq.toml").write_text(f'name="{name}"\n')
        (case / "Widget2/qq.toml").write_text('name="Widget"\n')
        (case / "Widget/src/nested/qq.toml").write_text('name="nested"\n')
        (case / "Widget/src/lib.qq").write_text("helper() int: 0\n")
        (case / "Widget2/src/lib.qq").write_text('open() int: 2\ntest "package": assert(open()==2)\n')
        (case / "Widget/src/nested/src/lib.qq").write_text('ping() int: 8\ntest "nested": assert(ping()==8)\n')
        (case / "Widget/src/nested/src/box.qq").write_text("struct Widget: value int\nWidget.open() int: value\n")
        (case / "app/src/Widget.qq").write_text(
            'import unit\nghost() int: 1\nopen() int: 5\ntest "local": assert(open()==5)\n'
        )
        (case / "fx/src/lib.qq").write_text("finish() int: 3\n")
        (case / "unit/src/lib.qq").write_text(
            'struct Widget: value int\nWidget.open() int: 1\nWidget.finish() int: 2\nWidget.ping() int: 4\n'
            'test "method-open": assert(Widget{value=1}.open()==1)\n'
            'test "method-finish": assert(Widget{value=1}.finish()==2)\n'
            'test "method-ping": assert(Widget{value=1}.ping()==4)\n'
        )
        (case / "app/qq.toml").write_text(
            'name="app"\n[deps]\nfx={path="../fx"}\nunit={path="../unit"}\n'
        )
        (case / "app/src/main.qq").write_text(
            'import fx as Widget\nimport unit as u\n'
            'test "alias-finish": assert(Widget.finish()==3)\n'
            'test "client-open": assert(u.Widget{value=1}.open()==1)\n'
            'test "client-finish": assert(u.Widget{value=1}.finish()==2)\n'
            'test "client-ping": assert(u.Widget{value=1}.ping()==4)\n'
        )
        run("sync", "--json", cwd=case)
        for selector in ("Widget.open", "Widget.finish"):
            result = subprocess.run(
                [str(qq), *workspace_test, "--affected", selector],
                cwd=case, env=env, text=True, capture_output=True, timeout=60,
            )
            if not (result.returncode == 1 and "ambiguous function" in result.stderr):
                raise AssertionError(result)
        missing = subprocess.run(
            [str(qq), *workspace_test, "--affected", "Widget.ghost"],
            cwd=case, env=env, text=True, capture_output=True, timeout=60,
        )
        if not (missing.returncode == 1 and "function not found" in missing.stderr):
            raise AssertionError(missing)
        for selector, wanted in (
            ("app.open", ["local"]),
            ("Widget.ping", ["client-ping", "method-ping"]),
            ("unit.Widget.open", ["client-open", "method-open"]),
            ("unit.Widget.finish", ["client-finish", "method-finish"]),
        ):
            tests = report(*workspace_test, "--affected", selector, cwd=case)
            passed(tests, len(wanted))
            expect(sorted(row["name"] for row in tests["cases"]), wanted)

    with tempfile.TemporaryDirectory(prefix="qq-workspace-missing-lock-", dir=root) as tmp:
        case = Path(tmp).resolve()
        member = case / "apps" / "app"
        member.mkdir(parents=True)
        local = case / "libs" / "core"
        local.mkdir(parents=True)
        (case / "qq.toml").write_text('[workspace]\nmembers = ["apps/app"]\n')
        (member / "qq.toml").write_text(
            'name = "app"\nversion = "0.1.0"\n[deps]\ncore = { path = "../../libs/core" }\n'
        )
        (local / "qq.toml").write_text('name = "core"\nversion = "1.0.0"\n')
        (member / "qq.lock").write_text("# qq.lock v1\n")
        expect(report("pkg-verify", "--json", cwd=member, code=1), {"ok": False, "err": "missing_lock"})

    with tempfile.TemporaryDirectory(prefix="qq-workspace-symlink-member-", dir=root) as tmp:
        case = Path(tmp).resolve()
        workspace = case / "workspace"
        workspace.mkdir()
        outside = case / "outside"
        member = outside / "api"
        member.mkdir(parents=True)
        (workspace / "linked").symlink_to(outside, target_is_directory=True)
        (workspace / "qq.toml").write_text('[workspace]\nmembers = ["linked/api"]\n')
        (member / "qq.toml").write_text('name = "escaped"\nversion = "1.0.0"\n')
        result = report("sync", "--json", cwd=workspace, code=1)
        if not (result["ok"] is False and result["err"].startswith("symlink:")):
            raise AssertionError(result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-workspace-") as tmp:
        check(args.qq.resolve(), Path(tmp).resolve(), args.qqc.resolve() if args.qqc else None)
    print("PASS workspace discovery, shared lock, why, and vendor materialization")
