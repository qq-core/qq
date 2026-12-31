"""Check declarative link input paths and package permissions."""
import json
import os
import select
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

from query_client import stdio_process

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def link_directory(prefix):
    # TemporaryDirectory retains aliases in TMPDIR. Cache and output paths need physical parents.
    with tempfile.TemporaryDirectory(prefix=prefix) as tmp:
        yield Path(tmp).resolve()


def link_env(root):
    return dict(os.environ, QQ_HOME=str(root / "home"), QQ_CACHE=str(root / "cache"), QQ_STD=str(ROOT / "std"))


def run(qq: Path, args: list[str], cwd: Path, env: dict[str, str], code: int = 0):
    p = subprocess.run([str(qq), *args], cwd=cwd, env=env, text=True, capture_output=True, timeout=60)
    if p.returncode != code or (code == 0 and p.stderr):
        raise AssertionError((args, p.returncode, p.stdout, p.stderr))
    return p


@contextmanager
def matching_session(qq, cwd, env, entry):
    with stdio_process([qq, "serve", entry], cwd=cwd, env=env) as proc:
        def query(op, code=0):
            proc.stdin.write((op + "\n").encode())
            proc.stdin.flush()
            if not select.select([proc.stdout], [], [], 15)[0]:
                raise AssertionError(("serve timeout", op))
            live = json.loads(proc.stdout.readline())
            fresh = run(qq, [op, "--json", entry], cwd, env, code)
            expected = json.loads(fresh.stdout)
            if fresh.stderr or live != expected or expected["ok"] != (code == 0):
                raise AssertionError((op, live, expected, fresh.stderr))
            return live

        yield query


def workspace_session(qq, root, app, env):
    manifest = root / "qq.toml"
    original = manifest.read_text()
    removed = '[workspace]\nmembers = ["tools/fixture"]\n'
    with matching_session(qq, app, env, "main.qq") as query:
        for body, code in ((original, 0), (removed, 1), (original, 0)):
            manifest.write_text(body)
            for op in ("c", "cost", "safety"):
                row = query(op, code)
                if code and "workspace_package_missing" not in row["errors"][0]["msg"]:
                    raise AssertionError((op, row))


def config_session(qq, root, env, safety):
    manifest = root / "qq.toml"
    original = manifest.read_text()
    bundle = root / "native" / "util" / "value.c"
    bundle.parent.mkdir(parents=True)
    source = "int value(void) { return 1; }\n"
    bundle.write_text(source)
    with matching_session(qq, root, env, "src/main.qq") as query:
        for lib in ("m", "z"):
            manifest.write_text(original + f'libs=["{lib}"]\nc_sources=["native/util/value.c"]\n')
            query("cost")
            linked = query("safety")
            if linked["native_link"][0]["libs"] != [lib]:
                raise AssertionError(linked)
        bundle.unlink()
        if not query("safety", 1).get("link_error", "").startswith("missing:"):
            raise AssertionError("missing C source was not reported")
        bundle.write_text(source)
        if query("safety") != linked:
            raise AssertionError("restored C source did not recover the link report")
        manifest.write_text('name = "app"\n')
        query("c")
        if "native_link" in query("safety"):
            raise AssertionError("removed link declaration still present")
        manifest.write_text(original)
        if query("safety") != safety:
            raise AssertionError("restored link declaration did not recover the link report")
        # Changing a parent leaves the entry kind and the project listing intact.
        (bundle.parent / "entry.qq").write_text("main() int: 0\n")
        manifest.write_text('entry="native/util/entry.qq"\n' + original)
        query("c")
        moved = bundle.parent.rename(bundle.parent.with_name("saved"))
        bundle.parent.symlink_to(moved, target_is_directory=True)
        rejected = query("c", 1)
        if "symlinked entry" not in rejected["errors"][0]["msg"]:
            raise AssertionError(rejected)
        bundle.parent.unlink()
        moved.rename(bundle.parent)
        query("c")
        manifest.write_text(original)


