#!/usr/bin/env python3
"""Pin the written field in a rejected worker type on both compilers."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    env = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq-send-field-") as td:
        for name, source, issue in cases():
            path = Path(td) / f"{name}.qq"
            path.write_text(source, encoding="utf-8")
            line = source.count("\n")
            report = {"ok": issue is None}
            if issue:
                ty, field, leaf = issue
                message = f"'par.go_void' requires a Send type argument, got '{ty}'"
                if field:
                    message += f". Field '{field}' has type '{leaf}'."
                report["errors"] = [{"level": "error", "code": "E134", "file": path.name,
                                     "line": line, "col": 4, "msg": message}]
            for cli in (args.qqc.resolve(), args.qq.resolve()):
                result = check(cli, path, env, "--json", "--fix", "--dry-run")
                assert result.returncode == int(issue is not None) and json.loads(result.stdout) == report, (
                    cli, name, report, result)
                if issue:
                    compact = check(cli, path, env, "--compact")
                    assert compact.returncode == 1 and compact.stdout == f"{path.name}:{line}:4 E134 {message}\n", (
                        cli, name, compact)
    print("PASS worker Send field diagnostics in Stage 0 and Selfhost")


if __name__ == "__main__":
    main()
