"""Share the query session and subprocess transport between fixtures."""
import json
import os
import select
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


@contextmanager
def stdio_process(argv, *, env, cwd=None, expected_stderr=b""):
    with tempfile.TemporaryFile() as err, subprocess.Popen(
        argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err
    ) as proc:
        try:
            yield proc
            proc.stdin.close()
            status = proc.wait(timeout=10)
            err.seek(0)
            stderr = err.read(500)
            if status or stderr != expected_stderr:
                raise AssertionError((argv, status, stderr))
            trailing = proc.stdout.read(500)
            if trailing:
                raise AssertionError((argv, trailing))
        finally:
            if proc.poll() is None:
                proc.kill()


@contextmanager
def session(qq, cwd, *entries, std=ROOT / "std", expected_stderr=b"", raw=False):
    env = dict(os.environ, QQ_STD=str(std))
    with stdio_process([qq, "serve", *entries], cwd=cwd, env=env, expected_stderr=expected_stderr) as proc:
        def request(cmd, fresh=False):
            # An argv tuple preserves spaces within a specialization such as id<(uint, bool)>.
            line = cmd if isinstance(cmd, str) else " ".join(cmd)
            if fresh and raw:
                cold = subprocess.run([qq, "serve", *entries], cwd=cwd, env=env, input=(line + "\n").encode(),
                                      capture_output=True, timeout=15)
                require(cold.returncode == 0 and cold.stderr == expected_stderr, (line, cold.stderr[:400]))
                return cold.stdout
            if fresh:
                rows = line.startswith(("impact ", "refs ", "find "))
                structured = line in ("c", "safety", "cost") or line.startswith(("ownership ", "cost ")) or rows
                args = cmd.split() if isinstance(cmd, str) else list(cmd)
                if structured:
                    args.append("--json")
                roots = () if line.startswith("find ") else entries
                one = subprocess.run([qq, *args, *roots], cwd=cwd, env=env, capture_output=True, timeout=15)
                assert one.stderr == expected_stderr, (line, one.stderr[:500])
                if structured:
                    result = json.loads(one.stdout)
                    if rows and one.returncode == 0:
                        return {"ok": True, "out": result}
                    assert result["ok"] == (one.returncode == 0)
                    return result
                assert one.returncode == 0, (line, one.stdout[:500])
                return {"ok": True, "out": one.stdout.decode()}
            proc.stdin.write((line + "\n").encode())
            proc.stdin.flush()
            require(select.select([proc.stdout], [], [], 15)[0], ("timeout", line))
            reply = proc.stdout.readline()
            if not reply:
                raise AssertionError((line, proc.poll()))
            return reply if raw else json.loads(reply)

        yield request


def same(query, *requests, expected=None):
    # Keep one fresh answer per command. Share it only for an exact repeat of the same inputs.
    if expected is None:
        expected = {}
    for cmd in requests:
        live = query(cmd)
        if cmd not in expected:
            expected[cmd] = query(cmd, True)
        cold = expected[cmd]
        assert live == cold, (cmd, str(live)[:400], str(cold)[:400])
    return live
