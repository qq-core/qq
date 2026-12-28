#!/usr/bin/env python3
"""Link an imported lock-only package and its bundled C dependency offline."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from pkg_test_cases import require_cases
from seed_fixture import seed_copy
from test_pkg_mvs import Project, V, run as run_json

ROOT = Path(__file__).resolve().parents[1]


def _require_assertions():
    if not __debug__:
        raise SystemExit('package link checks require Python assertions')


def check(root, qq, qqc):
    _require_assertions()
    ws = root / 'workspace'
    app, other = ws / 'app', ws / 'other'
    adapter, bridge = root / 'adapter', root / 'cbridge'
    fixture, parked, sibling = root / 'fixture', root / 'parked', root / 'sibling'
    for package in app, other, adapter, bridge, fixture, parked, sibling:
        package.mkdir(parents=True)
    (ws / 'qq.toml').write_text('[workspace]\nmembers=["app","other"]\n')
    (other / 'qq.toml').write_text('[deps]\nsibling={path="../../sibling"}\n[allow-unsafe]\nsibling=["extern"]\n')
    grants = ('[allow-unsafe]\nadapter=["extern","mem"]\ncbridge=["extern"]\n'
              'fixture=["extern","mem"]\nparked=["extern"]\n')
    manifest = app / 'qq.toml'
    app_base = 'name="app"\nentry="main.qq"\n[dev-deps]\nfixture={path="../../fixture"}\n'
    active = '[deps]\nadapter={path="../../adapter"}\n'
    manifest.write_text(app_base + grants + active + 'parked={path="../../parked"}\n')
    (adapter / 'qq.toml').write_text('version="1.0.0"\n[deps]\ncbridge={path="../cbridge"}\n')
    (adapter / 'lib.qq').write_text('extern "bridge_value" native_value() i32 uses io\n'
                                    'value() i32 uses io mem: native_value()\n')
    (bridge / 'qq.toml').write_text('version="1.0.0"\n[link]\nc_sources=["bridge.c"]\ninclude_dirs=["include"]\n')
    (bridge / 'include').mkdir()
    (bridge / 'include/bridge.h').write_text('#define ANSWER 42\n')
    (bridge / 'bridge.c').write_text('#include "bridge.h"\nint bridge_value(void) { return ANSWER; }\n')
    (fixture / 'qq.toml').write_text('version="1.0.0"\n[link]\nc_sources=["fixture.c"]\n')
    (fixture / 'fixture.c').write_text('int fixture_value(void) { return 17; }\n')
    (fixture / 'lib.qq').write_text('extern fixture_value() i32 uses io\n'
                                    'value() i32 uses io mem: fixture_value()\n')
    for unused in parked, sibling:
        (unused / 'qq.toml').write_text('version="1.0.0"\n[link]\npkg_config=["qq-fixture-must-not-load"]\n')
    (app / 'link_test.qq').write_text('import adapter\nimport fixture\n'
                                     'test "offline native inputs":\n'
                                     ' assert(adapter.value()==42 && fixture.value()==17)\n')
    src = app / 'main.qq'
    cache = root / 'cache'
    settings = dict(os.environ, QQ_HOME=str(root / 'home'), QQ_CACHE=str(cache),
                    QQ_CACHE_DIR=str(root / 'checks'), QQ_STD=str(ROOT / 'std'))

    def run(tool, *args, status=0):
        result = subprocess.run([tool, *args], cwd=app, env=settings, capture_output=True,
                                text=True, timeout=60)
        assert result.returncode == status, (tool, args, result)
        return result

    def program(answer):
        src.write_text(f'import adapter\nmain() i32 uses io mem: if adapter.value()=={answer}: 0 else: 3\n')

    def link(tool):
        run(tool, 'run', '-t', 'native')

    assert json.loads(run(qq, 'sync', '--json').stdout)['n'] == 5
    assert json.loads(run(qq, 'vendor', '--json').stdout)['n'] == 5
    pinfile = ws / 'qq.lock'
    lock = pinfile.read_bytes()
    manifest.write_text(app_base + grants + active)
    (bridge / 'include/bridge.h').write_text('#define ANSWER 57\n')
    program(57)
    for tool in qq, qqc:
        link(tool)
    print('PASS declared paths link live C edits and skip inactive packages', flush=True)

    manifest.write_text(app_base + grants)
    for path in adapter, bridge, cache, fixture:
        path.rename(root / f'{path.name}-offline')
    program(42)
    for tool in qq, qqc:
        run(tool, 'check', 'main.qq')
        link(tool)
    (root / 'fixture-offline').rename(fixture)
    for tool in qq, qqc:
        tests = run(tool, 'test', '-t', 'native', '--json', 'link_test.qq')
        require_cases(tests, ('link_test.qq',), 'offline native inputs')
    report = json.loads(run(qq, 'safety', '--json', 'main.qq').stdout)
    assert [s['package'] for s in report['native_link']] == ['cbridge'], report
    print('PASS lock-only import links vendored C and activates only its own test dependency', flush=True)

    manifest.write_text(app_base + grants.replace('cbridge=["extern"]\n', ''))
    for tool in qq, qqc:
        run(tool, 'check', 'main.qq')
        result = run(tool, 'run', '-t', 'native', status=1)
        assert 'link_requires_extern:cbridge' in result.stderr, result
    assert pinfile.read_bytes() == lock and not (app / 'qq.lock').exists()
    print('PASS existing grants apply to link-only C packages and the shared lock is unchanged', flush=True)


def check_shared_snapshot(root, qq, qqc):
    _require_assertions()
    qqc = seed_copy(root, qqc, forward_to=qq)
    project = Project(root, qq, qqc)
    project.select('workspace/first', common=V)
    workspace = project.app.parent
    (workspace / 'qq.toml').write_text('[workspace]\nmembers=["first","second"]\n')
    second = workspace / 'second'
    second.mkdir()
    second_doc = second / 'qq.toml'
    dep = f'[deps]\ncommon="{V}"\n'
    grant = '[allow-unsafe]\ncommon=["extern"]\n'
    for doc in project.doc, second_doc:
        doc.write_text(dep + grant)

    library = project.registry / 'pkgs' / f'common-{V}'
    with (library / 'qq.toml').open('a') as manifest:
        manifest.write('[link]\nc_sources=["common.c"]\n')
    (library / 'common.c').write_text('int common_value(void) { return 7; }\n')
    lockfile = project.lock = workspace / 'qq.lock'
    project.sync(common=V)
    lock = lockfile.read_bytes()
    vendored = run_json(qq, ['vendor'], workspace, project.config)
    assert vendored.returncode == 0 and not vendored.stderr, vendored

    project.registry.rename(root / 'offline-registry')
    project.cache.rename(root / 'offline-cache')
    settings = dict(project.config, QQ_CACHE=str(root / 'cold-cache'))
    del settings['QQ_REGISTRY']
    for allowed in True, False:
        second_doc.write_text(dep + (grant if allowed else ''))
        expected = {'ok': True, 'n': 1} if allowed else {'ok': False, 'err': 'link_requires_extern:common'}
        for tool in qq, qqc:
            for command in 'pkg-verify', 'vendor':
                result = run_json(tool, [command], workspace, settings)
                assert result.returncode == int(not allowed) and not result.stderr, result
                assert json.loads(result.stdout) == expected, result
    assert lockfile.read_bytes() == lock and not (root / 'cold-cache').exists()
    print('PASS workspace verifies one vendored package under each member grant', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qq', type=Path, default=ROOT / 'bin/qq')
    parser.add_argument('--qqc', type=Path, default=ROOT / 'target/release/qqc')
    args = parser.parse_args()
    _require_assertions()
    with tempfile.TemporaryDirectory(prefix='qq-lock-only-link-') as directory:
        check(Path(directory).resolve(), args.qq.resolve(), args.qqc.resolve())
    with tempfile.TemporaryDirectory(prefix='qq-shared-link-') as directory:
        check_shared_snapshot(Path(directory).resolve(), args.qq.resolve(), args.qqc.resolve())


if __name__ == '__main__':
    main()
