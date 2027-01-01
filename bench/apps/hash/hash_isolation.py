"""Capture and replay sibling CPU and block input checks for each hash treatment."""
import os
import shlex
import subprocess
import tempfile
from itertools import groupby
from pathlib import Path

import hash_report
from apps.rg import isolation


def read_topology(cpus):
    groups = []
    for cpu in cpus:
        path = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list")
        try:
            groups.append(path.read_text().strip())
        except OSError:
            groups.append(None)
    return dict(siblings=groups, clock_ticks=os.sysconf("SC_CLK_TCK"))


def sibling_cpus(cpus, topology, host_cpus):
    siblings = isolation.siblings(dict(topology, cpus=cpus)) if isinstance(topology, dict) else None
    if not set(cpus).union(siblings or ()) <= set(host_cpus):
        raise ValueError("CPU metadata mismatch with prepared host")
    return siblings


def run_timer(argv, *, siblings, timeout, env, umask):
    timer, *child = argv
    options = ["--siblings", *map(str, siblings), "--"] if siblings else []
    done = subprocess.run([timer, *options, *child], cwd=timer.parent, capture_output=True,
                          timeout=timeout, env=env, umask=umask)
    lines = done.stdout.splitlines()
    if done.returncode or done.stderr or not lines or (not siblings and len(lines) != 1):
        raise RuntimeError(f"{child[0].name} {child[-1]} failed rc={done.returncode}: {done.stderr} {done.stdout}")
    ns, rss, faults, blocks = isolation.decode_fields(lines[0], 4)
    sample = dict(ns=ns, rss_kib=rss, minor_faults=faults, input_blocks=blocks)
    if siblings:
        evidence = isolation.decode(lines[1:], siblings)
        if evidence is not None:
            isolation.deltas(evidence, siblings, ns)
        sample["sibling_counters"] = evidence
    return sample


def assess(data):
    topology = data.get("cpu_topology")
    if "cpu_topology" in data and (not isinstance(topology, dict) or set(topology) != {"siblings", "clock_ticks"}):
        raise ValueError("Invalid saved hash CPU topology")
    host = dict(topology, cpus=data["cpus"]) if topology is not None else None
    siblings = isolation.siblings(host)
    samples = sorted(data["samples"], key=lambda sample: (sample["round"], sample["position"]))
    if not siblings and any("sibling_counters" in sample for sample in samples):
        raise ValueError("Unexpected counters without saved sibling CPUs")
    rows = [dict(index=number, samples=[dict(s, name=f"{s['binary']} {s['mode']}") for s in batch])
            for number, batch in groupby(samples, key=lambda sample: sample["round"])]
    verdict = isolation.assess(rows, host)
    # wait4 covers the whole child, including executable and library reads.
    reads = [sample for sample in samples if sample["input_blocks"]]
    over = next((sample for sample in samples if sample["rss_kib"] >= 65_536), None)
    missing = sorted(f"{name} {mode}" for name, readings in data["vmhwm_kib"].items()
                     for mode, value in readings.items() if value is None)
    if reads or over is not None or missing:
        if verdict["status"] == "qualified":
            verdict["reason"] = None
        verdict["status"] = "diagnostic"
        if reads:
            verdict.update(reads=len(reads), first_read=reads[0])
        if over is not None:
            verdict["first_high_rss"] = over
        if missing:
            verdict["missing_vmhwm"] = missing
    return verdict


def _reason(verdict):
    def where(row):
        return f"round {row['round']} for {row['program']}"

    def cpus(ids):
        return ("sibling CPU " if len(ids) == 1 else "sibling CPUs ") + ", ".join(map(str, ids))

    details = []
    if missing := verdict.get("unavailable_samples"):
        details.append(f"Sibling counters missing from {where(missing[0])}")
    if samples := verdict.get("samples_over_limit"):
        first = samples[0]
        noun = "sample" if len(samples) == 1 else "samples"
        details.append(f"{len(samples)} {noun} above {verdict['sample_percent']}%, "
                       f"first in {where(first)} on {cpus(first['cpus'])}")
    if groups := verdict.get("programs_over_limit"):
        names = ", ".join(f"{name} on {cpus(ids)}" for name, ids in groups.items())
        details.append(f"Activity above {verdict['program_percent']}% overall for {names}")
    if not details and verdict.get("reason"):
        details.append(verdict["reason"])
    if reads := verdict.get("reads"):
        first = verdict["first_read"]
        details.append(f"{reads} sample{'s' if reads != 1 else ''} with block input, "
                       f"first in round {first['round'] + 1} for {first['binary']} {first['mode']} "
                       f"({first['input_blocks']} blocks)")
    if over := verdict.get("first_high_rss"):
        details.append(f"64 MiB RSS limit reached in round {over['round'] + 1} for "
                       f"{over['binary']} {over['mode']} ({over['rss_kib']} KiB)")
    if missing := verdict.get("missing_vmhwm"):
        details.append("VmHWM n/a for " + ", ".join(missing))
    return ". ".join(details)


def require_qualified(verdict, label):
    if verdict["status"] != "qualified":
        raise ValueError(f"{label} failed the isolation checks. {_reason(verdict)}")


def save_diagnostic(work, report, error):
    try:
        directory = Path(tempfile.mkdtemp(prefix="diagnostic-", dir=work))
        hash_report.write_report(directory, report)
    except (OSError, ValueError) as exc:
        error.add_note(f"Could not save the rejected measurement. {exc}")
    else:
        error.add_note(f"Replay with report {shlex.quote(str(work))} --diagnostic {directory.name}")


def report_directory(work, diagnostic):
    if diagnostic is None:
        return work
    directory = work / diagnostic
    if not diagnostic.startswith("diagnostic-") or directory.name != diagnostic or directory.is_symlink():
        raise ValueError("expected a diagnostic directory name under work")
    return directory


def announce(verdict):
    if verdict["status"] == "qualified":
        print("Passed the sibling CPU counter checks. No input blocks were reported.")
        return True
    print(f"Timing is diagnostic. {_reason(verdict)}")
    return False
