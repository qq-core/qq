"""Capture and replay the sibling CPU checks for each hash treatment."""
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


def sibling_cpus(cpus, topology):
    return isolation.siblings(dict(topology, cpus=cpus)) if isinstance(topology, dict) else None


def run_timer(argv, *, siblings, timeout, env, umask):
    timer, *child = argv
    options = ["--siblings", *map(str, siblings), "--"] if siblings else []
    done = subprocess.run([timer, *options, *child], cwd=timer.parent, capture_output=True,
                          timeout=timeout, env=env, umask=umask)
    lines = done.stdout.splitlines()
    if done.returncode or done.stderr or not lines or (not siblings and len(lines) != 1):
        raise RuntimeError(f"{child[0].name} {child[-1]} failed rc={done.returncode}: {done.stderr} {done.stdout}")
    ns, rss, faults = isolation.decode_fields(lines[0], 3)
    evidence = isolation.decode(lines[1:], siblings) if siblings else None
    if evidence is not None:
        isolation.deltas(evidence, siblings, ns)
    return ns, rss, faults, evidence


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
    return isolation.assess(rows, host)


def require_qualified(verdict, label):
    if verdict["status"] != "qualified":
        raise ValueError(f"{label} failed the sibling CPU counter checks. {verdict['reason']}")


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
        print("Passed the sibling CPU counter checks.")
        return True
    print(f"Timing is diagnostic. {verdict['reason']}")
    return False
