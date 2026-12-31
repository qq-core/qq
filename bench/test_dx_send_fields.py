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
    batch = "struct Request: topic str\nstruct Job<T>: ids uint[2], requests Vec<T[2]>[3], fallback str\n"
    yield "array_nested", worker("Job<Request>", batch, "import std/vec\n", " uses alloc"), (
        "Job<Request>", "requests[][][].topic", "str")
    yield "array_optional", worker("Job<?Request>", batch, "import std/vec\n", " uses alloc"), (
        "Job<?Request>", "requests[][][]", "?Request")
    borrowed = "struct Request: topic str\nstruct Job: requests []Request, fallback str\n"
    yield "array_view", worker("Job", borrowed), ("Job", "requests", "[]Request")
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
    spawn = RESULT.replace("par.go(make,0)", "par.spawn(task=move || { make(0) })")
    yield "spawn_result", spawn, (6, 4, RESULT_MESSAGE)
    for call, handle in (("shared_lock", "SharedLock"), ("shared", "Shared")):
        message = (f"'{handle}<Ledger>' requires a Send element type. "
                   "Field 'tenants[].buckets' has type 'Map<uint, uint>'.")
        yield call, VEC_PAYLOAD.replace("par.shared_lock(", f"par.{call}("), (7, 13, message)
    yield "vector_send", VEC_PAYLOAD.replace("std/map", "std/str").replace("map.Map<uint,uint>", "str.Buf"), None


def capture_cases():
    job = """import std/par as tasks
import std/os
struct Ticket: raw uint, bound os.ThreadBound
struct Job<T>: id uint, tickets T[2]
"""
    detail = "requires a Send closure, capture 'job' has type 'Job<Ticket>'. Field 'tickets[].bound' has type 'ThreadBound'."
    launch = job + """submit(job Job<Ticket>) uses alloc sync:
 _=tasks.spawn(move || { job.id }) !thread: return
"""
    yield "spawn_record", launch, (6, 4, f"'par.spawn' {detail}")
    scope = job + """submit(scope *tasks.Scope,job Job<Ticket>) uses alloc sync:
 task=move || { _=job.id }
 scope.spawn(task) !thread: return
"""
    yield "scope_record", scope, (7, 2, f"'par.Scope.spawn' {detail}")
    pool = job.replace("import std/os", "import std/os\nimport std/sync") + """submit(p const *sync.Pool,seed uint,job Job<Ticket>) uses alloc sync:
 _=tasks.pool_spawn(task=move || { _=seed+job.id },p=p)
"""
    yield "pool_record", pool, (7, 4, f"'par.pool_spawn' {detail}")
    yield "spawn_copy", launch.replace("Job<Ticket>", "Job<uint>"), None


def ordinary_cases():
    for name, source, issue in cases():
        if issue:
            issue = source.count("\n"), 4, worker_message(*issue)
        yield name, source, issue, ("--fix", "--dry-run")
    for name, source, issue in (*boundary_cases(), *capture_cases()):
        yield name, source, issue, ()


