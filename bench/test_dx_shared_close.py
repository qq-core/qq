#!/usr/bin/env python3
"""Keep Stage 0 and Selfhost aligned for enum close methods."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
CASES = {
    "stateful_direct": ("""import std/par

mut g uint=0
enum Flag: On, Off
Flag.close() uses state: g+=1

main() int uses alloc state sync:
 s=par.shared(Flag.On)
 _=s.as_ref()
 0
""", 8, "'Flag' has a 'close()' method with 'uses state' and cannot run across threads (synchronize global state with atomics or a mutex)"),
    "stateful_nested": ("""import std/par

mut g uint=0
enum Flag: On, Off
Flag.close() uses state: g+=1
struct Box: flag Flag

main() int uses alloc state sync:
 s=par.shared(Box{flag=Flag.On})
 _=s.as_ref()
 0
""", 9, "'Flag' has a 'close()' method with 'uses state' and cannot run across threads (synchronize global state with atomics or a mutex)"),
    "unsync_payload": ("""import std/cell
import std/par

enum Flag: On, Off(cell.NoSync)
Flag.close(): _=0

main() int uses alloc sync:
 s=par.shared(Flag.On)
 _=s.as_ref()
 0
""", 8, "'NoSync' does not support shared reads (requires Sync) (use par.shared_lock and read via .with)"),
}
CONTROLS = {
    "stateless_direct": """import std/par

enum Flag: On, Off
Flag.close(): _=0

main() int uses alloc sync:
 s=par.shared(Flag.On)
 _=s.as_ref()
 0
""",
    "stateless_nested": """import std/par

enum Flag: On, Off
Flag.close(): _=0
struct Box: flag Flag

main() int uses alloc sync:
 s=par.shared(Box{flag=Flag.On})
 _=s.as_ref()
 0
""",
    "plain": """import std/par

enum Plain: On, Off
main() int uses alloc sync:
 s=par.shared(Plain.On)
 _=s.as_ref()
 0
""",
    "parameterized": """import std/par

enum Parameterized: On, Off
Parameterized.close(reason str): _=reason
main() int uses alloc sync:
 s=par.shared(Parameterized.On)
 _=s.as_ref()
 0
""",
    "locked": """import std/par

enum Closed: On, Off
Closed.close(): _=0
main() int uses alloc sync panic:
 s=par.shared_lock(Closed.On)
 assert(s.with<bool>(|v| *v==Closed.On))
 0
""",
}


def invoke(tool: Path, work: Path, name: str, source: str):
    path = work / (name + ".qq")
    path.write_text(source, encoding="utf-8")
    env = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1", QQ_CACHE=str(work / "cache"))
    result = subprocess.run([str(tool), "check", "--json", path.name], cwd=work, env=env,
                            capture_output=True, text=True, timeout=20)
    report = json.loads(result.stdout)
    rows = [(row["code"], row["file"], row["line"], row["col"], row["msg"])
            for row in report.get("errors", [])]
    return result, report, rows


def check(qqc: Path, qq: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="qq-shared-close-") as tmp:
        work = Path(tmp)
        for name, (source, line, msg) in CASES.items():
            expected = [("E134", name + ".qq", line, 4, msg)]
            for tool in (qqc, qq):
                result, report, rows = invoke(tool, work, name, source)
                assert result.returncode == 1 and report["ok"] is False and rows == expected, (tool, report, expected)
        for name, source in CONTROLS.items():
            for tool in (qqc, qq):
                result, report, rows = invoke(tool, work, name, source)
                assert result.returncode == 0 and report["ok"] is True and not rows, (tool, report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    check(args.qqc.resolve(), args.qq.resolve())
    print("PASS three enum-close diagnostic pairs and five Sync controls")
