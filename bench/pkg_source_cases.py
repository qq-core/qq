# SPDX-License-Identifier: Apache-2.0
"""Source validation before offline package lookup."""
from pkg_mvs_fixture import V


def source_schemes(p):
    p.select(common=V)
    p.sync(common=V)
    original = p.lock.read_text()
    prior = p.quoted_registry_source("common", V)
    if original.count(prior) != 1:
        raise AssertionError(original)
    p.config.pop("QQ_REGISTRY", None)
    tools = p.base / "tools"
    tools.mkdir()
    p.config["PATH"] = str(tools)
    for name in ("git", "curl"):
        tool = tools / name
        tool.write_text("#!/bin/sh\necho called > attempted\nexit 1\n")
        tool.chmod(0o700)

    def replay(spec, source, fail="", table="deps"):
        p.doc.write_text(f'name = "app"\nentry = "src/main.qq"\n[{table}]\ncommon = {spec}\n')
        p.lock.write_text(original.replace(prior, f'"{source}"'))
        p.cmd("sync", "--locked", fail=fail)
        p.check(fail)
        if (p.app / "attempted").exists():
            raise AssertionError(("unexpected fetch", spec, source))

    # Reuse a known tree. No fetch should be needed, even for legacy pins without a commit.
    archive = '{ url = "https://example.invalid/pkg.tgz" }'
    url = "url:https://example.invalid/pkg.tgz"
    replay(archive, url)
    for repo in ("https://example.invalid/a", "ssh://git@example.invalid/a", "git@example.invalid:a",
                 "file:///repo", "file:///work/repo#name"):
        replay(f'{{ git = "{repo}" }}', f"git:{repo}#HEAD")
    bad = "bad_spec:common"
    # The stored source agrees with each invalid manifest, so comparing them cannot catch it.
    for source in ("http://example.invalid/a", "file:///pkg", "https:///pkg"):
        replay(f'{{ url = "{source}" }}', f"url:{source}", bad)
    for repo, rev in (("http://example.invalid/a", "HEAD"), ("ssh://-host/a", "HEAD"),
                      ("git@example.invalid:a", "-branch"), ("file:///repo", "topic#-42"),
                      ("https://example.invalid/a", "feature#head")):
        replay(f'{{ git = "{repo}", rev = "{rev}" }}', f"git:{repo}#{rev}", bad)
    replay(r'{ url = "htt\u0070://example.invalid/a" }', "url:http://example.invalid/a", bad)
    replay('{ url = "http://example.invalid/a" }', url, bad, "dev-deps")
    for pin in ("git:git://example.invalid/a#main", "git:ssh://example.invalid/a", "git:file:///repo#-branch",
                "url:http://example.invalid/pkg", "url:https://", "registry:http://example.invalid#common@1.0.0",
                "other:pkg"):
        replay(archive, pin, "lock_bad_source:common")


def git_origins(p, doc, head, original, source):
    # Exact Git revisions and commits in a merged lock must agree before any fetch.
    rev = "1" * 40
    url = "https://example.invalid/common.git"
    pin = original.replace(source + '"', f'git:{url}#{rev}"\ncommit = "{rev}"')
    doc.write_text(head + f'[deps]\ncommon = {{git="{url}", rev="{rev}"}}\n')
    p.lock.write_text(pin)
    p.check()
    p.lock.write_text(pin.replace(f'commit = "{rev}"', f'commit = "{"2" * 40}"'))
    p.check("lock_commit_mismatch:common")
    # Only direct dependencies can name a local Git repository.
    local = "file:///repo"
    doc.write_text(doc.read_text().replace(url, local))
    p.lock.write_text(pin.replace(url, local))
    p.check("git_file_denied")
