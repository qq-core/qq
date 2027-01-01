"""Publication, receipt checks and summaries for qq-hash results."""
import hashlib
import json
import os
import re
import stat
import struct
import sys
from fractions import Fraction
from pathlib import Path
from statistics import median

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from apps.flagship import identity_json, median_iqr_ms, valid_rss
from direct_host import unique_fields


def parse_record(raw):
    return json.loads(raw, object_pairs_hook=unique_fields)


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def tree_fingerprint(root):
    return tree_metadata(root)["tree_sha256"]


def tree_metadata(root):
    from apps.hash.fixtures import tree_entries
    h = hashlib.sha256(b"qq-hash-tree-v2\0")
    content = hashlib.sha256()
    files = total = 0
    root_stat = os.lstat(root)
    if not stat.S_ISDIR(root_stat.st_mode):
        raise ValueError("fixture root must be a real directory")
    h.update(struct.pack("<Iq", stat.S_IMODE(root_stat.st_mode), root_stat.st_mtime_ns))
    for name, path, info in sorted(tree_entries(root)):
        label = struct.pack("<I", len(name)) + name
        h.update(label)
        h.update(struct.pack("<Iq", stat.S_IMODE(info.st_mode), info.st_mtime_ns))
        if stat.S_ISLNK(info.st_mode):
            target = os.fsencode(os.readlink(path))
            record = b"L" + struct.pack("<I", len(target)) + target
        elif stat.S_ISDIR(info.st_mode):
            record = b"D"
        elif stat.S_ISREG(info.st_mode):
            files += 1
            total += info.st_size
            record = b"F" + struct.pack("<Q", info.st_size) + bytes.fromhex(digest(path))
        elif stat.S_ISFIFO(info.st_mode):
            record = b"P"
        else:
            raise ValueError(f"Unexpected fixture entry {path}")
        h.update(record)
        # The reproducible digest omits mode and mtime. The local fingerprint checks both.
        content.update(label + record)
    return dict(tree_sha256=h.hexdigest(), content_sha256=content.hexdigest(), files=files, input_bytes=total)


