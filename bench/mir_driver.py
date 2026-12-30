"""Run MIR checks and validate each x86-64 host driver before use."""
import re

from direct_host import source_facts, verified_artifact
from seed_fixture import ROOT
from torture_output import run_cmd


def run(*cmd, status=0):
    rc, out, err, expired = run_cmd([str(x) for x in cmd], 90, ROOT)
    if expired or rc != status or err:
        raise ValueError(f"{cmd} exit={rc} expired={expired}\n{out}{err}")
    return out


def build_host_driver(qq, output, *sources):
    target = "x86_64-linux"
    receipt = run(qq, "build", "--release", "--verify-output", "--receipt", "-", "-t", target,
                  "-o", output, *sources)
    verified_artifact(receipt, output, target, release=True)


def build_x64(qq, source, direct, mir, stripped=None, *, release=True, indirect=0):
    """Verify a direct build and its MIR variants, returning selection counts in that order."""
    target = "x86_64-linux"
    profile = ("--release",) if release else ()
    facts = None

    def build(output, *flags):
        nonlocal facts
        cmd = [qq, "build", *profile, "-t", target, "--verify-output", "--receipt", "-", "--timings", *flags,
               "-o", output, source]
        rc, raw, err, expired = run_cmd(list(map(str, cmd)), 90, ROOT)
        reports = [line for line in err.splitlines() if not line.startswith("timings: ")]
        if rc or expired or ("--mir" not in flags and reports):
            raise ValueError(f"{output} build exit={rc} timeout={expired}\n{raw}{err}")
        proof = verified_artifact(raw, output, target, release)
        facts = source_facts(proof, facts, source, target)
        if proof["verified_indirect_calls"] < indirect:
            raise ValueError(f"{output} expected at least {indirect} verified indirect calls")
        if "--mir" not in flags:
            return 0, raw
        match = re.fullmatch(r"mir: (0|[1-9][0-9]*) functions?", reports[0]) if len(reports) == 1 else None
        if not match:
            raise ValueError(f"{output} expected one MIR selection count\n{err}")
        return int(match[1]), raw

    _, baseline = build(direct)
    counts = [0]
    for output, flags in ((mir, ()), (stripped, ("--strip-traps",))):
        if output is None:
            continue
        selected, raw = build(output, "--mir", *flags)
        counts.append(selected)
        if not selected:
            if flags:
                direct = output.with_name(f"direct-{output.name}")
                _, baseline = build(direct, *flags)
            if raw != baseline or output.read_bytes() != direct.read_bytes():
                raise ValueError(f"{output} changed the direct fallback image or receipt")
    return counts
