"""Check the provenance of a prepared qq-http release."""

from hashlib import sha256
from pathlib import Path
import platform

from apps.flagship import parse_build_json
from apps.release import check_release_receipt


def release_args(output):
    return ["build", "--release", "--receipt", output.with_suffix(".json"), "-o", output, "http.qq"]


def build_host():
    return {"os": platform.system(), "machine": platform.machine()}


def verify_build_receipt(build, row, compiler, *, live=False):
    args = row["build"]
    expected = list(map(str, release_args(Path("OUT/qq"))))
    if (not isinstance(args, list) or len(args) != len(expected) + 1 or not isinstance(args[0], str)
            or args[0] in ("", ".", "..") or Path(args[0]).name != args[0] or args[1:] != expected):
        raise ValueError("expected qq build --release")
    raw = (build / "qq.json").read_bytes()
    if sha256(raw).hexdigest() != row["receipt_sha256"]:
        raise ValueError("receipt changed")
    receipt = parse_build_json(raw)
    recorded = None
    if "build_host" in row or (isinstance(receipt, dict) and receipt.get("target") != "native"):
        host = row.get("build_host")
        if (not isinstance(host, dict)
                or any(not isinstance(host.get(k), str) or not host[k] for k in ("os", "machine"))):
            raise ValueError("missing or invalid qq build host")
        if live and host != build_host():
            raise ValueError("qq build host differs from the measurement host")
        recorded = (host["os"], host["machine"])
    check_release_receipt(receipt, build / "qq.unstripped", host=recorded)
    if ("qq " + receipt["compiler"] != compiler["version"]
            or receipt["source_sha256"] != compiler["source_sha256"]):
        raise ValueError("qq build did not match its receipt")
    return receipt
