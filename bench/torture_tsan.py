#!/usr/bin/env python3
"""ThreadSanitizer (TSan) Concurrency Race & ABA Stress Gate for `qq` (`bench/torture_tsan.py`).

Compiles focused concurrency, memory-ordering, and ABA stress programs emitted
via BOTH Selfhost (`./bin/qq`) and Stage 0 (`./target/release/qqc`) C11 backends
under Clang ThreadSanitizer:

  clang -std=c11 -O1 -gline-tables-only -fno-omit-frame-pointer -fno-strict-aliasing \
        -ffp-contract=off -fsanitize=thread -fno-sanitize-recover=all -pthread \
        <src.c> -lm -o <bin>

Runs with:
  TSAN_OPTIONS=halt_on_error=1:second_deadlock_stack=1:exitcode=66

Usage:
  QQ_STD=std python3 -B bench/torture_tsan.py [-v] [--compiler both|selfhost|stage0] \
      [--filter SUBSTR] [--timeout 30] [--keep-repros [DIR]]
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import nullcontext
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

if __package__:
    from .tsan_cases import SYNC_CASES, TsanCase
    from .tsan_lifecycle import LIFECYCLE_CASES
    from .tsan_parallel import PARALLEL_CASES
else:
    from tsan_cases import SYNC_CASES, TsanCase
    from tsan_lifecycle import LIFECYCLE_CASES
    from tsan_parallel import PARALLEL_CASES

ROOT = Path(__file__).resolve().parent.parent
STD_DIR = ROOT / "std"
CLANG_BIN = os.environ.get("CC") or shutil.which("clang") or "/usr/bin/clang"

CLANG_TSAN_FLAGS = [
    "-std=c11",
    "-O1",
    "-gline-tables-only",
    "-fno-omit-frame-pointer",
    "-fno-strict-aliasing",
    "-ffp-contract=off",
    "-fsanitize=thread",
    "-fno-sanitize-recover=all",
    "-pthread",
]

TSAN_OPTIONS = "halt_on_error=1:second_deadlock_stack=1:exitcode=66"


@dataclass
class RunResult:
    case_name: str
    compiler: str
    status: str  # PASS | EMIT_ERR | CLANG_ERR | TSAN_RACE | TSAN_LOCK_ORDER | TSAN_ERR | SELFTEST_MISS | TIMEOUT | CRASH | WRONG_OUT
    elapsed_s: float = 0.0
    warnings: int = 0
    detail: str = ""
    full_log: str = ""
    repro_qq: str = ""
    repro_c: str = ""


CASES = [*SYNC_CASES, *PARALLEL_CASES, *LIFECYCLE_CASES]


def _base_env() -> Dict[str, str]:
    env = os.environ.copy()
    env.setdefault("QQ_STD", str(STD_DIR))
    env["TSAN_OPTIONS"] = TSAN_OPTIONS
    env["DEBUGINFOD_URLS"] = ""
    return env


def _run_cmd(
    cmd: Sequence[str],
    timeout_s: float,
    cwd: str,
    env: Dict[str, str],
) -> Tuple[int, str, str, bool]:
    proc = subprocess.Popen(
        list(cmd),
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        out, err = proc.communicate(timeout=timeout_s)
        return proc.returncode, out, err, False
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            out, err = proc.communicate(timeout=2.0)
        except Exception:
            out, err = "", ""
        return -9, out, err, True


def _count_clang_warnings(stderr: str) -> int:
    return sum(1 for ln in stderr.splitlines() if ": warning:" in ln)


def _classify_tsan(out: str, err: str) -> Optional[str]:
    blob = f"{err}\n{out}"
    if "ThreadSanitizer: data race" in blob:
        return "TSAN_RACE"
    if "ThreadSanitizer: lock-order-inversion" in blob:
        return "TSAN_LOCK_ORDER"
    if "ThreadSanitizer:" in blob or "SUMMARY: ThreadSanitizer" in blob:
        return "TSAN_ERR"
    return None


def _first_meaningful_line(err: str, out: str) -> str:
    for blob in (err, out):
        for ln in blob.splitlines():
            s = ln.strip()
            if not s or s.startswith("==="):
                continue
            if (
                "ThreadSanitizer:" in s
                or "SUMMARY:" in s
                or "ERROR:" in s
                or "error:" in s
                or "BUG:" in s
            ):
                return s[:220]
    for blob in (err, out):
        for ln in blob.splitlines():
            s = ln.strip()
            if s:
                return s[:220]
    return ""


def _save_repro(
    keep_dir: Optional[Path],
    case_name: str,
    compiler: str,
    src_qq: Path,
    src_c: Optional[Path],
    log_text: str,
) -> Tuple[str, str]:
    if keep_dir is None:
        return "", ""
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", f"{case_name}_{compiler}")
    out_dir = keep_dir / safe
    out_dir.mkdir(parents=True, exist_ok=True)
    qq_dst = out_dir / "repro.qq"
    shutil.copy2(src_qq, qq_dst)
    c_dst = ""
    if src_c is not None and src_c.is_file():
        dst = out_dir / "repro.c"
        shutil.copy2(src_c, dst)
        c_dst = str(dst)
    (out_dir / "log.txt").write_text(log_text, encoding="utf-8", errors="replace")
    return str(qq_dst), c_dst


def run_case(
    case: TsanCase,
    compiler_name: str,
    compiler_bin: Path,
    workdir: Path,
    timeout_s: float,
    keep_dir: Optional[Path],
    run_sem: Optional[threading.Semaphore] = None,
) -> RunResult:
    t0 = time.monotonic()
    env = _base_env()
    cdir = workdir / f"{case.name}_{compiler_name}"
    cdir.mkdir(parents=True, exist_ok=True)
    src_qq = cdir / f"{case.name}.qq"
    src_c = cdir / f"{case.name}.c"
    bin_path = cdir / f"{case.name}.bin"
    src_qq.write_text(case.code, encoding="utf-8")

    # 1. Emit C11 via `qq build -t c11` / `qqc build -t c11`
    emit_cmd = [str(compiler_bin), "build", "-t", "c11", "-o", str(src_c), str(src_qq)]
    rc, out, err, to = _run_cmd(emit_cmd, timeout_s=max(25.0, timeout_s), cwd=str(ROOT), env=env)
    if to or rc != 0 or not src_c.is_file():
        status = "TIMEOUT" if to else "EMIT_ERR"
        log = f"CMD: {' '.join(emit_cmd)}\nRC: {rc}\nSTDOUT:\n{out}\nSTDERR:\n{err}\n"
        rqq, rc_p = _save_repro(keep_dir, case.name, compiler_name, src_qq, src_c if src_c.is_file() else None, log)
        return RunResult(
            case_name=case.name,
            compiler=compiler_name,
            status=status,
            elapsed_s=time.monotonic() - t0,
            detail=f"emit rc={rc}: {_first_meaningful_line(err, out)}",
            full_log=log,
            repro_qq=rqq,
            repro_c=rc_p,
        )

    # 2. Compile emitted C11 with ThreadSanitizer
    clang_cmd = [CLANG_BIN, *CLANG_TSAN_FLAGS, str(src_c), "-lm", "-o", str(bin_path)]
    rc, cout, cerr, to = _run_cmd(clang_cmd, timeout_s=max(30.0, timeout_s), cwd=str(ROOT), env=env)
    nwarn = _count_clang_warnings(cerr)
    if to or rc != 0:
        status = "TIMEOUT" if to else "CLANG_ERR"
        log = f"CMD: {' '.join(clang_cmd)}\nRC: {rc}\nSTDOUT:\n{cout}\nSTDERR:\n{cerr}\n"
        rqq, rc_p = _save_repro(keep_dir, case.name, compiler_name, src_qq, src_c, log)
        return RunResult(
            case_name=case.name,
            compiler=compiler_name,
            status=status,
            elapsed_s=time.monotonic() - t0,
            warnings=nwarn,
            detail=f"clang rc={rc}: {_first_meaningful_line(cerr, cout)}",
            full_log=log,
            repro_qq=rqq,
            repro_c=rc_p,
        )

    # 3. Execute under strict TSAN_OPTIONS (bounded concurrency avoids thread oversubscription on small runners)
    eff_to = max(timeout_s, case.timeout_s)
    with (run_sem or nullcontext()):
        rc, rout, rerr, to = _run_cmd([str(bin_path)], timeout_s=eff_to, cwd=str(ROOT), env=env)
    elapsed = time.monotonic() - t0

    if to:
        log = f"RUN TIMEOUT ({eff_to}s): {bin_path}\nSTDOUT:\n{rout}\nSTDERR:\n{rerr}\n"
        rqq, rc_p = _save_repro(keep_dir, case.name, compiler_name, src_qq, src_c, log)
        return RunResult(
            case_name=case.name,
            compiler=compiler_name,
            status="TIMEOUT",
            elapsed_s=elapsed,
            warnings=nwarn,
            detail=f"timed out after {eff_to:.1f}s (possible deadlock)",
            full_log=log,
            repro_qq=rqq,
            repro_c=rc_p,
        )

    tsan_kind = _classify_tsan(rout, rerr)

    if case.expect_tsan_race:
        if rc != 0 and "ThreadSanitizer: data race" in rerr:
            return RunResult(
                case_name=case.name,
                compiler=compiler_name,
                status="PASS",
                elapsed_s=elapsed,
                warnings=nwarn,
                detail=f"TSan detected intentional race (rc={rc})",
            )
        log = f"SELFTEST MISS (expected TSan data race, rc={rc}): {bin_path}\nSTDOUT:\n{rout}\nSTDERR:\n{rerr}\n"
        rqq, rc_p = _save_repro(keep_dir, case.name, compiler_name, src_qq, src_c, log)
        return RunResult(
            case_name=case.name,
            compiler=compiler_name,
            status="SELFTEST_MISS",
            elapsed_s=elapsed,
            warnings=nwarn,
            detail=f"expected TSan data race (rc!=0), got rc={rc}",
            full_log=log,
            repro_qq=rqq,
            repro_c=rc_p,
        )

    if tsan_kind is not None:
        log = f"RUN {tsan_kind} (rc={rc}): {bin_path}\nSTDOUT:\n{rout}\nSTDERR:\n{rerr}\n"
        rqq, rc_p = _save_repro(keep_dir, case.name, compiler_name, src_qq, src_c, log)
        return RunResult(
            case_name=case.name,
            compiler=compiler_name,
            status=tsan_kind,
            elapsed_s=elapsed,
            warnings=nwarn,
            detail=f"rc={rc}: {_first_meaningful_line(rerr, rout)}",
            full_log=log,
            repro_qq=rqq,
            repro_c=rc_p,
        )

    if rc != 0:
        sig = f"SIG{-rc}" if rc < 0 else f"rc={rc}"
        log = f"RUN CRASH ({sig}): {bin_path}\nSTDOUT:\n{rout}\nSTDERR:\n{rerr}\n"
        rqq, rc_p = _save_repro(keep_dir, case.name, compiler_name, src_qq, src_c, log)
        return RunResult(
            case_name=case.name,
            compiler=compiler_name,
            status="CRASH",
            elapsed_s=elapsed,
            warnings=nwarn,
            detail=f"{sig}: {_first_meaningful_line(rerr, rout)}",
            full_log=log,
            repro_qq=rqq,
            repro_c=rc_p,
        )

    if rout.strip() != "OK":
        log = f"RUN WRONG_OUT (rc={rc}): {bin_path}\nSTDOUT:\n{rout}\nSTDERR:\n{rerr}\n"
        rqq, rc_p = _save_repro(keep_dir, case.name, compiler_name, src_qq, src_c, log)
        return RunResult(
            case_name=case.name,
            compiler=compiler_name,
            status="WRONG_OUT",
            elapsed_s=elapsed,
            warnings=nwarn,
            detail=f"expected 'OK', got {rout.strip()[:160]!r}",
            full_log=log,
            repro_qq=rqq,
            repro_c=rc_p,
        )

    return RunResult(
        case_name=case.name,
        compiler=compiler_name,
        status="PASS",
        elapsed_s=elapsed,
        warnings=nwarn,
    )


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="ThreadSanitizer Concurrency Race & ABA Stress Gate for qq")
    ap.add_argument("--qq", default="./bin/qq", help="Path to selfhost qq binary (default: ./bin/qq)")
    ap.add_argument("--qqc", default="./target/release/qqc", help="Path to Stage 0 qqc binary (default: ./target/release/qqc)")
    ap.add_argument(
        "--compiler",
        default="both",
        choices=("both", "selfhost", "stage0"),
        help="Which C11 emitter(s) to test (default: both)",
    )
    ap.add_argument("--filter", default="", help="Optional substring filter on case names")
    ap.add_argument(
        "-j",
        "--jobs",
        type=int,
        default=min(os.cpu_count() or 1, 8),
        help="Parallel worker count (default: min(cpu_count, 8))",
    )
    ap.add_argument("--timeout", type=float, default=30.0, help="Per-run timeout in seconds (default: 30)")
    ap.add_argument("-v", "--verbose", action="store_true", help="Print PASS runs as well as failures")
    ap.add_argument(
        "--keep-repros",
        nargs="?",
        const="/tmp/qq_tsan_repros",
        default="",
        help="Directory to preserve failing .qq/.c/log repros (default if flag given without path: /tmp/qq_tsan_repros)",
    )
    args = ap.parse_args(argv)
    if args.jobs < 1:
        ap.error("--jobs must be positive")
    return args


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    selfhost_bin = (ROOT / args.qq).resolve() if not os.path.isabs(args.qq) else Path(args.qq).resolve()
    stage0_bin = (ROOT / args.qqc).resolve() if not os.path.isabs(args.qqc) else Path(args.qqc).resolve()

    compilers: List[Tuple[str, Path]] = []
    if args.compiler in ("both", "selfhost"):
        if not selfhost_bin.is_file():
            print(f"error: selfhost binary not found: {selfhost_bin}", file=sys.stderr)
            return 2
        compilers.append(("selfhost", selfhost_bin))
    if args.compiler in ("both", "stage0"):
        if not stage0_bin.is_file():
            print(f"error: stage0 binary not found: {stage0_bin}", file=sys.stderr)
            return 2
        compilers.append(("stage0", stage0_bin))

    selected = [c for c in CASES if not args.filter or args.filter in c.name]
    if not selected:
        print(f"error: no cases matched --filter {args.filter!r}", file=sys.stderr)
        return 2

    keep_dir = Path(args.keep_repros).resolve() if args.keep_repros else None
    t_start = time.monotonic()
    results: List[RunResult] = []

    print("=== qq ThreadSanitizer (TSan) Concurrency & ABA Stress Gate ===", flush=True)
    print(f"Compilers    : {', '.join(f'{n}={p}' for n, p in compilers)}", flush=True)
    _, cv_out, _, _ = _run_cmd([CLANG_BIN, "--version"], timeout_s=10.0, cwd=str(ROOT), env=_base_env())
    cv_line = (cv_out.splitlines()[0].strip() if cv_out.strip() else "unknown")
    print(f"Clang        : {CLANG_BIN} ({cv_line}) {' '.join(CLANG_TSAN_FLAGS)}", flush=True)
    print(f"TSAN_OPTIONS : {TSAN_OPTIONS}", flush=True)
    print(f"Cases        : {len(selected)} ({', '.join(c.name for c in selected)}) [jobs={args.jobs}]\n", flush=True)

    pairs = [(case, cname, cbin) for case in selected for cname, cbin in compilers]
    print_lock = threading.Lock()
    run_sem = threading.Semaphore(max(1, min(args.jobs, (os.cpu_count() or 2) // 2, 4)))

    def _emit_row(res: RunResult) -> None:
        if args.verbose or res.status != "PASS":
            extra = f"  {res.detail}" if res.detail else ""
            with print_lock:
                print(
                    f"  [{res.status:<15}] {res.case_name:<26} ({res.compiler:<8}) {res.elapsed_s:5.2f}s{extra}",
                    flush=True,
                )

    with tempfile.TemporaryDirectory(prefix="qq_tsan_gate_") as td:
        workdir = Path(td)
        if args.jobs <= 1 or len(pairs) <= 1:
            for case, cname, cbin in pairs:
                res = run_case(case, cname, cbin, workdir, args.timeout, keep_dir)
                results.append(res)
                _emit_row(res)
        else:
            ordered: List[Optional[RunResult]] = [None] * len(pairs)
            # Submit largest cases first (LPT) while preserving canonical output ordering.
            submit_order = sorted(range(len(pairs)), key=lambda i: (-len(pairs[i][0].code), i))
            with ThreadPoolExecutor(max_workers=min(args.jobs, len(pairs))) as pool:
                futs = {
                    pool.submit(run_case, pairs[idx][0], pairs[idx][1], pairs[idx][2], workdir, args.timeout, keep_dir, run_sem): idx
                    for idx in submit_order
                }
                for fut in as_completed(futs):
                    idx = futs[fut]
                    res = fut.result()
                    ordered[idx] = res
                    _emit_row(res)
            results.extend(r for r in ordered if r is not None)

    elapsed = time.monotonic() - t_start
    print(f"\n=== Summary ({len(results)} runs in {elapsed:.2f}s) ===")
    print("| Compiler | Runs | PASS | TSAN_RACE | LOCK_ORDER | TSAN_ERR | OTHER | Warnings |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|")
    for cname, _ in compilers:
        rs = [r for r in results if r.compiler == cname]
        n_pass = sum(1 for r in rs if r.status == "PASS")
        n_race = sum(1 for r in rs if r.status == "TSAN_RACE")
        n_lo = sum(1 for r in rs if r.status == "TSAN_LOCK_ORDER")
        n_te = sum(1 for r in rs if r.status == "TSAN_ERR")
        n_oth = len(rs) - n_pass - n_race - n_lo - n_te
        n_warn = sum(r.warnings for r in rs)
        print(f"| `{cname}` | {len(rs)} | {n_pass} | {n_race} | {n_lo} | {n_te} | {n_oth} | {n_warn} |")

    failures = [r for r in results if r.status != "PASS"]
    print(f"\nTotal: {len(results) - len(failures)}/{len(results)} runs PASS, {len(failures)} findings.")

    if failures:
        print("\n=== Failure Details ===")
        for idx, f in enumerate(failures, 1):
            print(f"\n--- [{idx}/{len(failures)}] {f.status} | {f.case_name} ({f.compiler}) ---")
            print(f"Detail: {f.detail}")
            if f.repro_qq:
                print(f"Repro .qq: {f.repro_qq}")
            if f.repro_c:
                print(f"Repro .c : {f.repro_c}")
            lines = f.full_log.splitlines()
            if len(lines) > 80:
                print("\n".join(lines[:60] + [f"... ({len(lines) - 75} lines omitted) ..."] + lines[-15:]))
            else:
                print(f.full_log.rstrip())

    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
