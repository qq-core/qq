"""Shared handle views keep their owner field through backing-preserving calls."""
from . import Case


def _check(name, code, expected="pass", allow_extra=()):
    return Case("shared_field_" + name, "temporal", "check", expected, code,
                allow_extra=allow_extra, selfhost_strict=True)


_CHANNELS = """import std/par
import std/sync

struct Job:
 left par.Shared<sync.Chan<uint>>
 right par.Shared<sync.Chan<uint>>

"""


def _channel(name, body, expected="pass", *, params="", allow_extra=()):
    code = _CHANNELS + f"task(job Job{params}) uint uses alloc sync:\n"
    code += " view=job.left.as_ref()\n " + body
    return _check(name, code + "\n return view.len_approx()\n", expected, allow_extra)


def _join(origin, update, name, expected="err:E130", *, params=", choose bool"):
    return _channel(name, f"recv={origin}\n if choose: recv={update}\n _=recv.try_recv()",
                    expected, params=params)


CASES = [
    _check("channel_receive", """import std/par
import std/sync

struct Job:
 value par.Shared<uint>
 channel par.Shared<sync.Chan<uint>>

task(job Job) uint uses alloc sync:
 view=job.value.as_ref()
 recv=job.channel.as_ref()
 _=recv.try_recv()
 return *view
"""),
    _check("stream_write", """import std/net
import std/par

struct Job:
 state par.Shared<uint>
 stream net.TcpStream

task(job Job) uint uses alloc io net sync:
 view=job.state.as_ref()
 job.stream.write_str("PONG\\n") !_: return 0
 return *view
"""),
    _channel("copy", "source=job.right.as_ref()\n recv=source\n _=recv.try_recv()"),
    _channel("same_handle", "recv=job.left.as_ref()\n _=recv.try_recv()", "err:E130"),
    _channel("close", "job.left.close()", "err:E130", allow_extra=("E123",)),
    _channel("move", "copy=job\n _=copy", "err:E130"),
    _join("job.right.as_ref()", "job.right.as_ref()", "join_same", "pass"),
    _join("job.right.as_ref()", "job.left.as_ref()", "join_different"),
    _join("job.right.as_ref()", "other", "join_unknown",
          params=", choose bool, other const *sync.Chan<uint>"),
    _join("other", "job.right.as_ref()", "join_unknown_first",
          params=", choose bool, other const *sync.Chan<uint>"),
    _check("backing_growth", """import std/par
import std/vec

struct Job:
 share par.Shared<uint>
 data vec.Vec<uint>

task(job Job) uint uses alloc sync:
 view=job.share.as_ref()
 job.data.push(9)
 return *view
""", "err:E130"),
]