def check_manifests(qq):
    invalid_manifests = [
        ('link = "sqlite3"\n', "link_bad_table"),
        ('link.libs = ["sqlite3"]\n', "link_bad_table"),
        ('[[link]]\nlibs = ["sqlite3"]\n', "link_bad_table"),
        ('[link.extra]\nlibs = ["sqlite3"]\n', "link_bad_table"),
        ('[link]\nlibs = ["-Wl,--whole-archive"]\n', "link_bad_libs:-Wl,--whole-archive"),
        ('[link]\nlibs = ["same", "same"]\n', "link_duplicate_libs:same"),
        ('[link]\nsearch = ["lib", "lib"]\n', "link_duplicate_search:lib"),
        ('[link]\npkg_config = ["foo", "foo"]\n', "link_duplicate_pkg_config:foo"),
        ('[link]\npkg_config = ["-c"]\n', "link_bad_pkg_config:-c"),
        ('[link]\nsearch = ["-fplugin=bad.so"]\n', "link_bad_search:-fplugin=bad.so"),
        ('[link]\nc_sources = ["../outside.c"]\n', "link_bad_c_sources:../outside.c"),
        ('[link]\nc_sources = ["/tmp/source.c"]\n', "link_bad_c_sources:/tmp/source.c"),
        ('[link]\nc_sources = ["C:/source.c"]\n', "link_bad_c_sources:C:/source.c"),
        ('[link]\nc_sources = ["@response.c"]\n', "link_bad_c_sources:@response.c"),
        ('[link]\nc_sources = ["-response.c"]\n', "link_bad_c_sources:-response.c"),
        ('[link]\nc_sources = ["src/-response.c"]\n', "link_bad_c_sources:src/-response.c"),
        ('[link]\nc_sources = ["src/name@response.c"]\n', "link_bad_c_sources:src/name@response.c"),
        ('[link]\nc_sources = [".ENV/bridge.c"]\n', "link_bad_c_sources:.ENV/bridge.c"),
        ('[link]\nc_sources = [".c"]\n', "link_bad_c_sources:.c"),
        ('[link]\nc_sources = ["src\\\\source.c"]\n', r"link_bad_c_sources:src\source.c"),
        ('[link]\nc_sources = ["target/source.c"]\n', "link_bad_c_sources:target/source.c"),
        ('[link]\nc_sources = ["source.cc"]\n', "link_bad_c_sources:source.cc"),
        ('[link]\ninclude_dirs = ["../include"]\n', "link_bad_include_dirs:../include"),
        ('[link]\ninclude_dirs = ["@response"]\n', "link_bad_include_dirs:@response"),
        ('[link]\ninclude_dirs = ["include/@response"]\n', "link_bad_include_dirs:include/@response"),
        ('[link]\ninclude_dirs = ["include", "include"]\n', "link_duplicate_include_dirs:include"),
        ('[link]\nbuild = "./configure"\n', "link_unknown_key:build"),
        ('[link]\nc_sources = []\n', "link_empty"),
        ('[link]\nlibs = []\n', "link_empty"),
    ]
    with link_directory("qq-link-verify-") as root:
        env = link_env(root)
        for body, expected in invalid_manifests:
            (root / "qq.toml").write_text(body)
            p = run(qq, ["pkg-verify", "--json"], root, env, 1)
            if json.loads(p.stdout) != {"ok": False, "err": expected}:
                raise AssertionError(p.stdout)


