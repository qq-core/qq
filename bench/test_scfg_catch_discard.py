#!/usr/bin/env python3
"""Check when error handlers release unbound payloads and which globals they modify."""
import argparse
from pathlib import Path
import tempfile

if __package__:
    from .scfg_test_args import matching_results, parse_compilers
    from .test_scfg_drop_effects import Case, ROOT, compare
else:
    from scfg_test_args import matching_results, parse_compilers
    from test_scfg_drop_effects import Case, ROOT, compare


def catch_discard_cases():
    prefix = """mut first=0
mut second=0
struct A: n uint
A.close() uses state: first+=n
struct B: n uint
B.close() uses state: second+=n
load() uint!bad(A)|late(B)|end: fail bad(A{1})
"""
    # Unbound payloads close on entry to the matching handler. A named owner closes on exit.
    for name, body, expected in (
        ("named_inside", "_=load() catch {bad(item): *p+item.n, _: 0}", "pass"),
        ("named_exit", "_=load() catch {bad(item): item.n, _: 0}\n _=*p", "err:E130"),
        ("unbound", "_=load() catch {bad: *p, _: 0}", "err:E130"),
        ("tag_name", "_=load() catch _ as tag: *p+tag.len", "err:E130"),
        ("wildcard", "_=load() catch {end: 0, _: *p}", "err:E130"),
        ("wildcard_remainder", "_=load() catch {bad: return, _: *p}", "pass"),
        ("group_first", "_=load() catch {bad|late: *p, end: 0}", "err:E130"),
        ("group_second", "_=load() catch {bad|late: *q, end: 0}", "err:E130"),
        ("separate_arms", "_=load() catch {bad|end: *q, late: *p}", "pass"),
        ("overlap_skips_bad", "_=load() catch {bad: 0, bad|late: *p, end: 0}", "pass"),
        ("overlap_keeps_late", "_=load() catch {bad: 0, bad|late: *q, end: 0}", "err:E130"),
        ("join", "_=load() catch _: 0\n _=*p", "err:E130"),
        ("early_return", "_=load() catch {bad: return, _: 0}\n _=*p", "pass"),
        ("ignored", "_=load()\n _=*p", "err:E130"),
        ("partial", "_=load() catch end: 0\n _=*p", "err:E130"),
        ("partial_return", "_=load() catch bad: return\n _=*p", "pass"),
    ):
        code = prefix + "run() uses state:\n p=&first\n q=&second\n " + body + "\n"
        yield Case("catch_" + name, "temporal", "check", expected, code)

    # A helper can close a discarded owner without ever declaring a local of its type.
    for name, action in (
        ("ignored", "_=read()"),
        ("handler", "_=read() catch _: 0"),
        ("deferred", "defer { _=read() catch _: 0 }"),
        ("deferred_ignored", "defer { _=read() }"),
    ):
        helper = "read() uint!bad(A): fail bad(A{1})\nclean() uses state: " + action + "\n"
        for target, expected in (("first", "err:E130"), ("second", "pass")):
            code = prefix + helper + f"run() uses state:\n p=&{target}\n clean()\n _=*p\n"
            yield Case(f"catch_helper_{name}_{target}", "temporal", "check", expected, code)


def main():
    binaries, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    cases = list(catch_discard_cases())
    (ROOT / "target").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / "target") as folder:
        for case in cases:
            source = Path(folder) / (case.name + ".qq")
            source.write_text(case.code, encoding="utf-8")
            reports = [compare(compiler, case, source) for compiler in binaries]
            if not matching_results(reports):
                raise AssertionError((case.name, reports))
    print(f"SCFG discarded payloads passed for {len(cases)} {mode} cases")


if __name__ == "__main__":
    main()
