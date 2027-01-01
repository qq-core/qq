"""A live Shared view pins its own field across calls on sibling storage."""
import argparse
from pathlib import Path
import tempfile

from test_ptr_field_borrow import ROOT, run_check


def worker(bound):
    receiver = "q" if bound else "job.queue.as_ref()"
    bind = "q = job.queue.as_ref()\n " if bound else ""
    args = "state, &job.waker" if bound else "w=&job.waker, state=state"
    return f"""import std/net
import std/par
import std/sync

struct Job:
 state par.Shared<sync.Atomic>
 queue par.Shared<sync.Chan<int>>
 waker net.PollWaker

notify(state const *sync.Atomic, w *net.PollWaker) int uses io net sync:
 _ = w.wake()
 state.load() as int

work(job Job) int uses alloc io net sync:
 state = job.state.as_ref()
 total int = 0
 {bind}while value = {receiver}.recv():
  total += value + notify({args})
 total + (state.load() as int)
"""


def cases():
    yield "worker", worker(False), []
    yield "bound", worker(True), []
    channels = """import std/par
import std/sync

struct Pair:
 a,b par.Shared<sync.Chan<uint>>

read(job Pair) uint uses alloc sync:
 view = job.a.as_ref()
"""
    for name, update, codes in (
        ("inline", "_ = job.b.as_ref().recv()", []),
        ("same", "_ = job.a.as_ref().recv()", ["E130"]),
        ("other", "job.b = par.shared(sync.chan<uint>(1))", []),
        ("replace", "job.a = par.shared(sync.chan<uint>(1))", ["E130"]),
    ):
        yield name, channels + f" {update}\n view.len_approx()\n", codes
    yield "nested_handle", """import std/par

struct State: n int
struct Holder: saved par.Shared<State>
struct Pair:
 a par.Shared<State>
 b Holder

read(p const *State, h *Holder) int: p.n + h.saved.as_ref().n
inspect_pair(x Pair) int uses alloc sync:
 p = x.a.as_ref()
 read(p, &x.b)
""", ["E132"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="shared_fields_") as directory:
        for name, source, expected in cases():
            path = Path(directory) / f"{name}.qq"
            path.write_text(source)
            result = run_check(args.qq.resolve(), ROOT / "std", path)
            if result != (int(bool(expected)), expected):
                raise SystemExit(f"{name} expected {expected}, got {result}")


if __name__ == "__main__":
    main()
