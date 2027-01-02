#!/usr/bin/env python3
"""Pin the rejected Send field in Stage 0 and Selfhost diagnostics."""
import argparse
import json
import os
import re
import shutil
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
    input_only = mapping.replace("body str", "body uint").replace('"text"', "0")
    yield "map_input", input_only, [
        (8, 2, f"{prefix} 'Job'. Field 'request.topic' has type 'str'.")]
    yield "map_output", mapping.replace("topic str", "topic uint"), [
        (8, 2, f"{prefix} 'Reply'. Field 'body' has type 'str'.")]
    yield "map_both", mapping, [(8, 2, GENERIC)]
    mixed_map = "import std/cell\n" + mapping.replace("topic str", "topic cell.NoSync")
    yield "map_shared_input", mixed_map, [(9, 2, GENERIC)]
    yield "map_sync_input", "import std/cell\n" + input_only.replace("topic str", "topic cell.NoSync"), [(9, 2, GENERIC)]
    output = "import std/cell\n" + mapping.replace("topic str", "topic uint")
    yield "map_send_output", output.replace("body str", "body cell.NoSync").replace('"text"', "cell.NoSync{}"), []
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
    yield "spawn_results_same_line", """import std/par
struct Input: title str
struct Output: id uint, label str
one() Input: Input{"a"}
two() Output: Output{0,"b"}
submit() uses alloc sync { _=par.spawn(one) !thread:return; _=par.spawn(two) !thread:return }
""", [
        (6, 30, "'Future<Input>' requires a Send result type. Field 'title' has type 'str'."),
        (6, 63, "'Future<Output>' requires a Send result type. Field 'label' has type 'str'.")]
    # Selecting the worker can check a separate transfer, even for matching result types.
    yield "nested_spawn_results", """import std/par
struct Job: title str
make() Job: Job{"hello"}
choose<T,U>(x T,y U) U: y
submit() uses alloc sync:
 _=par.spawn(choose(
  par.spawn(make) !thread:return,make)) !thread:return
""", [
        (7, 3, "'Future<Job>' requires a Send result type. Field 'title' has type 'str'."),
        (6, 4, "'Future<Job>' requires a Send result type. Field 'title' has type 'str'."),
        (4, 1, GENERIC)]
    # A wrapper can return the rejected channel on the same line or the next.
    for layout, gap, site in (("inline", "", (6, 32)), ("wrapped", "\n  ", (7, 3))):
        yield f"nested_channel_{layout}", f"""import std/sync
struct A: title str
struct B: label str
identity<T>(x T) T: x
submit() uses alloc sync panic:
 _=sync.chan<A>(1); _=identity({gap}sync.chan<B>(1))
""", [
            (6, 4, "'Chan<A>' requires a Send element type. Field 'title' has type 'str'."),
            (*site, "'Chan<B>' requires a Send element type. Field 'label' has type 'str'."),
            (4, 1, GENERIC)]
    # A handled or propagated result still belongs to the call that produced it.
    for layout, prefix, gap, handler, site in (
            ("caught", "", "", " !thread:return", (6, 13)),
            ("propagated", "!", "\n  ", "?", (7, 3))):
        yield f"forwarded_future_{layout}", f"""import std/par
struct Job: title str
make() Job: Job{{"hello"}}
identity<T>(x T) T: x
{prefix}submit() uses alloc sync:
 _=identity({gap}par.spawn(make){handler})
""", [(*site, "'Future<Job>' requires a Send result type. Field 'title' has type 'str'."), (4, 1, GENERIC)]
    # A nested result can repeat its operand's type or convert to a different channel.
    for wrapper, result, extra in (("identity", "A", []), ("convert", "B", [(6, 4, GENERIC)])):
        yield f"wrapped_channel_{wrapper}", f"""import std/sync
struct A: title str
struct B: label str
{wrapper}(c sync.Chan<A>) sync.Chan<{result}> uses alloc sync panic: trap()
submit() uses alloc sync panic:
 _={wrapper}(
  sync.chan<A>(1))
""", [(4, 1, GENERIC), (7, 3, "'Chan<A>' requires a Send element type. Field 'title' has type 'str'."), *extra]
    # Keep an actionable field even when the function declaration has a general result diagnostic.
    for layout, gap, site in (("inline", " ", (4, 48)), ("wrapped", "\n ", (5, 2))):
        yield f"returned_spawn_{layout}", f"""import std/par
struct Job: title str
make() Job: Job{{"x"}}
wrap() par.Future<Job>!thread uses alloc sync:{gap}par.spawn(make)?
""", [(4, 1, GENERIC), (*site, "'Future<Job>' requires a Send result type. Field 'title' has type 'str'.")]
    # A primitive has no field path. A local namesake never selects the SDK result formatter.
    yield "returned_primitive", """import std/par
make() str: "x"
wrap() par.Future<str>!thread uses alloc sync: par.spawn(make)?
""", [(3, 1, GENERIC)]
    yield "returned_namesake", """import std/par
struct Job: title str
make() Job: Job{"x"}
spawn(f fn() Job) par.Future<Job>!thread uses alloc sync panic: trap()
wrap() par.Future<Job>!thread uses alloc sync panic: spawn(make)?
""", [(4, 1, GENERIC), (5, 1, GENERIC)]
    # The declaration covers the returned call. The earlier one still has its own site.
    for suffix, result in (("direct", ""), ("propagated", "?")):
        error = "!thread" if result else ""
        yield f"returned_channel_{suffix}", f"""import std/sync
struct A: title str
open() sync.Chan<A>{error} uses alloc sync panic: trap()
wrap() sync.Chan<A>{error} uses alloc sync panic {{ _=open(){result}; open(){result} }}
""", [(3, 1, GENERIC), (4, 1, GENERIC), (4, 54 if result else 47, GENERIC)]
    # A local map is an ordinary wrapper. Returning to A after conversion to B is a new result.
    yield "converted_back", """import std/sync
struct A: title str
struct B: label str
map<T>(x T) T: x
convert(c sync.Chan<A>) sync.Chan<B> uses alloc sync panic: trap()
back(c sync.Chan<B>) sync.Chan<A> uses alloc sync panic: trap()
submit() uses alloc sync panic:
 _=map(back(convert(sync.chan<A>(1))))
""", [(5, 1, GENERIC), (6, 1, GENERIC),
        (8, 21, "'Chan<A>' requires a Send element type. Field 'title' has type 'str'."),
        (8, 13, GENERIC), (8, 8, GENERIC), (4, 1, GENERIC)]
    # A conversion has its own result even when both arguments are record literals.
    yield "record_arguments", """import std/sync
struct A: title str
struct B: label str
struct Box: q *sync.Chan<A>
convert(x Box,y Box) sync.Chan<B> uses alloc sync panic: trap()
submit(q *sync.Chan<A>) uses alloc sync panic:
 _=convert(Box{q},Box{q})
""", [(5, 1, GENERIC), (6, 1, GENERIC), (7, 12, GENERIC), (7, 19, GENERIC), (7, 4, GENERIC)]
    # A record in a worker selector is separate from the argument that crosses the boundary.
    for layout, gap, site in (("inline", "", (9, 23)), ("wrapped", "\n  ", (10, 10))):
        yield f"worker_selector_{layout}", f"""import std/par
import std/sync
struct A: title str
struct Box: q *sync.Chan<A>
struct B: label str
choose<T,U>(x T,y U) U: y
work(b B): _=b
submit(q *sync.Chan<A>,b B) uses alloc sync:
 _=par.go_void({gap}choose(Box{{q}},work),b) !thread:return
""", [(8, 1, GENERIC), (*site, GENERIC),
            (9, 4, "'par.go_void' requires a Send type argument, got 'B'. Field 'label' has type 'str'."), (6, 1, GENERIC)]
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
    for method in ("send", "try_send", "send_or_return", "try_send_or_return"):
        site = channel.replace("ch.send(", f"ch.{method}(")
        yield f"channel_{method}", site, [(5, 9, detail), (6, 4, detail)]
        yield f"channel_{method}_repaired", site.replace("topic str", "topic uint"), []
    yield "cutover_signature", "import std/sync\n" + nested + """ask(q *sync.Chan<Job>, j Job) uses sync:
 _=q.try_send(j)
""", [(4, 1, GENERIC), (5, 4, detail)]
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


