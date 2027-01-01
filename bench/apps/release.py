"""Release settings and receipt checks for the application benchmarks."""

import platform

from direct_host import matches_target
from verify_receipts import check_receipt_schema

# An empty target setting selects the Go toolchain default for this host.
GO_TARGET_DEFAULTS = dict(GOOS="", GOARCH="", GOAMD64="", GOARM64="", GOEXPERIMENT="")
GO_BUILD_OVERRIDES = dict(GOENV="off", GOFLAGS="", GOWORK="off", **GO_TARGET_DEFAULTS)

MAX_SOURCE_LINES = 500
MAX_SOURCE_COLUMNS = 120
DIRECT_DEFAULTS = {
    ("Linux", "x86_64"): "x86_64-linux",
    ("Linux", "amd64"): "x86_64-linux",
    ("Linux", "aarch64"): "aarch64-linux",
    ("Linux", "arm64"): "aarch64-linux",
    ("Darwin", "arm64"): "aarch64",
}
RELEASE_TARGETS = ("native", *dict.fromkeys(DIRECT_DEFAULTS.values()))


def check_source_limits(path):
    lines = path.read_text(encoding="utf-8").splitlines()
    if len(lines) > MAX_SOURCE_LINES:
        raise ValueError(f"{path} has {len(lines)} lines. The limit is {MAX_SOURCE_LINES}.")
    for number, line in enumerate(lines, 1):
        columns = len(line.expandtabs(8))
        if columns > MAX_SOURCE_COLUMNS:
            raise ValueError(f"{path} line {number} has {columns} columns. The limit is {MAX_SOURCE_COLUMNS}.")


def check_release_modules(sources, graph):
    # Each local module needs its own root safety check and input digest.
    expected = sorted(path.stem for path in sources)
    modules = graph.get("mods") if isinstance(graph, dict) else None
    if not isinstance(modules, list) or not all(isinstance(m, dict) and isinstance(m.get("m"), str) for m in modules):
        raise ValueError("Invalid qq module map")
    actual = sorted(m["m"] for m in modules)
    if actual != expected:
        raise ValueError(f"Expected application modules {expected}, qq map found {actual}")


def check_release_receipt(proof, artifact, *, host=None, verified=False):
    if not isinstance(proof, dict):
        raise ValueError("receipt must be a JSON object")
    target = proof.get("target")
    system, machine = (platform.system(), platform.machine()) if host is None else host
    direct = DIRECT_DEFAULTS.get((system, machine.lower()))
    if target != "native" and (direct is None or target != direct):
        label = "this host" if host is None else f"the recorded {system} {machine} host"
        raise ValueError(f"receipt target {target!r} does not match {label}'s default release targets")
    check_receipt_schema(proof, artifact, target, verified)
    if proof["release"] is not True:
        raise ValueError("expected a qq release receipt")
    if target == "native" and host is None:
        return  # Older native receipts did not record a build host.
    image_target = direct if target == "native" else target
    if image_target is None:
        raise ValueError(f"unsupported recorded native build host {system} {machine}")
    with artifact.open("rb") as image:
        if not matches_target(image.read(64), image_target):
            raise ValueError(f"wrong artifact format or CPU for {image_target}")
