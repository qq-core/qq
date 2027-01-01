#!/usr/bin/env python3
"""Link an imported lock-only package and its bundled C dependency offline."""
import argparse
import json
from pathlib import Path
import tomllib

from pkg_link_cases import ROOT, link_directory, link_env, run
from pkg_workspace_cases import require_cases
from seed_fixture import seed_copy
from test_pkg_mvs import Project, V


def package_result(tool, cwd, settings, *args, expected):
    result = run(tool, [*args, '--json'], cwd, settings, int(not expected['ok']))
    report = json.loads(result.stdout)
    if result.stderr or report.get('ok') is not expected['ok'] or report != expected:
        raise AssertionError((expected, result))


def native_rows(qq, app, settings, package, status, sites):
    rows = json.loads(run(qq, ['pkg-audit', '--json'], app, settings).stdout)
    locations = [dict(function='link.' + key, file='qq.toml', line=line) for key, line in sites]
    native = [r for r in rows if any(x['file'] == 'qq.toml' for x in r['required_by'])]
    if native != [dict(package=package, capability='extern', required_by=locations)]:
        raise AssertionError(rows)
    text = run(qq, ['pkg-audit'], app, settings).stdout
    if f'{package} extern ({status})\n' not in text:
        raise AssertionError(text)


def check_manifest(root, qq):
    app, lib = root / 'app', root / 'lib'
    app.mkdir()
    lib.mkdir()
    settings = link_env(root)
    (app / 'main.qq').write_text('main() uint: 0\n')
    project = ('name="app"\nentry="main.qq"\n[deps]\nsupport={path="../lib"}\n'
               '[link]\nlibs=["m"]\n')
    (app / 'qq.toml').write_text(project + '[allow-unsafe]\nsupport=["extern"]\n')
    (lib / 'lib.qq').write_text('value() uint: 1\n')
    (lib / 'stub.c').write_text('int answer(void) { return 42; }\n')
    (lib / 'include').mkdir()
    (lib / 'qq.toml').write_text(
        'version="1.0.0"\n["li\\u006ek"]\nlibs=[\n "m"\n]\nsearch=[]\n'
        'pkg_config=["qq-offline-fixture"]\nc_sources=["stub.c"]\n'
        'include_dirs=["include"]\npkg_config_headers=["qq-offline-fixture"]\n')
    run(qq, ['sync'], app, settings)
    lock = app / 'qq.lock'
    snapshot = lock.read_bytes()
    pins = tomllib.loads(snapshot.decode())['pkg']
    if [(p['name'], p['effects']) for p in pins] != [('support', 'mem')]:
        raise AssertionError(pins)
    sites = [('libs', 3), ('pkg_config', 7), ('c_sources', 8), ('include_dirs', 9), ('pkg_config_headers', 10)]
    native_rows(qq, app, settings, 'support', 'granted', sites)
    (app / 'qq.toml').write_text(project)
    native_rows(qq, app, settings, 'support', 'missing grant', sites)
    if lock.read_bytes() != snapshot:
        raise AssertionError('audit changed the project lock')


def check(root, qq, qqc):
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
    settings = dict(link_env(root), QQ_CACHE_DIR=str(root / 'checks'))

    def command(tool, *args, status=0):
        return run(tool, list(args), app, settings, status)

    def program(answer):
        src.write_text(f'import adapter\nmain() i32 uses io mem: if adapter.value()=={answer}: 0 else: 3\n')

    def link(tool):
        command(tool, 'run', '-t', 'native')

    package_result(qq, app, settings, 'sync', expected=dict(ok=True, n=5, cached=0, fetched=5))
    package_result(qq, app, settings, 'vendor', expected=dict(ok=True, n=5))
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
    sites = [('c_sources', 3), ('include_dirs', 4)]
    native_rows(qq, app, settings, 'cbridge', 'granted', sites)
    for tool in qq, qqc:
        command(tool, 'check', 'main.qq')
        link(tool)
    (root / 'fixture-offline').rename(fixture)
    for tool in qq, qqc:
        tests = command(tool, 'test', '-t', 'native', '--json', 'link_test.qq')
        require_cases(tests, ('link_test.qq',), 'offline native inputs')
    report = json.loads(command(qq, 'safety', '--json', 'main.qq').stdout)
    if report.get('ok') is not True or [s['package'] for s in report['native_link']] != ['cbridge']:
        raise AssertionError(report)
    print('PASS lock-only import links vendored C and activates only its own test dependency', flush=True)

    manifest.write_text(app_base + grants.replace('cbridge=["extern"]\n', ''))
    native_rows(qq, app, settings, 'cbridge', 'missing grant', sites)
    for tool in qq, qqc:
        command(tool, 'check', 'main.qq')
        result = command(tool, 'run', '-t', 'native', status=1)
        if 'link_requires_extern:cbridge' not in result.stderr:
            raise AssertionError(result)
    if pinfile.read_bytes() != lock or (app / 'qq.lock').exists():
        raise AssertionError('native link changed the shared lock or created a member lock')
    print('PASS existing grants apply to link-only C packages and the shared lock is unchanged', flush=True)


