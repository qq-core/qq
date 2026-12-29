# SPDX-License-Identifier: Apache-2.0
"""Read the reason of each retained check in the generated C11 reporter."""

from collections import Counter
import re

NUMBER = r"(0|[1-9][0-9]*)"
STRUCT = r"struct\{uint(8|16|32)_t reason,file;uint(16|32)_t line;\}"

# Generated literals use backslash escapes and stay on one physical line.
# Match comments in the same pass so a marker in a string cannot hide a call.
_DATA = re.compile(
    r'"[^"\\\n]*(?:\\.[^"\\\n]*)*"'
    r"|'[^'\\\n]*(?:\\.[^'\\\n]*)*'"
    r"|//[^\n]*|/\*[\s\S]*?\*/"
)
_CALL = re.compile(r"\bqq_(?:trap\(([23])\)|(idx|sl_len|[us](?:div|rem))\()")


def user_checks(source: str) -> dict[str, int]:
    """Count retained checks in generated C11, including direct calls in stripped builds."""
    sites = reason_counts(source)
    calls = Counter()
    for line in _DATA.sub(" ", source).splitlines():
        if line.startswith(("static inline ", "QQ_COLD static _Noreturn void qq_trap")):
            continue
        for reason, helper in _CALL.findall(line):
            calls[reason or helper] += 1
    return {
        "req": sites[2] + calls["2"],
        "ens": sites[3] + calls["3"],
        "idx": calls["idx"],
        "slice": calls["sl_len"],
        "div": sum(calls[name] for name in ("udiv", "urem", "sdiv", "srem")),
    }


def _rows(table: str, name: str) -> tuple[list[int], bool]:
    declaration, _, data = table.partition("\n")
    suffix = f" {name}[]={{"
    if not declaration.endswith(suffix) or not data:
        raise ValueError(f"Missing or empty C11 {name} table")
    kind = declaration.removesuffix(suffix)
    struct = re.fullmatch("static const " + STRUCT, kind) if name == "qq_sites" else None
    if struct:
        widths = (int(struct[1]), int(struct[1]), int(struct[2]))
        pattern = re.compile(r"\{" + ",".join([NUMBER] * 3) + r"\},")
    else:
        scalar = re.fullmatch(r"static const uint(8|16|32|64)_t", kind)
        if not scalar or name == "qq_sites" and scalar[1] == "64":
            raise ValueError(f"Invalid C11 {name} type")
        widths = (int(scalar[1]),)
        pattern = re.compile(NUMBER + ("ULL," if widths[0] == 64 else "U,"))
    values = []
    for row in data.splitlines():
        match = pattern.fullmatch(row)
        if not match or any(int(n) >= 1 << bits for n, bits in zip(match.groups(), widths)):
            raise ValueError(f"Invalid C11 {name} row: {row!r}")
        values.append(int(match[1]))
    return values, bool(struct)


def reason_counts(source: str) -> Counter[int]:
    start = re.search(r"^(?:QQ_COLD _Noreturn )?void qq_fail\(uint32_t id\)\{", source, re.M)
    if not start:
        return Counter()
    body, *tail = re.split(r"^#endif$", source[start.end():], maxsplit=1, flags=re.M)
    if not tail or not body.endswith("exit(1);}\n"):
        raise ValueError("Incomplete C11 trap reporter")

    # File labels can themselves contain table names or fragments of C.
    reasons = re.search(r"^static const uint(8|16)_t reasons\[\]=\{([0-9,]+),\};\n", body, re.M)
    if not reasons:
        raise ValueError("Missing C11 trap reason table")
    offsets = reasons[2].split(",")
    limit = 1 << int(reasons[1])
    if len(offsets) > 256 or any(not re.fullmatch(NUMBER, n) or int(n) >= limit for n in offsets):
        raise ValueError("Invalid C11 trap reason offsets")
    tables, sep, reporter = body[reasons.end():].partition("const char *text=(const char*)labels;\n")
    *blocks, rest = tables.split("};\n")
    if not sep or rest or len(blocks) not in (1, 2):
        raise ValueError("Incomplete C11 trap tables")
    sites, wide = _rows(blocks[-1], "qq_sites")
    runs = _rows(blocks[0], "qq_runs")[0] if len(blocks) == 2 else []
    if bool(runs) != ("qq_runs[" in reporter):
        raise ValueError("C11 trap run table and reporter disagree")
    highest = len(offsets) - 1
    if wide:
        if runs or "reasons[qq_sites[id].reason]" not in reporter:
            raise ValueError("Invalid C11 struct trap reporter")
        counts = Counter(sites)
    else:
        # The emitter uses the minimum number of bits for the highest reason.
        mask = (1 << max(1, highest.bit_length())) - 1
        if f"reasons[row&{mask}U]" not in reporter:
            raise ValueError("Invalid packed C11 trap reason mask")
        if runs:
            counts = _run_counts(reporter, runs, len(sites), mask)
        elif "row=qq_sites[id];" in reporter:
            counts = Counter(value & mask for value in sites)
        else:
            raise ValueError("Missing packed C11 trap site lookup")
    if max(counts) != highest:
        raise ValueError("C11 trap sites and reason table disagree")
    return counts


def _run_counts(reporter: str, runs: list[int], end: int, mask: int) -> Counter[int]:
    shift = re.search(r"qq_runs\[mid\]>>([1-9][0-9]*)\)", reporter)
    if not shift or f"hi={len(runs)}U;" not in reporter or "row=(uint32_t)qq_runs[lo];" not in reporter:
        raise ValueError("Invalid C11 trap run lookup")
    index_shift = int(shift[1])
    if not mask.bit_length() < index_shift <= 32:
        raise ValueError("Invalid C11 trap run index shift")
    counts = Counter()
    for packed in reversed(runs):
        start = packed >> index_shift
        if not 0 <= start < end:
            raise ValueError("Invalid C11 trap run range")
        counts[packed & mask] += end - start
        end = start
    if end:
        raise ValueError("The first C11 trap run misses site zero")
    return counts


def check_reason_counts(data: bytes, expected: dict[int, int]) -> None:
    counts = reason_counts(data.decode())
    if counts != expected:
        raise AssertionError((counts, expected))


def check_invalid_table(data: bytes, old: bytes, new: bytes) -> None:
    changed = data.replace(old, new, 1)
    if changed == data:
        raise AssertionError("C11 trap fixture did not change")
    try:
        reason_counts(changed.decode())
    except ValueError:
        return
    raise AssertionError("Invalid C11 trap table produced a reason count")