def open_results_dir(work, create=False):
    path = work / "results"
    if create:
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            pass
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ValueError("results must be a real directory") from exc
    if not stat.S_ISDIR(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError("results must be a real directory")
    return fd


def read_result_file(dir_fd, name):
    if not name or name in (".", "..") or "/" in name:
        raise ValueError("invalid result filename")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
    try:
        fd = os.open(name, flags, dir_fd=dir_fd)
    except OSError as exc:
        raise ValueError(f"result path is not a regular file: {name}") from exc
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError(f"result path is not a regular file: {name}")
    with os.fdopen(fd, "rb") as stream:
        return stream.read()


def stage_result_file(dir_fd, name, data):
    temporary = f".{name}.{os.urandom(12).hex()}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(temporary, flags, 0o600, dir_fd=dir_fd)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
    except BaseException:
        try:
            os.unlink(temporary, dir_fd=dir_fd)
        except OSError:
            pass
        raise
    return temporary


def publish_result_files(dir_fd, files):
    for name, _ in files:
        try:
            existing = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(existing.st_mode):
            raise ValueError(f"result path is not a regular file: {name}")

    staged = []
    backups = {}
    created = []
    nonce = os.urandom(12).hex()
    committed = False
    try:
        for name, data in files:
            staged.append((name, stage_result_file(dir_fd, name, data)))
        # Keep at least one member of a previous pair visible throughout replacement.
        for name, temporary in staged:
            backup = f".{name}.{nonce}.bak"
            try:
                os.replace(name, backup, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
            except FileNotFoundError:
                pass
            else:
                backups[name] = backup
            os.replace(temporary, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
            if name not in backups:
                created.append(name)
        committed = True
    except BaseException as error:
        rollback_errors = 0
        for name in created:
            try:
                os.unlink(name, dir_fd=dir_fd)
            except FileNotFoundError:
                pass
            except OSError:
                rollback_errors += 1
        for name, backup in backups.items():
            try:
                os.replace(backup, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
            except OSError:
                rollback_errors += 1
        if rollback_errors:
            raise OSError(f"result publication rollback failed for {rollback_errors} path(s)") from error
        raise
    finally:
        for _, temporary in staged:
            try:
                os.unlink(temporary, dir_fd=dir_fd)
            except OSError:
                pass
        if committed:
            for backup in backups.values():
                try:
                    os.unlink(backup, dir_fd=dir_fd)
                except OSError:
                    pass


def write_report(work, report):
    result_name = f"{report['variant']}-w{report['workers']}.json"
    result = (json.dumps(report, indent=2) + "\n").encode()
    identity = {key: value for key, value in report.items() if key != "samples"}
    receipt = {"version": 1, "result_sha256": hashlib.sha256(result).hexdigest(), "identity": identity}
    receipt_bytes = (json.dumps(receipt, indent=2) + "\n").encode()
    dir_fd = open_results_dir(work, create=True)
    try:
        publish_result_files(dir_fd, [(result_name, result),
                                      (f"{report['variant']}-w{report['workers']}.receipt.json", receipt_bytes)])
    finally:
        os.close(dir_fd)
    return result_name


def saved_results(dir_fd):
    names = set(os.listdir(dir_fd))
    receipt_names = {name for name in names if name.endswith(".receipt.json")}
    result_names = sorted(name for name in names - receipt_names if name.endswith(".json"))
    if not result_names:
        raise ValueError("no measurement results")
    expected = {f"{name[:-5]}.receipt.json" for name in result_names}
    if receipt_names != expected:
        raise ValueError("result and receipt files do not match")
    # Older writers could stop after moving both files out of view.
    for name in names:
        backup = re.fullmatch(r"\.(.+\.json)\.[0-9a-f]{24}\.bak", name)
        if backup and backup[1] not in names:
            raise ValueError(f"missing result file with a saved backup: {backup[1]}")
    return result_names


def verify_report_inputs(work, inputs):
    dir_fd = open_results_dir(work)
    try:
        for name, expected in inputs.items():
            if hashlib.sha256(read_result_file(dir_fd, name)).hexdigest() != expected:
                raise ValueError(f"saved report input changed: {name}")
        if saved_results(dir_fd) != sorted(name for name in inputs if not name.endswith(".receipt.json")):
            raise ValueError("saved result set changed")
    finally:
        os.close(dir_fd)


def read_reports(work, *, inputs=None):
    dir_fd = open_results_dir(work)
    try:
        result_names = saved_results(dir_fd)
        records = []
        for name in result_names:
            raw = read_result_file(dir_fd, name)
            receipt_name = f"{name[:-5]}.receipt.json"
            receipt_raw = read_result_file(dir_fd, receipt_name)
            result_sha = hashlib.sha256(raw).hexdigest()
            if inputs is not None:
                inputs[name] = result_sha
                inputs[receipt_name] = hashlib.sha256(receipt_raw).hexdigest()
            receipt = parse_record(receipt_raw)
            if (not isinstance(receipt, dict) or type(receipt.get("version")) is not int or
                    receipt["version"] != 1 or not isinstance(receipt.get("identity"), dict) or
                    receipt.get("result_sha256") != result_sha):
                raise ValueError(f"result receipt mismatch in {name}")
            data = parse_record(raw)
            if not isinstance(data, dict):
                raise ValueError(f"invalid result record in {name}")
            identity = {key: value for key, value in data.items() if key != "samples"}
            if identity_json(receipt["identity"]) != identity_json(identity):
                raise ValueError(f"result identity mismatch in {name}")
            records.append((name, data))
        return records
    finally:
        os.close(dir_fd)


def validate_vmhwm(value, variant, page_size, *, require_isolation):
    if require_isolation and value is None:
        raise ValueError("A comparison requires separate VmHWM readings for every program and mode")
    if not valid_rss(value, page_size, limit=65_536) or value is None and variant != "edge":
        raise ValueError("invalid VmHWM reading or 64 MiB limit exceeded")


def print_summary(data, programs, modes):
    header = "median ms   IQR ms wait4 KiB VmHWM KiB median qq/ref"
    print("language  " + "  ".join(f"{mode + ' (paired by round)':>{len(header)}}" for mode in modes))
    print("          " + "  ".join([header] * len(modes)))
    qq = {(s["mode"], s["round"]): s["ns"] for s in data["samples"] if s["binary"] == "qq"}
    for name in programs:
        cells = []
        for mode in modes:
            samples = [s for s in data["samples"] if s["binary"] == name and s["mode"] == mode]
            med, iqr = median_iqr_ms(samples)
            peak = max(s["rss_kib"] for s in samples)
            observed = data["vmhwm_kib"][name][mode]
            ratio = "-"
            if name != "qq":
                pairs = (Fraction(qq[mode, s["round"]], s["ns"]) for s in samples)
                ratio = f"{float(median(pairs)):.6g}"
            cells.append(f"{med:9.3f} {iqr:8.3f} {peak:9} {observed or 'n/a':>9} {ratio:>13}")
        print(f"{name:8}  " + "  ".join(cells))


def print_preparation(prepared):
    print(f"prepared_host={prepared['host']['cpu_model']} {prepared['host']['system']}")
    print(f"compiler={prepared['qq_compiler']['version']} base={prepared['base']} "
          f"compiler_sha256={prepared['qq_compiler']['sha256']}")
    print(f"prod_o200k={prepared['prod_o200k']} test_o200k={prepared['test_o200k']}")
    print(f"qq_pretty_prod_o200k={prepared['qq_pretty_prod_o200k']}")
    print(f"o200k_tokenizer={prepared['tokenizer_version']}")
    for name, row in prepared["binaries"].items():
        if reference := row.get("reference_build"):
            origin = reference["origin"]
            build = origin["prepared_sha256"] if origin is not None else "unavailable"
            print(f"{name} reused reference donor={reference['donor_sha256']} original_build={build}")
