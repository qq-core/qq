#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check SDK module suggestions without changing command results."""

import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path


def check(qq: Path, sdk: Path, work: Path) -> None:
    def run(*args: str, std: Path = sdk) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(qq), *args], cwd=work, env=dict(os.environ, QQ_STD=str(std)),
            capture_output=True, text=True, timeout=30, check=False,
        )

    def result(p: subprocess.CompletedProcess[str], code: int, *, hinted: bool = False,
               module: str = "std/collections") -> None:
        assert p.returncode == code, p
        assert ("Did you mean " in p.stderr) == hinted, p
        if hinted:
            assert module in p.stderr, p

    guide = run("guide", "std", "collectons")
    result(guide, 2, hinted=True)
    assert guide.stderr == ("qq guide std: no selection for 'collectons'. "
                            "Did you mean std/collections? Use qq doc --compact <mod> for an SDK module summary.\n")

    str_guide = run("guide", "std", "str")
    json_guide = run("guide", "std", "json")
    for single in (str_guide, json_guide):
        result(single, 0)
        assert single.stdout and not single.stderr, single
    mixed = run("guide", "std", "str", "collectons", "std/str.qq", "json", "unindexed_topic")
    result(mixed, 2, hinted=True)
    assert mixed.stdout == str_guide.stdout + json_guide.stdout and mixed.stderr == guide.stderr, mixed
    misses = run("guide", "std", "collectons", "unindexed_topic", std=work / "missing-guide-sdk")
    result(misses, 2, hinted=True)
    assert not misses.stdout and misses.stderr == guide.stderr, misses

    typo = "std/collectons.qq"
    listing = run("std", typo)
    result(listing, 1, hinted=True)
    assert not listing.stdout and "qq std: module not found: " + typo in listing.stderr, listing
    result(run("std", "std/tls_ne"), 1, hinted=True, module="std/tls_net")
    result(run("std", "std/tls_net"), 0)
    result(run("std", "std/_collections"), 1)
    structured = run("std", "--json", typo)
    result(structured, 1)
    assert not structured.stderr and json.loads(structured.stdout) == {
        "ok": False, "err": "qq std: module not found", "query": typo,
    }, structured

    for args in ((typo,), ("--compact", typo), ("std/collectons.deque_new",), ("std/vec", typo)):
        missing = run("doc", *args)
        result(missing, 1, hinted=True)
        assert not missing.stdout and "error[E001]" in missing.stderr, missing
    out = work / "api.html"
    out.write_text("previous output", encoding="utf-8")
    result(run("doc", "--html", "-o", str(out), typo), 1, hinted=True)
    assert out.read_text(encoding="utf-8") == "previous output"
    result(run("doc", "std/collections.zzzzzz"), 2)
    result(run("doc", "absent.qq", typo), 1)

    find = run("find", "STD/collectons.qq")
    result(find, 0, hinted=True)
    assert find.stdout == "no public std matches\n", find
    machine = run("find", "--json", typo)
    result(machine, 0)
    assert not machine.stderr and json.loads(machine.stdout) == [], machine
    result(run("find", "collectons"), 0)
    result(run("find", "std/collectons", "filter"), 0)
    hit = run("find", "std/filter")
    result(hit, 0)
    assert "filter(" in hit.stdout, hit

    # A symbol can be in a module with an unrelated name.
    missing = run("std", "utf8")
    if missing.returncode != 1 or missing.stdout or missing.stderr.split("`")[1::2] != ["qq find utf8"]:
        raise AssertionError(missing)
    search = run("find", "utf8", "--json")
    if search.returncode or search.stderr or not any(
        (hit["mod"], hit["name"]) == ("str", "is_utf8") for hit in json.loads(search.stdout)
    ):
        raise AssertionError(search)
    silent = run("std", "--json", "utf8")
    if silent.returncode != 1 or silent.stderr or json.loads(silent.stdout) != {
        "ok": False, "err": "qq std: module not found", "query": "utf8"
    }:
        raise AssertionError(silent)
    for query in ("utf 8", "foo/bar", "_private"):
        miss = run("std", query)
        if not miss.returncode or "qq find" in miss.stderr:
            raise AssertionError(miss)

    result(run("std", "std/zzzzzzzzzz"), 1)
    result(run("std", "std/../collections"), 2)
    for args in (("std", "std/collections"), ("doc", "--compact", "std/collections"),
                 ("find", "std/collections")):
        exact = run(*args)
        result(exact, 0)
        assert "deque_new" in exact.stdout, exact

    local = work / typo
    local.parent.mkdir()
    local.write_text("local_choice() uint: 1\n", encoding="utf-8")
    choice = run("doc", "--no-deps", typo)
    result(choice, 0)
    assert "local_choice()" in choice.stdout, choice

    custom = work / "custom"
    custom.mkdir()
    (custom / "collections.qq").mkdir()
    result(run("std", "collectons", std=custom), 1)

    syntax_form = "qq guide [std] [mod...]"
    usage = "usage: " + syntax_form
    reference = "For language syntax, see https://qq-lang.com/reference/"
    for topic in ("lang", "syntax"):
        hint = run("guide", topic)
        result(hint, 2)
        if hint.stdout or hint.stderr.splitlines() != [usage, reference]:
            raise AssertionError(hint)
    (custom / "syntax.qq").write_text("item() uint: 1\n", encoding="utf-8")
    module = run("guide", "std", "syntax", std=custom)
    result(module, 2)
    if module.stdout or "Use qq doc --compact std/syntax." not in module.stderr:
        raise AssertionError(module)
    topics = run("guide", std=work / "missing-guide-sdk")
    result(topics, 0)
    topic_lines = topics.stdout.splitlines()
    assert not topics.stderr and (topic_lines[0], topic_lines[-1]) == (usage, reference), topics
    for args in (("help", "guide"), ("guide", "--help")):
        help_page = run(*args)
        result(help_page, 0)
        assert not help_page.stderr and help_page.stdout.splitlines()[0] == usage, help_page
        assert "qq guide vec json" in help_page.stdout, help_page
        for form in ("qq doc --compact std/<mod>", "qq doc std/<mod>.<symbol>"):
            if form not in help_page.stdout:
                raise AssertionError((form, help_page))
    overview = run("--help")
    result(overview, 0)
    assert not overview.stderr and syntax_form.removeprefix("qq ") in overview.stdout, overview


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("SDK module hint checks require Python assertions")
    p = argparse.ArgumentParser()
    p.add_argument("--qq", type=Path, default=Path("bin/qq"))
    p.add_argument("--std", type=Path, default=Path("std"))
    args = p.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq sdk hints ") as tmp:
        check(args.qq.resolve(), args.std.resolve(), Path(tmp))
    print("SDK module hint checks passed")