def cutover_cases():
    for name, source, issue in (*boundary_cases(), *capture_cases()):
        yield f"cutover_{name}", source, [issue] if issue else []
    # One deferred call can be checked at more than one exit.
    yield "deferred_spawn_result", """import std/par
struct Job: title str
make() Job: Job{"hello"}
submit(early bool) uses alloc sync panic:
 defer { _=par.spawn(make) !thread { trap() } }
 if early: return
""", [(5, 12, "'Future<Job>' requires a Send result type. Field 'title' has type 'str'.")]
    for name, source, issue in cases():
        if name in ("nested", "vector_nested", "borrowed") or name.startswith("array_"):
            message = worker_message(*issue) if name != "borrowed" else GENERIC
            yield f"cutover_{name}", source, [(source.count("\n"), 4, message)]
    nested = "struct Request: topic str\nstruct Job: id uint, request Request\n"
    pool = "import std/par as tasks\nimport std/sync\n" + nested
    for name, callback, call, col in (
        ("pool_submit", "work(j Job): _=j.id", "_=tasks.pool_submit(p,work,j)", 4),
        ("for_each", "work(a,b uint,j const *Job): _=j.id", "tasks.for_each(p,10,j,work)", 2),
        ("reduce", "work(a,b uint,j const *Job) uint: j.id\ncomb(a,b uint) uint: a+b",
         "_=tasks.reduce(p,10,j,work,comb,0)", 4),
    ):
        source = pool + callback + "\nsubmit(p const *sync.Pool,j Job) uses alloc sync:\n " + call + "\n"
        message = f"'par.{name}' requires a Send type argument, got 'Job'. Field 'request.topic' has type 'str'."
        yield name, source, [(source.count("\n"), col, message)]
    join = pool + """get(j Job) uint: j.id
keep(n uint) uint: n
submit(p const *sync.Pool,j Job) uses alloc sync:
 _=tasks.join(p,get,j,keep,0)
"""
    field = "requires a Send type argument, got 'Job'. Field 'request.topic' has type 'str'."
    lock = pool + """submit(j Job) uses alloc sync:
 use v=tasks.shared_lock(1)
 _=v.with(|p|j)
"""
    yield "lock_result", lock, [(7, 4, f"'par.with' {field}")]
    value = lock.replace("shared_lock(1)", "shared_lock(j)").replace("with(", "with_mut(")
    first = (6, 8, "'SharedLock<Job>' requires a Send element type. Field 'request.topic' has type 'str'.")
    yield "lock_both", value, [first, (7, 4, GENERIC)]
    yield "lock_value", value.replace("|p|j", "|p|p.id"), [first, (7, 4, f"'par.with_mut' {field}")]
    yield "join_input", join, [(8, 4, f"'par.join' {field}")]
    yield "join_both", join.replace("keep,0", "get,j"), [(8, 4, GENERIC)]
    yield "join_result", pool + """keep(n uint) uint: n
make(n uint) Job: Job{n,Request{"text"}}
submit(p const *sync.Pool,x *uint,y *Job) uses alloc sync:
 tasks.join2(r2=y,f2=make,a2=1,p=p,r1=x,f1=keep,a1=0)
""", [(8, 2, f"'par.join2' {field}")]
    for call, handle in (("locked(j)", "Locked"), ("oneshot<Job>()", "OneShot")):
        source = "import std/par\n" + nested + f"submit(j Job) uses alloc sync:\n use h=par.{call}\n _=&h\n"
        message = f"'{handle}<Job>' requires a Send element type. Field 'request.topic' has type 'str'."
        yield handle, source, [(5, 8, message)]
    yield "cutover_future_argument", "import std/par\n" + nested + """work(j Job) uint: j.id
submit(j Job) uses alloc sync:
 _=par.go(work,j) !thread: return
""", [(6, 4, "'par.go' requires a Send type argument, got 'Job'. Field 'request.topic' has type 'str'.")]
    mapping = "import std/par\nimport std/sync\n" + nested + """struct Reply: body str
work(j Job) Reply: Reply{body="text"}
submit(p const *sync.Pool, src const []Job, dst []Reply) uses sync:
 par.map(p,src,dst,work)
"""
    prefix = "'par.map' requires a Send type argument, got"
    yield "map_input", mapping.replace("body str", "body uint").replace('"text"', "0"), [
        (8, 2, f"{prefix} 'Job'. Field 'request.topic' has type 'str'.")]
    yield "map_output", mapping.replace("topic str", "topic uint"), [
        (8, 2, f"{prefix} 'Reply'. Field 'body' has type 'str'.")]
    yield "map_both", mapping, [(8, 2, GENERIC)]
    mixed_map = "import std/cell\n" + mapping.replace("topic str", "topic cell.NoSync")
    yield "map_shared_input", mixed_map, [(9, 2, GENERIC)]
    yield "cutover_channel", "import std/sync\n" + nested + """start() uses alloc sync panic:
 use ch=sync.chan<Job>(1)
 _=&ch
""", [(5, 9, "'Chan<Job>' requires a Send element type. Field 'request.topic' has type 'str'.")]
    yield "cutover_same_line", """import std/par
struct Input: topic str
struct Output: label str
consume_input(p Input): _=p
consume_output(p Output): _=p
submit(a Input,b Output) uses alloc sync { _=par.go_void(consume_input,a)!thread:return; _=par.go_void(consume_output,b)!thread:return }
""", [(6, 46, worker_message("Input", "topic", "str")), (6, 92, worker_message("Output", "label", "str"))]
    # Cleanup can fail the transfer independently of a borrowed field in the other type.
    mixed = """import std/par
mut count uint=0
struct Packet: topic str
struct Tally: n uint
Tally.close() uses state: count+=n
"""
    yield "cutover_mixed", mixed + """work(input Packet) Tally: Tally{n=input.topic.len}
submit(input Packet) uses alloc state sync:
 _=par.go(work,input) !thread: return
""", [(8, 4, GENERIC)]
    yield "cutover_mixed_argument", mixed + """submit(input Tally,f fn(Tally) Packet) uses alloc state sync:
 _=par.go(f,input) !thread: return
""", [(7, 4, GENERIC)]
    yield "cutover_scope_argument", "import std/par as threads\n" + nested + """work(j Job): _=j
submit(p *threads.Scope,j Job) uses alloc sync:
 p.go(work,j) !thread: return
""", [(6, 2, "'par.Scope.go' requires a Send argument, got 'Job'. Field 'request.topic' has type 'str'.")]
    # A failed Future result can share the call site with a rejected capture.
    yield "cutover_spawn_both", """import std/par
import std/os
struct Job: id uint, bound os.ThreadBound
struct Packet: id uint, title str
submit(job Job) uses alloc sync:
 _=par.spawn(move || { Packet{job.id,"name"} }) !thread: return
""", [(6, 4, GENERIC)]
    yield "cutover_scope_scalar", """import std/par
work(s str): _=s
submit(p *par.Scope,s str) uses alloc sync:
 p.go(work,s) !thread: return
""", [(4, 2, GENERIC)]
    yield "cutover_scope_namesake", nested + """struct Scope: n uint
Scope.go<T>(f fn(T),job T):
 _=self.n
 f(job)
work(j Job): _=j
submit(p *Scope,j Job): p.go(work,j)
""", []
    copy = RESULT.replace("title str", "title uint").replace('Topic{"hello"}', "Topic{0}")
    yield "cutover_future_copy", copy, []
    yield "cutover_cleanup", """import std/par
mut count uint=0
struct Job: n uint
Job.close() uses state: count+=n
work(j Job) uses state: _=&j
submit(j Job) uses alloc state sync:
 _=par.go_void(work,j) !thread: return
""", [(7, 4, GENERIC)]
    yield "cutover_reference", "import std/sync\n" + nested + """ref() uses alloc sync:
 g=sync.chan<Job>
 _=g
""", [(5, 4, GENERIC)]
    channel = "import std/sync as pipes\n" + nested + """submit(j Job) uses alloc sync:
 use ch=pipes.chan<Job>(1)
 _=ch.send(val=j)
"""
    detail = "'Chan<Job>' requires a Send element type. Field 'request.topic' has type 'str'."
    yield "channel_send", channel, [(5, 9, detail), (6, 4, detail)]
    yield "channel_repaired", channel.replace("topic str", "topic uint"), []
    yield "cutover_signature", "import std/sync\n" + nested + """ask(q *sync.Chan<Job>, j Job) uses sync:
 _=q.try_send(j)
""", [(4, 1, GENERIC)]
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
""", []
    yield "cutover_namesake", nested + "go_void<T>(x T): _=x\nsubmit(job Job): go_void(job)\n", []


def check_cutover(clis, directory, env):
    for name, source, issues in cutover_cases():
        path = directory / f"{name}.qq"
        path.write_text(source, encoding="utf-8")
        expected = []
        for line, col, message in issues:
            location = {"file": path.name, "line": line, "col": col}
            expected.append({"level": "error", "code": "E134", **location, "msg": message,
                             "mutation": location, "binding": location})
        reports = []
        for cli in clis:
            result = check(cli, path, env, "--safety-cfg-cutover", "--json", "--fix", "--dry-run")
            report = json.loads(result.stdout)
            local = [error for error in report.get("errors", []) if error["file"] == path.name]
            if result.returncode != int(bool(issues)) or local != expected:
                raise AssertionError((cli, name, expected, result.returncode, local, result.stderr))
            coverage = report["safety_cfg_cutover"]
            if report["ok"] != (not issues) or not coverage["complete"] or coverage["legacy_safety_runs"] != 0:
                raise AssertionError((name, report))
            keys = {"ok", "errors", "safety_cfg_cutover"} if issues else {"ok", "safety_cfg_cutover"}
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
        for name, source, issue, flags in ordinary_cases():
            path = Path(td) / f"{name}.qq"
            path.write_text(source, encoding="utf-8")
            report = {"ok": issue is None}
            if issue:
                line, col, message = issue
                report["errors"] = [{"level": "error", "code": "E134", "file": path.name,
                                     "line": line, "col": col, "msg": message}]
            for cli in clis:
                result = check(cli, path, env, "--json", *flags)
                if result.returncode != int(issue is not None) or json.loads(result.stdout) != report:
                    raise AssertionError((cli, name, report, result))
                if issue:
                    compact = check(cli, path, env, "--compact")
                    if compact.returncode != 1 or compact.stdout != f"{path.name}:{line}:{col} E134 {message}\n":
                        raise AssertionError((cli, name, compact))
        check_cutover(clis, Path(td), env)
    print("PASS ordinary and cutover Send field diagnostics in Stage 0 and Selfhost")


if __name__ == "__main__":
    main()
