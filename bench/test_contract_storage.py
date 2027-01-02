#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check caller-visible storage, close and global effects of contracts in the default checker."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile

if __package__:
    from .scfg_test_args import parse_compilers
else:
    from scfg_test_args import parse_compilers


OWNER = """struct Owner: n uint
Owner.close(): n=0
finish(p *Owner) bool:
 p.close()
 true
read(p *Owner) bool: p.n!=0
"""
SAVE = """mut saved ?*uint
save(p *uint) bool uses state:
 saved=p
 true
"""
WRITE = """mut g=0
mut h=1
bump(p *uint) bool:
 *p+=1
 true
"""


def closes():
    for label, decl, body, affected in (
        ("logical", "uint req (ok&&finish(p))", "1", "p"),
        ("explicit", "uint ens finish(p)", "return 1", "p"),
        ("guard", "uint!bad ens finish(p)", "ok else return 1\n fail bad", "p"),
        ("void", "ens finish(q)", "return", "q"),
        ("void_tail", "ens finish(q)", "_=ok", "q"),
        ("two", "uint ens read(q) ens finish(p)", "1", "p"),
        ("entry_return", "uint!bad req (if ok { return 1 } else: true) ens finish(q)", "fail bad", "q"),
        ("shadow", "uint!bad ens finish(p)", "if ok:\n  p *Owner=q\n  return 1\n fail bad", "p"),
        ("local", "uint ens finish(here)", "here=q\n if ok:\n  here *Owner=p\n  return 1\n 2", "q"),
        ("failure", "uint!bad ens finish(p)", "if ok { fail bad } else { fail bad }", ""),
        ("optional", "?uint uses panic ens finish(p)", "v ?uint=none\n _=v?\n trap()", "p"),
    ):
        call = ("_=" if decl.startswith(("uint", "?uint")) else "") + "check(p,q,ok)"
        if "!bad" in decl:
            call += " !bad: 0"
        effects = " uses panic" if "uses panic" in decl else ""
        for read in ("p", "q"):
            source = OWNER + f"""check(p,q *Owner,ok bool) {decl}:
 {body}
caller(p,q *Owner,ok bool) uint{effects}:
 {call}
 {read}.n
"""
            yield f"{label}_{read}", source, "E123" if read == affected else ""


def requirement_paths():
    # The body runs on continuing paths. A postcondition also sees an explicit success.
    for label, branch, later, body, expected in (
        ("continuing", "p=q; true", "", "p.close()", "E123"),
        ("returning", "p=q; return 1", "", "p.close()", ""),
        ("returning_read", "p=q; return 1", "ens read(p)", "p.close()", ""),
        ("returning_close", "p=q; return 1", "ens finish(p)", "", "E123"),
        ("unchecked_body", "p=q; true", "req (if flag {return 1; true} else {return 2; true})", "p.close()", ""),
    ):
        source = OWNER + f"""route(p,q *Owner,flag bool) uint req (if flag {{{branch}}} else: true) {later}:
 {body}
 0
observe(p,q *Owner,flag bool) uint:
 _=route(p,q,flag)
 q.n
"""
        yield label, source, expected


def storage():
    for phase in ("req", "ens"):
        for slot in ("p", "q"):
            source = f"""attach(dst **uint,src *uint) bool:
 *dst=src
 true
check(dst **uint,p,q *uint) uint {phase} attach(dst,{slot}): 1
caller(dst **uint,q *uint):
 x=1
 _=check(dst,&x,q)
"""
            yield f"out_{phase}_{slot}", source, "E122" if slot == "p" else ""
            source = SAVE + f"""mut other=1
check(p,q *uint) uint uses state {phase} save({slot}): 1
caller() uses state:
 x=1
 _=check(&x,&other)
"""
            yield f"save_{phase}_{slot}", source, "E122" if slot == "p" else ""
    for label, body, saved in (
        ("tail", "p", "p"),
        ("return", "return q", "q"),
        ("guard", "ok else return q\n fail bad", "q"),
        ("shadow", "if ok:\n  p *uint=q\n  return p\n fail bad", "q"),
    ):
        errors = "!bad" if "fail" in body else ""
        catch = " !bad: &other" if errors else ""
        for slot, args in (("p", "&x,&other"), ("q", "&other,&x")):
            source = SAVE + f"""mut other=1
check(p,q *uint,ok bool) *uint{errors} uses state ens save(ret):
 {body}
caller(ok bool) uses state:
 x=1
 _=check({args},ok){catch}
"""
            yield f"result_{label}_{slot}", source, "E122" if slot == saved else ""