def check_cutover(clis, directory, env, cases):
    for name, source, issues in cases:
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


def check_renamed_transfers(clis, root, env):
    from cases.parallel_sync import CASES

    # Use a sibling SDK and equal-width names to preserve all reported paths and columns.
    callers = root / "callers"
    callers.mkdir()
    sdk = shutil.copytree(ROOT / "std", root / "std", symlinks=True)
    # Give the go argument the old result name and the map result the old input name.
    names = {"A": "R", "F": "Y", "T": "X", "R": "T"}
    for module in ("par.qq", "sync.qq"):
        path = sdk / module
        source = path.read_text(encoding="utf-8")
        path.write_text(re.sub(r"\b[AFTR]\b", lambda m: names[m[0]], source), encoding="utf-8")
    roles = {"cutover_scope_argument", "cutover_spawn_record", "cutover_scope_record", "cutover_pool_record",
             "cutover_spawn_copy", "channel_send", "channel_send_repaired",
             "map_sync_input", "map_send_output", "map_shared_input",
             "cutover_future_argument", "cutover_future_result", "lock_result", "lock_value", "lock_both"}
    cases = [case for case in cutover_cases() if case[0] in roles]
    if {name for name, *_ in cases} != roles:
        raise AssertionError("missing renamed transfer case")
    cleanup = next(c.code for c in CASES if c.name == "ownership_par_client_worker_cleanup")
    cases.append(("worker_cleanup", cleanup, [(10, 2, GENERIC), (12, 4, GENERIC)]))
    renamed = dict(env, QQ_STD=str(sdk))
    check_cutover(clis, callers, renamed, cases)
    for name, status in (("worker_cleanup", 1), ("map_sync_input", 1), ("map_send_output", 0)):
        path = callers / f"{name}.qq"
        for cli in clis:
            original = check(cli, path, env, "--json")
            result = check(cli, path, renamed, "--json")
            if (original.returncode, result.returncode) != (status, status) or json.loads(original.stdout) != json.loads(result.stdout):
                raise AssertionError((cli, name, "transfer after SDK parameter rename"))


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
        check_cutover(clis, Path(td), env, cutover_cases())
        check_renamed_transfers(clis, Path(td), env)
    print("PASS ordinary and cutover Send field diagnostics in Stage 0 and Selfhost")


if __name__ == "__main__":
    main()
