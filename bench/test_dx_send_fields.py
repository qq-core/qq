#!/usr/bin/env python3
"""Pin the rejected Send field in Stage 0 and Selfhost diagnostics."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
GENERIC = "non-Send value transferred across thread boundary"
RESULT = """import std/par
struct Topic: title str
struct Payload: topic Topic
make(n uint) Payload: Payload{Topic{"hello"}}
main() uses alloc sync:
 _=par.go(make,0) !thread:return
"""
RESULT_MESSAGE = "'Future<Payload>' requires a Send result type. Field 'topic.title' has type 'str'."
VEC_PAYLOAD = """import std/map
import std/par
import std/vec
struct Tenant: buckets map.Map<uint,uint>
struct Ledger: tenants Vec<Tenant>
share(value Ledger) uses alloc sync:
 use handle=par.shared_lock(value)
 _=handle.strong_count()
"""


def worker_message(ty, field, leaf):
    message = f"'par.go_void' requires a Send type argument, got '{ty}'"
    return message + f". Field '{field}' has type '{leaf}'." if field else message


def worker(ty, declarations="", imports="", effects=""):
    return (f"import std/par\n{imports}{declarations}"
            f"work(j {ty}){effects}: _=j\n"
            f"submit(j {ty}) uses alloc sync:\n"
            " _=par.go_void(work,j) !thread: return\n")


def cases():
    yield "nested", worker("Job<str>", "struct Request<T>: topic T\n"
                           "struct Job<T>: id uint, request Request<T>, remaining str\n"), (
        "Job<str>", "request.topic", "str")
    yield "recursive", worker("Node", "struct Node: next ?box.Box<Node>, title str\n",
                              "import std/box\n", " uses alloc"), ("Node", "title", "str")
    vec = "struct Request: topic str\nstruct Job: requests Vec<Vec<Request>>\n"
    yield "vector_nested", worker("Job", vec, "import std/vec\n", " uses alloc"), (
        "Job", "requests[][].topic", "str")
    pointer = vec.replace("requests Vec<Vec<Request>>", "requests const *Vec<Request>")
    yield "vector_pointer", worker("Job", pointer, "import std/vec\n"), (
        "Job", "requests", "const *Vec<Request>")
    yield "pointer", worker("Job", "struct Request: topic str\nstruct Job: request const *Request\n"), (
        "Job", "request", "const *Request")
    yield "optional", worker("Job", "struct Job: title ?str\n"), ("Job", "title", "?str")
    yield "sdk", """import std/par
import std/window
struct View: surface window.Window
struct Frame: view View
work(f Frame) uses io alloc state: _=f.view.surface.width()
submit(f Frame) uses io alloc sync state:
 _=par.go_void(work,f) !thread: return
""", ("Frame", "view.surface", "Window")
    yield "borrowed", worker("str"), ("str", "", "")
    yield "owning", worker("Job", "struct Request: topic str.Buf\nstruct Job: request Request\n",
                           "import std/str\n", " uses alloc"), None


def check(cli, path, env, *flags):
    return subprocess.run([cli, "check", "--no-cache", *flags, path.name], cwd=path.parent,
                          env=env, capture_output=True, text=True, timeout=20)


def boundary_cases():
    yield "future_result", RESULT, (6, 4, RESULT_MESSAGE)
    for call, handle in (("shared_lock", "SharedLock"), ("shared", "Shared")):
        message = (f"'{handle}<Ledger>' requires a Send element type. "
                   "Field 'tenants[].buckets' has type 'Map<uint, uint>'.")
        yield call, VEC_PAYLOAD.replace("par.shared_lock(", f"par.{call}("), (7, 13, message)
    yield "vector_send", VEC_PAYLOAD.replace("std/map", "std/str").replace("map.Map<uint,uint>", "str.Buf"), None


def cutover_cases():
    for name, source, issue in boundary_cases():
        yield f"cutover_{name}", source, issue
    for name, source, issue in cases():
        if name in ("nested", "vector_nested", "borrowed"):
            message = worker_message(*issue) if name != "borrowed" else GENERIC
            yield f"cutover_{name}", source, (source.count("\n"), 4, message)
    nested = "struct Request: topic str\nstruct Job: id uint, request Request\n"
    yield "cutover_channel", "import std/sync\n" + nested + """start() uses alloc sync panic:
 use ch=sync.chan<Job>(1)
 _=&ch
""", (5, 9, "'Chan<Job>' requires a Send element type. Field 'request.topic' has type 'str'.")
    yield "cutover_same_line", """import std/par
struct Input: topic str
struct Output: label str
consume_input(p Input): _=p
consume_output(p Output): _=p
submit(a Input,b Output) uses alloc sync { _=par.go_void(consume_input,a)!thread:return; _=par.go_void(consume_output,b)!thread:return }
""", (6, 46, worker_message("Input", "topic", "str"))
    yield "cutover_mixed", """import std/par
mut count uint=0
struct Input: topic str
struct Output: n uint
Output.close() uses state: count+=n
work(input Input) Output: Output{n=input.topic.len}
submit(input Input) uses alloc state sync:
 _=par.go(work,input) !thread: return