def globals_written():
    for label, decl, body, changed in (
        ("entry", "uint uses state req bump(&g)", "1", "g"),
        ("result", "*uint uses state ens bump(ret)", "&h", "h"),
        ("shadow", "uint!bad uses state ens bump(here)",
         "here=&g\n if ok:\n  here *uint=&h\n  return 1\n fail bad", "g"),
        ("failure", "uint!bad uses state ens bump(&g)", "fail bad", ""),
    ):
        catch = " !bad: 0" if "!bad" in decl else ""
        for root in ("g", "h"):
            source = WRITE + f"""check(ok bool) {decl}:
 {body}
caller(ok bool) uint uses state:
 old=&{root}
 _=check(ok){catch}
 *old
"""
            yield f"global_{label}_{root}", source, "E130" if root == changed else ""


def scopes():
    # A control binding expires before the postcondition reads the outer alias.
    for root, sibling, header, ty, args, call, effects, op, code in (
        ("p", "q", OWNER, "Owner", "p,q *Owner,ok bool", "check(p,q,ok)", "", "finish", "E123"),
        ("g", "h", WRITE, "uint", "ok bool", "check(ok)", " uses state", "bump", "E130"),
    ):
        global_write = header == WRITE
        target, other = ("&g", "&h") if global_write else ("p", "q")
        maybe = f"maybe ?*{ty}={other}"
        for label, body in (
            ("if", f"{maybe}\n if here=maybe {{ return 1 }}\n 2"),
            ("elif", f"{maybe}\n if ok {{ return 0 }} elif here=maybe {{ return 1 }}\n 2"),
            ("while", f"{maybe}\n while here=maybe {{ return 1 }}\n 2"),
            ("iter", f"for here in [{other}] {{ return 1 }}\n 2"),
            ("match", f"v=Value.Some({other})\n match v {{ .Some(here): return 1, .Empty: return 0 }}"),
        ):
            enum = f"enum Value: Some(*{ty}), Empty\n" if label == "match" else ""
            for read in (root, sibling):
                before = f"old=&{read}\n " if global_write else ""
                use = "*old" if global_write else read + ".n"
                source = header + enum + f"""check({args}) uint{effects} ens {op}(here):
 here={target}
 {body}
caller({args}) uint{effects}:
 {before}_={call}
 {use}
"""
                yield f"scope_{label}_{read}", source, code if read == root else ""

    # A cast can produce an unnamed variant. Only the wildcard rules out success.
    for wildcard in ("", ", _: trap()"):
        for header, args, call, op, effects, before, use, code in (
            (OWNER, "s Side,p *Owner", "check(s,p)", "finish(p)", "panic", "", "p.n", "E123"),
            (WRITE, "s Side", "check(s)", "bump(&g)", "panic state", "old=&g\n ", "*old", "E130"),
        ):
            source = header + f"""enum Side: Left, Right
check({args}) uses {effects} ens {op}:
 return match s {{ .Left: trap(), .Right: trap(){wildcard} }}
caller({args}) uint uses {effects}:
 {before}{call}
 {use}
"""
            yield f"operand_{bool(wildcard)}_{code}", source, "" if wildcard else code


def main():
    binaries, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    cases = [*closes(), *requirement_paths(), *storage(), *globals_written(), *scopes()]
    with tempfile.TemporaryDirectory(prefix="contract_storage_") as work:
        path = Path(work) / "main.qq"
        for name, source, code in cases:
            path.write_text(source, encoding="utf-8")
            expected = [(code, len(source.splitlines()))] if code else []
            for binary in binaries:
                run = subprocess.run(
                    [binary, "check", "--no-cache", "--json", path.name], cwd=work,
                    timeout=60, text=True, capture_output=True,
                )
                errors = json.loads(run.stdout).get("errors", [])
                actual = [(error["code"], error["line"]) for error in errors]
                if run.returncode != int(bool(code)) or actual != expected:
                    raise AssertionError((name, binary, expected, errors, run.stderr))
    print(f"Contract storage passed {len(cases)} cases ({mode})")


if __name__ == "__main__":
    main()
