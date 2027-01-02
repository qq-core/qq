"""Evaluate one safety fixture with the selected compiler and runtime profiles."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
import os
from pathlib import Path
import re
import signal
import subprocess
from typing import Optional

if __package__:
    from .cases import Case, ALL_RT_PROFILES, ALL_RT_INTERP_PROFILES, DEV_RT_PROFILES, NAT_O3_PROFILES
    from .direct_host import direct_runner, matches_target, missing_loader, verified_artifact
else:
    from cases import Case, ALL_RT_PROFILES, ALL_RT_INTERP_PROFILES, DEV_RT_PROFILES, NAT_O3_PROFILES
    from direct_host import direct_runner, matches_target, missing_loader, verified_artifact

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# A compiler that acknowledges framing separates runtime diagnostics even after partial lines.
# Older compilers only supply text. A quotation on a line of its own can look identical.
FRAME_ACK = re.compile(r"^\x1eQQ_FRAME_TRAPS\r?\n", re.MULTILINE)
TRAP_RE = re.compile(
    r"(\x1e|^)(?:qq trap (0x[0-9a-fA-F]{1,2}|[1-9][0-9]{0,2}(?= \())"
    r"(?: \([a-z0-9_]+\)(?: at [^\r\n]+:[0-9]+)?"
    r"(?:\r?\n  (?:index [0-9]+ >= len|lo [0-9]+ > hi|hi [0-9]+ > len) [0-9]+)?"
    # A name or path can contain parentheses. Check the separator without splitting each frame.
    r"(?:\r?\n  in (?=[^\r\n]+ \()[^\r\n]+(?::[0-9]+|\(<unknown>)\))*"
    r"(?:\r?\n  \.\.\. \(stack truncated\))?)?"
    r"|qqc \[interp\]: trapped with code (0x[0-9a-fA-F]{2})"
    r"|qq trap (0x[0-9a-fA-F]{8})"
    r"|QQ_TRAP ([1-9][0-9]{0,2}))(?:\r?\n)?\Z",
    re.MULTILINE,
)
DIAG_RE = re.compile(r"\b(E\d{3})\b")


@dataclass
class RunResult:
    ok: bool
    summary: str
    detail: str = ""
    xfail: bool = False


def _fmt_rc(rc: int) -> str:
    if rc < 0:
        try:
            return signal.Signals(-rc).name
        except ValueError:
            return f"sig{-rc}"
    return f"rc={rc}"


def runtime_env(env, *, driver=False):
    # Test drivers already use --no-cache. Their children must be able to exercise private caches.
    result = dict(env, QQ_FRAME_TRAPS="1")
    if not driver:
        result["QQ_NO_CACHE"] = "1"
    return result


def runtime_stderr(raw):
    text = raw.decode(errors="replace") if isinstance(raw, bytes) else raw
    diagnostic, count = FRAME_ACK.subn("", text, count=1)
    return diagnostic, bool(count)


def _parse_trap(stderr: str, *, profile: str = "", status: int | None = None, framed: bool = False) -> Optional[int]:
    if framed:
        # A quoted path or frame may run straight into the final record.
        start = stderr.rfind("\x1e")
        match = TRAP_RE.fullmatch(stderr, start) if start >= 0 else None
    else:
        match = TRAP_RE.search(stderr)
    if not match:
        return None
    marker, code, seed, wasi, report = match.groups()
    # Only an acknowledged compiler can prefix a human diagnostic with a separator.
    if bool(marker) != (framed or report is not None):
        return None
    if report:
        # A machine report encodes the low six code bits in the exit status.
        trap = int(report)
        return trap if status in (None, 128 + (trap & 63)) else None
    if status not in (None, 1):
        return None
    if wasi:
        return int(wasi, 16) if profile in ("", "wasm32-wasi") else None
    if seed or code.isdecimal():
        return int(seed or code, 0) if profile in ("", "interp") else None
    if profile in ("", "native") or (profile == "direct" and len(code) == 4):
        return int(code, 16)
    return None


def _run_cmd(cmd: list[str], env: dict[str, str], timeout: float = 25.0, cwd: str = ROOT, *,
             runtime: bool = False) -> subprocess.CompletedProcess[str]:
    if not runtime:
        return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, encoding="utf-8", timeout=timeout)
    # Programs may write arbitrary bytes. Text mode would turn a lone CR into a diagnostic line break.
    proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, timeout=timeout)
    return subprocess.CompletedProcess(proc.args, proc.returncode, proc.stdout.decode(errors="replace"),
                                       proc.stderr.decode(errors="replace"))


_NO_WL_CODES = frozenset({"E120", "E122", "E123", "E130", "E132", "E134"})


def _compiler_flags(case: Case, flags: tuple[str, ...]) -> tuple[str, ...]:
    return (*flags, "--no-installed-sdk") if case.clear_qq_std else flags


def _eval_check_once(qq_bin: str, case: Case, flags: tuple[str, ...], src: str, env: dict[str, str], cwd: str) -> RunResult:
    cmd = [qq_bin, "check", *_compiler_flags(case, flags), src]
    try:
        cp = _run_cmd(cmd, env, timeout=5.0, cwd=cwd)
    except subprocess.TimeoutExpired:
        return RunResult(False, "TIMEOUT", " ".join(cmd))
    out = (cp.stdout + "\n" + cp.stderr).strip()
    codes = sorted(set(DIAG_RE.findall(out)))

    if case.expected == "pass":
        if cp.returncode == 0:
            if case.must_not_contain_re and re.search(case.must_not_contain_re, out):
                return RunResult(False, "unexpected diagnostic", out)
            return RunResult(True, "ok", out)
        tag = ",".join(codes) if codes else _fmt_rc(cp.returncode)
        return RunResult(False, f"FAIL({tag})", out)

    if case.expected.startswith("warn:"):
        want = case.expected.split(":", 1)[1]
        # Count distinct sites in the fixture. Its imports can produce the same warning.
        headers = re.findall(rf"^(.+):(\d+):(\d+): warning\[{want}\]:", out, re.MULTILINE)
        source = Path(cwd, src).resolve()
        sites = {(line, col) for path, line, col in headers if Path(cwd, path).resolve() == source}
        if cp.returncode == 0:
            if len(sites) < case.min_count:
                return RunResult(False, f"{want}×{len(sites)}<{case.min_count}", out)
            return RunResult(True, f"warn {want}" if case.min_count == 1 else f"warn {want}×{len(sites)}", out)
        tag = ",".join(codes) if codes else "none"
        return RunResult(False, f"FAIL({_fmt_rc(cp.returncode)},{tag})", out)

    if case.expected.startswith("err:"):
        want = case.expected.split(":", 1)[1]
        has = want in codes
        extra = [c for c in codes if c != want and c not in case.allow_extra]
        # Skip quoted source lines. Different messages can share one location.
        pattern = rf"^(?! *\d+ \| )(.+:\d+:\d+): error\[{want}\]: (.+)$"
        headers = Counter(re.findall(pattern, out, re.MULTILINE))
        cnt = len(headers)
        if case.repeat_error_at:
            site = f"{src}:{case.repeat_error_at}"
            cnt += any(pos == site and n > 1 for (pos, _), n in headers.items())
        sub_ok = all(s in out for s in case.must_contain)
        neg_ok = True
        if case.must_not_contain_re:
            neg_ok = re.search(case.must_not_contain_re, out) is None
        if cp.returncode > 0 and has and not extra and cnt >= case.min_count and sub_ok and neg_ok:
            return RunResult(True, want if case.min_count == 1 else f"{want}×{cnt}", out)
        if cp.returncode < 0:
            return RunResult(False, f"CRASH({_fmt_rc(cp.returncode)})", out)
        if cp.returncode == 0:
            return RunResult(False, "ACCEPT", out)
        tag = ",".join(codes) if codes else _fmt_rc(cp.returncode)
        if has and not extra and cnt < case.min_count:
            return RunResult(False, f"{want}×{cnt}<{case.min_count}", out)
        if has and not extra and not (sub_ok and neg_ok):
            return RunResult(False, f"{want}(msg-mismatch)", out)
        return RunResult(False, f"got {tag}", out)

    return RunResult(False, f"bad-exp:{case.expected}", out)


def eval_check(qq_bin: str, case: Case, src: str, env: dict[str, str], cwd: str = ROOT) -> RunResult:
    res = _eval_check_once(qq_bin, case, case.check_flags, src, env, cwd)
    if not res.ok:
        return res
    # Safety rejection cases must never rely on --warn-leaks being enabled.
    if case.expected.startswith("err:") and case.expected.split(":", 1)[1] in _NO_WL_CODES and "--warn-leaks" in case.check_flags:
        no_wl = tuple(f for f in case.check_flags if f != "--warn-leaks")
        res2 = _eval_check_once(qq_bin, case, no_wl, src, env, cwd)
        if not res2.ok:
            return RunResult(False, f"no-wl:{res2.summary}", res2.detail)
    return res


def _host_profile(pname: str, flags: tuple[str, ...], requires_extern: bool) -> Optional[tuple[str, tuple[str, ...], tuple[str, ...]]]:
    if flags[:2] != ("-t", "aarch64"):
        return pname, flags, ()
    root_path = Path(ROOT)
    runner = direct_runner("aarch64", root_path)
    if runner is not None:
        return pname, flags, runner
    # The static Linux backends cannot link the Darwin profile's C imports.
    if requires_extern:
        return None
    for target, label in (("x86_64-linux", "x64"), ("aarch64-linux", "a64-linux")):
        alt = direct_runner(target, root_path)
        if alt is not None:
            return pname.replace("a64", label, 1), ("-t", target, *flags[2:]), alt
    return None


def paired_seed_case(case: Case) -> Case:
    # qqc delegates direct ARM64 to its sibling bin/qq, which can differ from --selfhost.
    if case.kind != "run":
        return case
    profiles = tuple(p for p in case.profiles if p[1][:2] != ("-t", "aarch64"))
    if not profiles:
        raise ValueError(f"{case.name} needs a Stage 0 runtime profile")
    return replace(case, profiles=profiles)


def eval_run(qq_bin: str, case: Case, src: str, out_dir: str, env: dict[str, str], *,
             runner_override: tuple[str, ...] | None = None) -> RunResult:
    want_trap: Optional[int] = None
    if case.expected.startswith("trap:"):
        want_trap = int(case.expected.split(":", 1)[1], 0)

    failures: list[str] = []
    details: list[str] = []
    ran = 0
    # Interpreter and standalone fixtures must see the same settings.
    env = runtime_env(env)
    for orig_pname, orig_flags in case.profiles:
        # An explicit direct target must never switch to the host profile or lose an extern case.
        resolved = ((orig_pname, orig_flags, runner_override) if runner_override is not None
                    else _host_profile(orig_pname, orig_flags, case.requires_extern))
        if resolved is None:
            continue
        pname, flags, runner = resolved
        flags = _compiler_flags(case, flags)
        ran += 1
        if pname == "interp":
            profile = "interp"
            try:
                rp = _run_cmd([qq_bin, "run", *flags, src], env, timeout=15.0, cwd=out_dir, runtime=True)
                diagnostic, framed = runtime_stderr(rp.stderr)
            except subprocess.TimeoutExpired:
                failures.append("interp:r-timeout")
                details.append("[interp] run timeout")
                continue
        else:
            target = flags[1] if len(flags) > 1 and flags[0] == "-t" else ""
            profile = target if target in ("native", "wasm32-wasi") else "direct"
            out_bin = os.path.join(out_dir, f"{case.name}_{pname}")
            verify = runner_override is not None and "--verify-output" in flags
            # Receipts describe checked builds only. Both modes still require a fresh, verified image.
            if verify and os.path.lexists(out_bin):
                failures.append(f"{pname}:artifact")
                details.append(f"[{pname}] output already exists: {out_bin}")
                continue
            proof = ["--receipt", "-"] if verify and "--unchecked" not in flags else []
            bcmd = [qq_bin, "build", *flags, *proof, "-o", out_bin, src]
            try:
                bp = _run_cmd(bcmd, env, cwd=out_dir if case.clear_qq_std else ROOT)
                _, framed = runtime_stderr(bp.stderr)
            except subprocess.TimeoutExpired:
                failures.append(f"{pname}:b-timeout")
                details.append(f"[{pname}] build timeout")
                continue
            if bp.returncode != 0 or (verify and "error[verify-output]:" in bp.stderr):
                bout = (bp.stdout + "\n" + bp.stderr).strip()
                codes = sorted(set(DIAG_RE.findall(bout)))
                tag = ",".join(codes) if codes else _fmt_rc(bp.returncode)
                failures.append(f"{pname}:build({tag})")
                details.append(f"[{pname}] build failed:\n{bout}")
                continue

            try:
                if verify:
                    try:
                        binary = Path(out_bin)
                        if proof:
                            verified_artifact(bp.stdout, binary, target, "--release" in flags)
                        elif not matches_target(binary.read_bytes(), target):
                            raise ValueError(f"{binary}: wrong artifact format or CPU for {target}")
                    except (OSError, ValueError) as e:
                        part = "receipt" if proof else "artifact"
                        failures.append(f"{pname}:{part}")
                        details.append(f"[{pname}] invalid build {part}: {e}")
                        continue
                rp = _run_cmd([*runner, out_bin], env, timeout=10.0, cwd=out_dir, runtime=True)
                diagnostic = rp.stderr
            except subprocess.TimeoutExpired:
                failures.append(f"{pname}:r-timeout")
                details.append(f"[{pname}] run timeout")
                continue
            finally:
                try:
                    os.unlink(out_bin)
                except OSError:
                    pass

        if profile == "direct" and missing_loader(target, runner, diagnostic, status=rp.returncode,
                                                  has_stdout=bool(rp.stdout)):
            failures.append(f"{pname}:loader")
            details.append(f"[{pname}] missing loader:\n{diagnostic.rstrip()}")
            continue
        rout = (rp.stdout + "\n" + diagnostic).strip()
        tc = _parse_trap(diagnostic, profile=profile, status=rp.returncode, framed=framed)
        if want_trap is None:
            if rp.returncode != 0:
                tag = f"trap:0x{tc:02x}" if tc is not None else _fmt_rc(rp.returncode)
                failures.append(f"{pname}:{tag}")
                details.append(f"[{pname}] expected exit 0, got {tag}:\n{rout}")
        else:
            if rp.returncode == 0:
                failures.append(f"{pname}:exit0")
                details.append(f"[{pname}] expected trap 0x{want_trap:02x}, got exit 0:\n{rout}")
            elif rp.returncode != 1 and tc is None:
                tag = _fmt_rc(rp.returncode)
                failures.append(f"{pname}:trap-exit({tag})")
                details.append(f"[{pname}] expected trap 0x{want_trap:02x} with exit 1, got {tag}:\n{rout}")
            elif tc != want_trap:
                tag = f"0x{tc:02x}" if tc is not None else _fmt_rc(rp.returncode)
                failures.append(f"{pname}:got {tag}")
                details.append(f"[{pname}] expected trap 0x{want_trap:02x}, got {tag}:\n{rout}")

    if not failures:
        lbl = "ok" if want_trap is None else f"0x{want_trap:02x}"
        return RunResult(True, f"{lbl} ({ran}/{ran})")
    return RunResult(False, ", ".join(failures[:3]) + ("..." if len(failures) > 3 else ""), "\n".join(details))


def run_case(qq_bin: str, tag: str, case: Case, tmp_dir: str, env: dict[str, str], allow_xfail: bool, *,
             runner_override: tuple[str, ...] | None = None) -> RunResult:
    sub = os.path.join(tmp_dir, tag, case.name)
    os.makedirs(sub)
    for rel, content in case.extra_files:
        ep = os.path.join(sub, rel)
        os.makedirs(os.path.dirname(ep), exist_ok=True)
        with open(ep, "w", encoding="utf-8") as efh:
            efh.write(content)
    src = os.path.join(sub, case.src_rel if case.extra_files else f"{case.name}.qq")
    os.makedirs(os.path.dirname(src), exist_ok=True)
    with open(src, "w", encoding="utf-8") as fh:
        fh.write(case.code)
    cenv = {k: v for k, v in env.items() if k != "QQ_STD"} if case.clear_qq_std else env
    ccwd = sub if case.clear_qq_std else ROOT
    if case.kind == "check":
        res = eval_check(qq_bin, case, src, cenv, cwd=ccwd)
    else:
        res = eval_run(qq_bin, case, src, sub, cenv, runner_override=runner_override)
    if not res.ok and allow_xfail and case.selfhost_strict:
        res.xfail = True
    return res


def fmt_expected(case: Case) -> str:
    if case.kind == "run":
        n = len(case.profiles)
        if case.profiles == ALL_RT_PROFILES:
            scope = "Darwin arm64/nat dev+rel" if case.requires_extern else "direct/nat dev+rel"
        elif case.profiles == ALL_RT_INTERP_PROFILES:
            scope = "interp+a64/nat"
        elif case.profiles == DEV_RT_PROFILES:
            scope = "a64/nat dev"
        elif case.profiles == NAT_O3_PROFILES:
            scope = "nat -O3 dev+rel"
        else:
            scope = f"{n}x"
        return f"{case.expected} ({scope})"
    return case.expected
