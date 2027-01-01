"""Release settings and receipt checks for the application benchmarks."""

import platform

from direct_host import matches_target
from verify_receipts import check_receipt_schema

# An empty target setting selects the Go toolchain default for this host.
GO_TARGET_DEFAULTS = dict(GOOS="", GOARCH="", GOAMD64="", GOARM64="", GOEXPERIMENT="")
GO_BUILD_OVERRIDES = dict(GOENV="off", GOFLAGS="", GOWORK="off", **GO_TARGET_DEFAULTS)

DIRECT_DEFAULTS = {
    ("Linux", "x86_64"): "x86_64-linux",
    ("Linux", "amd64"): "x86_64-linux",
    ("Linux", "aarch64"): "aarch64-linux",
    ("Linux", "arm64"): "aarch64-linux",
    ("Darwin", "arm64"): "aarch64",
}
RELEASE_TARGETS = ("native", *dict.fromkeys(DIRECT_DEFAULTS.values()))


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