def check_shared_snapshot(root, qq, qqc):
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
    dev = dep.replace('[deps]', '[dev-deps]')
    project.doc.write_text(dep + grant)
    second_doc.write_text(dev + grant)

    library = project.registry / 'pkgs' / f'common-{V}'
    with (library / 'qq.toml').open('a') as manifest:
        manifest.write('[link]\nc_sources=["common.c"]\n')
    (library / 'common.c').write_text('int common_value(void) { return 7; }\n')
    lockfile = workspace / 'qq.lock'
    package_result(qq, project.app, project.config, 'sync', expected=dict(ok=True, n=1, cached=0, fetched=1))
    lock = lockfile.read_bytes()
    pins = [(p['name'], p['version']) for p in tomllib.loads(lock.decode())['pkg']]
    if pins != [('common', V)]:
        raise AssertionError(pins)
    package_result(qq, project.app, project.config, 'sync', '--locked',
                   expected=dict(ok=True, n=1, cached=1, fetched=0))
    package_result(qq, workspace, project.config, 'vendor', expected=dict(ok=True, n=1))

    project.registry.rename(root / 'offline-registry')
    project.cache.rename(root / 'offline-cache')
    settings = dict(project.config, QQ_CACHE=str(root / 'cold-cache'))
    del settings['QQ_REGISTRY']
    for allowed in True, False:
        second_manifest = dev + (grant if allowed else '')
        second_doc.write_text(second_manifest)
        expected = {'ok': True, 'n': 1} if allowed else {'ok': False, 'err': 'link_requires_extern:common'}
        for tool in qq, qqc:
            for command in 'pkg-verify', 'vendor':
                package_result(tool, workspace, settings, command, expected=expected)
                if project.doc.read_text() != dep + grant or second_doc.read_text() != second_manifest:
                    raise AssertionError((tool, command, 'changed a member manifest'))
                if lockfile.read_bytes() != lock or (root / 'cold-cache').exists():
                    raise AssertionError((tool, command, 'changed the shared lock or cold cache'))
    print('PASS workspace verifies one vendored package under each member grant', flush=True)


def check_empty_owner(root, qq, qqc):
    qqc = seed_copy(root, qqc, forward_to=qq)
    child = root / 'child'
    child.mkdir()
    (child / 'qq.toml').write_text('')
    (child / 'qq.lock').write_text('')
    (root / 'qq.toml').write_text(f'[deps]\ncommon="{V}"\n')
    settings = link_env(root)

    # Link discovery skips the empty child manifest and must use the parent's lock.
    for lock, error in ((False, 'missing_lock'), (True, 'not_locked:common')):
        if lock:
            (root / 'qq.lock').write_text('')
        for tool in qq, qqc:
            for command in 'pkg-verify', 'vendor':
                package_result(tool, child, settings, command, expected=dict(ok=False, err=error))
    print('PASS an empty manifest still uses its discovered owner for link checks', flush=True)


def check_distant_workspace(root, qq, qqc):
    qqc = seed_copy(root, qqc, forward_to=qq)
    workspace = root / 'qq.toml'
    member = root.joinpath(*(['d'] * 64))
    workspace.write_text(f'[workspace]\nmembers=["{member.relative_to(root).as_posix()}"]\n')
    member.mkdir(parents=True)
    (member / 'qq.toml').write_text('name="listed"\n')
    member_work = member.joinpath(*(['b'] * 63))
    member_work.mkdir(parents=True)
    project = root.joinpath(*(['a'] * 65))
    project.mkdir(parents=True)
    (project / 'qq.toml').write_text('name="unlisted"\n')
    work = project.joinpath(*(['b'] * 63))
    work.mkdir(parents=True)
    settings = link_env(root)
    expected = dict(ok=False, err='workspace_package_missing')

    # At 128 ancestors the caller misses the workspace, but the project can see it.
    for tool in qq, qqc:
        for cwd in work.parent, work:
            for command in 'pkg-verify', 'vendor':
                package_result(tool, cwd, settings, command, expected=expected)
        if (root / 'vendor').exists() or (project / 'vendor').exists():
            raise AssertionError('rejected workspace created a vendor directory')

    for tool in qq, qqc:
        for command in 'pkg-verify', 'vendor':
            package_result(tool, member_work, settings, command, expected=dict(ok=True, n=0))
        if not (root / 'vendor').is_dir() or (member / 'vendor').exists():
            raise AssertionError('listed member did not use the workspace vendor directory')

    workspace.unlink()
    for tool in qq, qqc:
        for command in 'pkg-verify', 'vendor':
            package_result(tool, work, settings, command, expected=dict(ok=True, n=0))
    print('PASS workspace lookup from a distant working directory', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qq', type=Path, default=ROOT / 'bin/qq')
    parser.add_argument('--qqc', type=Path, default=ROOT / 'target/release/qqc')
    args = parser.parse_args()
    with link_directory('qq-manifest-link-') as root:
        check_manifest(root, args.qq.resolve())
    with link_directory('qq-lock-only-link-') as root:
        check(root, args.qq.resolve(), args.qqc.resolve())
    with link_directory('qq-shared-link-') as root:
        check_shared_snapshot(root, args.qq.resolve(), args.qqc.resolve())
    with link_directory('qq-empty-owner-') as root:
        check_empty_owner(root, args.qq.resolve(), args.qqc.resolve())
    with link_directory('qq-distant-workspace-') as root:
        check_distant_workspace(root, args.qq.resolve(), args.qqc.resolve())


if __name__ == '__main__':
    main()