def check_bundled_paths(qq):
    with link_directory("qq-link-bundled-paths-") as root:
        (root / "src").mkdir()
        (root / "include").mkdir()
        (root / "src/bridge.c").write_text("int bridge(void) { return 1; }\n")
        (root / "include/bridge.h").write_text("int bridge(void);\n")
        env = link_env(root)

        def verify(prefix=None):
            result = run(qq, ["pkg-verify", "--json"], root, env, int(prefix is not None))
            report = json.loads(result.stdout)
            if prefix is None:
                if report != {"ok": True, "n": 0}:
                    raise AssertionError(report)
            elif not report["err"].startswith(prefix):
                raise AssertionError((prefix, report))

        (root / "qq.toml").write_text('[link]\nc_sources = ["src/bridge.c"]\ninclude_dirs = ["include"]\n')
        verify()
        (root / "bridge.c").write_text("int root_bridge(void) { return 1; }\n")
        (root / ".git").symlink_to(root / "src", target_is_directory=True)
        (root / "qq.lock").write_text("# workspace lock\n")
        (root / "qq.toml").write_text('[link]\nc_sources = ["src/bridge.c"]\n')
        verify("symlink:")
        (root / ".git").unlink()
        (root / "src/.git").mkdir()
        (root / "src/.git/hidden.h").write_text("int hidden(void);\n")
        verify("link_unhashed_input:")
        (root / "src/.git/hidden.h").unlink()
        (root / "src/.git").rmdir()
        (root / "qq.lock").unlink()
        (root / "qq.toml").write_text('[link]\nc_sources = ["src/bridge.c"]\ninclude_dirs = ["include"]\n')
        verify()
        (root / "bridge.c").unlink()
        for field, path in (("c_sources", "src/missing.c"), ("include_dirs", "missing")):
            (root / "qq.toml").write_text(f'[link]\n{field} = ["{path}"]\n')
            verify("missing:")
        outside = root / "outside.c"
        outside.write_text("int outside(void);\n")
        (root / "src/link.c").symlink_to(outside)
        (root / "qq.toml").write_text('[link]\nc_sources = ["src/link.c"]\n')
        verify("symlink:")
        (root / "src/link.c").unlink()
        source_ignored = root / "src" / "target"
        source_ignored.mkdir()
        (source_ignored / "hidden.h").write_text("int hidden(void);\n")
        (root / "qq.toml").write_text('[link]\nc_sources = ["src/bridge.c"]\n')
        verify("link_unhashed_input:")
        (source_ignored / "hidden.h").unlink()
        source_ignored.rmdir()
        (root / "include-link").symlink_to(root / "include", target_is_directory=True)
        (root / "qq.toml").write_text('[link]\ninclude_dirs = ["include-link"]\n')
        verify("symlink:")
        (root / "include-link").unlink()
        nested = root / "include" / "nested"
        nested.mkdir()
        nested_link = nested / "outside.h"
        nested_link.symlink_to(root / "include" / "bridge.h")
        (root / "qq.toml").write_text('[link]\ninclude_dirs = ["include"]\n')
        verify("symlink:")
        nested_link.unlink()
        nested.rmdir()
        ignored = root / "include" / "target"
        ignored.mkdir()
        (ignored / "hidden.h").write_text("int hidden(void);\n")
        verify("link_unhashed_input:")


def check_dependency_grants(qq):
    with link_directory("qq-link-dep-verify-") as root:
        app = root / "app"
        dep = root / "dep"
        app.mkdir()
        dep.mkdir()
        env = link_env(root)
        (app / "qq.toml").write_text(
            'name = "verify-app"\nversion = "0.1.0"\n[deps]\ndep = { path = "../dep" }\n'
        )
        (dep / "qq.toml").write_text(
            'name = "dep"\nversion = "0.1.0"\nsrc = "src"\n[link]\nlibs = ["-Wl,--whole-archive"]\n'
        )
        (dep / "src").mkdir()
        (dep / "src" / "lib.qq").write_text("dep_value() int: 1\n")
        p = run(qq, ["sync", "--json"], app, env, 1)
        if json.loads(p.stdout) != {
            "ok": False,
            "err": "link_bad_libs:-Wl,--whole-archive",
        }:
            raise AssertionError(p.stdout)
        (dep / "src" / "dep.c").write_text("int dep(void) { return 1; }\n")
        (dep / "qq.toml").write_text(
            'name = "dep"\nversion = "0.1.0"\nsrc = "src"\n["l\\u0069nk"]\nc_sources = ["src/dep.c"]\n'
        )
        denied = run(qq, ["sync", "--json"], app, env, 1)
        if json.loads(denied.stdout) != {"ok": False, "err": "link_requires_extern:dep"}:
            raise AssertionError(denied.stdout)
        (app / "qq.toml").write_text(
            'name = "verify-app"\nversion = "0.1.0"\n[deps]\ndep = { path = "../dep" }\n'
            '[allow-unsafe]\ndep = ["extern"]\n'
        )
        if not json.loads(run(qq, ["sync", "--json"], app, env).stdout)["ok"]:
            raise AssertionError("sync failed after granting extern")
        if os.name != "nt":
            # A declared dependency contributes link inputs even without an import.
            (app / "main.qq").write_text("main() int: 0\n")
            manifest = dep / "qq.toml"
            original = manifest.read_text()
            with matching_session(qq, app, env, "main.qq") as query:
                for libs in ([], ["m"], []):
                    manifest.write_text(original + f"libs = {json.dumps(libs)}\n")
                    query("cost")
                    row = query("safety")
                    if row["native_link"][0]["libs"] != libs:
                        raise AssertionError(row)