""", (8, 4, GENERIC)
    yield "cutover_scope_argument", "import std/par as threads\n" + nested + """work(j Job): _=j
submit(p *threads.Scope,j Job) uses alloc sync:
 p.go(work,j) !thread: return
""", (6, 2, "'par.Scope.go' requires a Send argument, got 'Job'. Field 'request.topic' has type 'str'.")
    yield "cutover_scope_scalar", """import std/par
work(s str): _=s
submit(p *par.Scope,s str) uses alloc sync:
 p.go(work,s) !thread: return
""", (4, 2, GENERIC)
    yield "cutover_scope_namesake", nested + """struct Scope: n uint
Scope.go<T>(f fn(T),job T):
 _=self.n
 f(job)
work(j Job): _=j
submit(p *Scope,j Job): p.go(work,j)
""", None
    yield "cutover_future_copy", RESULT.replace("title str", "title uint").replace('Topic{"hello"}', "Topic{0}"), None
    yield "cutover_cleanup", """import std/par
mut count uint=0
struct Job: n uint
Job.close() uses state: count+=n
work(j Job) uses state: _=&j
submit(j Job) uses alloc state sync:
 _=par.go_void(work,j) !thread: return
""", (7, 4, GENERIC)
    yield "cutover_reference", "import std/sync\n" + nested + """ref() uses alloc sync:
 g=sync.chan<Job>
 _=g
""", (5, 4, GENERIC)
    yield "cutover_signature", "import std/sync\n" + nested + """ask(q *sync.Chan<Job>, j Job) uses sync:
 _=q.try_send(j)
""", (4, 1, GENERIC)
    yield "cutover_owning", """import std/par
import std/str
struct Request: topic str.Buf
struct Job: request Request
work(j Job) uses alloc: _=j.request.topic.len
main() uint uses alloc sync:
 j=Job{Request{str.buf_from("hello")}}
 th=par.go_void(work,j) !thread: return 1
 _=th.join()
 0
""", None
    yield "cutover_namesake", nested + "go_void<T>(x T): _=x\nsubmit(job Job): go_void(job)\n", None


def check_cutover(clis, directory, env):
    for name, source, issue in cutover_cases():
        path = directory / f"{name}.qq"
        path.write_text(source, encoding="utf-8")
        expected = []
        if issue:
            line, col, message = issue
            location = {"file": path.name, "line": line, "col": col}
            expected.append({"level": "error", "code": "E134", **location, "msg": message,
                             "mutation": location, "binding": location})
        reports = []
        for cli in clis:
            result = check(cli, path, env, "--safety-cfg-cutover", "--json", "--fix", "--dry-run")
            report = json.loads(result.stdout)
            local = [error for error in report.get("errors", []) if error["file"] == path.name]
            if result.returncode != int(issue is not None) or local != expected:
                raise AssertionError((cli, name, expected, result.returncode, local, result.stderr))
            coverage = report["safety_cfg_cutover"]
            if report["ok"] != (issue is None) or not coverage["complete"] or coverage["legacy_safety_runs"] != 0:
                raise AssertionError((name, report))
            keys = {"ok", "errors", "safety_cfg_cutover"} if issue else {"ok", "safety_cfg_cutover"}
            if report.keys() != keys:
                raise AssertionError((name, report))
            reports.append(report)
        if reports[0] != reports[1]:
            raise AssertionError((name, reports))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    env = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    clis = (args.qqc.resolve(), args.qq.resolve())
    with tempfile.TemporaryDirectory(prefix="qq-send-field-") as td:
        for name, source, issue in cases():
            path = Path(td) / f"{name}.qq"
            path.write_text(source, encoding="utf-8")
            line = source.count("\n")
            report = {"ok": issue is None}
            if issue:
                message = worker_message(*issue)
                report["errors"] = [{"level": "error", "code": "E134", "file": path.name,
                                     "line": line, "col": 4, "msg": message}]
            for cli in clis:
                result = check(cli, path, env, "--json", "--fix", "--dry-run")
                assert result.returncode == int(issue is not None) and json.loads(result.stdout) == report, (
                    cli, name, report, result)
                if issue:
                    compact = check(cli, path, env, "--compact")
                    assert compact.returncode == 1 and compact.stdout == f"{path.name}:{line}:4 E134 {message}\n", (
                        cli, name, compact)
        for name, source, issue in boundary_cases():
            path = Path(td) / f"{name}.qq"
            path.write_text(source, encoding="utf-8")
            report = {"ok": issue is None}
            if issue:
                line, col, message = issue
                report["errors"] = [{"level": "error", "code": "E134", "file": path.name,
                                     "line": line, "col": col, "msg": message}]
            for cli in clis:
                result = check(cli, path, env, "--json")
                assert result.returncode == int(issue is not None) and json.loads(result.stdout) == report, result
                if issue:
                    compact = check(cli, path, env, "--compact")
                    assert compact.returncode == 1 and compact.stdout == f"{path.name}:{line}:{col} E134 {message}\n", compact
        check_cutover(clis, Path(td), env)
    print("PASS ordinary and cutover Send field diagnostics in Stage 0 and Selfhost")


if __name__ == "__main__":
    main()
