"""Check FIFO retry for a live pin with an unavailable ancestor."""

import json
import os
from pathlib import Path
import re
import subprocess


MISSING_ALPHA = re.compile(r"(?m)missing:[^\r\n]*[/\\]alpha(?=\r?$)")


def diagnostic_offset(stderr, diagnostic):
    if isinstance(diagnostic, str):
        return stderr.find(diagnostic)
    match = diagnostic.search(stderr)
    return match.start() if match else -1


def check_deferred_routes(qq: Path, seed: Path, root: Path, std: Path):
    workspace = root / "workspace"
    app = workspace / "app"
    src = app / "src"
    src.mkdir(parents=True)
    (workspace / "qq.toml").write_text('[workspace]\nmembers = ["app"]\n')
    (app / "qq.toml").write_text(
        'name = "app"\n[deps]\nalpha = { path = "../../alpha" }\n'
        '[dev-deps]\nzeta = { path = "../../zeta" }\n'
    )
    cache = root / "cache"
    options = dict(os.environ, QQ_STD=str(std), QQ_HOME=str(root / "home"), QQ_CACHE=str(cache),
                   QQ_CACHE_DIR=str(root / "checks"), QQ_NO_CACHE="1")
    leaves = {"leaf": src / "local_leaf"}

    def run(tool, *args):
        return subprocess.run([tool, *args], cwd=app, env=options, text=True, capture_output=True, timeout=30)

    def package(name, child="", source="value() int: 5\n"):
        folder = leaves.get(name, root / name)
        (folder / "src").mkdir(parents=True)
        deps = ""
        if child:
            relative = Path(os.path.relpath(leaves.get(child, root / child), folder)).as_posix()
            deps = f'[deps]\n{child} = {{ path = "{relative}" }}\n'
        (folder / "qq.toml").write_text(f'name = "{name}"\n' + deps)
        (folder / "src/lib.qq").write_text(source)
        return folder

    active = "import zeta_middle\nvalue() int: zeta_middle.value()\n"
    alpha = package("alpha", "alpha_middle")
    package("alpha_middle", "leaf")
    zeta = package("zeta", "zeta_middle", active)
    middle = package("zeta_middle", "leaf")
    leaf = package("leaf", "tail_value", "value() int: 7\n")
    package("tail_value", source="value() int: 3\n")
    zeta_src = zeta / "src/lib.qq"
    zeta_local = zeta / "src/zeta_middle"
    zeta_local.mkdir()
    (zeta_local / "missing.qq").write_text("value() int: 5\n")
    (src / "wrapper.qq").write_text("import zeta\nvalue() int: zeta.value()\n")
    good = run(qq, "sync", "--json")
    if good.returncode or json.loads(good.stdout)["n"] != 6:
        raise AssertionError(good)
    alpha.rename(root / "alpha-offline")
    cache.rename(root / "cold")
    lock = workspace / "qq.lock"
    pins = lock.read_bytes()
    entry = src / "order_test.qq"

    def unchanged():
        if lock.read_bytes() != pins or (app / "qq.lock").exists() or cache.exists():
            raise AssertionError("live test changed the lock or cache")

    def verify(imports, body, errors=(), absent=()):
        entry.write_text("".join(f"import {name}\n" for name in imports) +
                         f'test "shared leaf": assert({body})\n')
        for tool in qq, seed:
            result = run(tool, "test", "-t", "interp", "--json", "src/order_test.qq")
            if result.returncode != bool(errors):
                raise AssertionError((imports, result))
            if errors:
                positions = [diagnostic_offset(result.stderr, error) for error in errors]
                if min(positions) < 0 or positions != sorted(positions):
                    raise AssertionError(result)
                if any(diagnostic_offset(result.stderr, error) >= 0 for error in absent):
                    raise AssertionError(result)
            else:
                report = json.loads(result.stdout)
                if report["total"] != 1 or report["passed"] != 1 or result.stderr:
                    raise AssertionError(result)
            unchanged()

    missing = (MISSING_ALPHA,)
    for helper in ("import leaf as locked_leaf\nvalue() int: locked_leaf.value()\n",
                   "value() int: leaf.value()\n"):
        (src / "helper.qq").write_text(helper)
        (src / "helper2.qq").write_text(helper)
        expr = "zeta.value() + helper.value() == 12"
        verify(("helper", "zeta"), expr)
        verify(("zeta", "helper"), expr)
        verify(("helper", "helper2", "zeta"), "zeta.value() + helper.value() + helper2.value() == 19")
        verify(("helper",), "helper.value() == 7", missing)
        verify(("wrapper", "helper"), "wrapper.value() + helper.value() == 12")
        verify(("helper", "wrapper"), "wrapper.value() + helper.value() == 12", missing)

        zeta_src.write_text("value() int: 5\n")
        verify(("helper", "zeta"), expr, missing)
        zeta_src.write_text('import "zeta_middle/missing" as local\nvalue() int: local.value()\n')
        verify(("helper", "zeta"), expr, missing)
        verify(("zeta", "helper"), expr)
        zeta_src.write_text(active)

        manifest = middle / "qq.toml"
        saved = manifest.read_bytes()
        manifest.write_text('name = "zeta_middle"\n')
        mismatch = ("lock_deps_mismatch:zeta_middle",)
        verify(("helper", "zeta"), expr, missing, mismatch)
        verify(("zeta", "helper"), expr, mismatch, missing)
        manifest.write_bytes(saved)

        middle_src, leaf_src = middle / "src/lib.qq", leaf / "src/lib.qq"
        saved_sources = middle_src.read_bytes(), leaf_src.read_bytes()
        middle_src.write_text("value() int: missing_middle_value()\n")
        leaf_src.write_text("value() int: missing_leaf_value()\n")
        controls = ("missing_leaf_value", "missing_middle_value")
        verify(("helper", "zeta"), expr, controls, missing)
        verify(("zeta", "helper"), expr, controls[::-1], missing)
        for source, saved in zip((middle_src, leaf_src), saved_sources, strict=True):
            source.write_bytes(saved)
    cascade = src / "cascade.qq"
    cascade.write_text("import leaf as first\nimport tail_value as next\nvalue() int: first.value()+next.value()\n")
    verify(("cascade", "zeta"), "cascade.value() == 10")
    cascade.write_text("import tail_value as next\nimport leaf as first\nvalue() int: first.value()+next.value()\n")
    verify(("cascade", "zeta"), "cascade.value() == 10", missing)

    (src / "helper.qq").write_text('import "leaf/missing" as selected\nvalue() int: selected.value()\n')
    (src / "leaf").mkdir()
    (src / "leaf/missing.qq").write_text("value() int: 5\n")
    verify(("helper", "zeta"), "helper.value() == 5", missing)

    (src / "helper.qq").write_text("import leaf as locked_leaf\nvalue() int: locked_leaf.value()\n")
    for name in ("prefix_parse", "pending_parse"):
        (src / f"{name}.qq").write_text("value() int: )\n")
    entry.write_text('import prefix_parse\nimport helper\nimport pending_parse\ntest "prefix": assert(true)\n')
    for tool in qq, seed:
        result = run(tool, "test", "-t", "interp", "--json", "src/order_test.qq")
        if result.returncode != 1:
            raise AssertionError(result)
        prefix = result.stderr.find("prefix_parse.qq")
        route = diagnostic_offset(result.stderr, MISSING_ALPHA)
        first, second = (prefix, route) if tool == qq else (route, prefix)
        if not 0 <= first < second:
            raise AssertionError(result)
        if "pending_parse.qq" in result.stderr:
            raise AssertionError(result)
        unchanged()

    (leaf / "src/lib.qq").write_text('import "./inside"\nvalue() int: inside.shared_value()\n')
    (leaf / "src/inside.qq").write_text("pkg shared_value() int: 7\n")
    verify(('"local_leaf/src/lib" as already', "helper", "zeta"),
           "already.value() + helper.value() + zeta.value() == 19")
    print("PASS deferred live path imports preserve queue and diagnostic order")
