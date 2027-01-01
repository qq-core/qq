"""Model the C11 runtime and check each generated slot operation with CBMC."""
from concurrent.futures import ThreadPoolExecutor
from itertools import product
import json
from pathlib import Path
import re
import tempfile

from check_sync_gate_interleavings import check as check_gate_pair
from check_sync_gate_interleavings import install_copy_model
from torture_output import run_cmd, std_path

# The host builtins are opaque to some CBMC releases. Snapshot before
# storing to model rotation. Stage 0 also moves 24-byte arena descriptors.
COPY = """static void *slot_move(void *dst, const void *src, size_t n) {
 unsigned char b[24];
 __CPROVER_assert(n<=sizeof b, "bounded host copy");
 for (size_t i=0;i<n;i++) b[i]=((const unsigned char *)src)[i];
 for (size_t i=0;i<n;i++) ((unsigned char *)dst)[i]=b[i];
 return dst;
}
static void *slot_copy(void *dst, const void *src, size_t n) {
 uintptr_t a=(uintptr_t)dst, b=(uintptr_t)src;
 __CPROVER_assert((a<b ? b-a : a-b)>=n, "disjoint memcpy");
 return slot_move(dst,src,n);
}
#define memcpy slot_copy
#define memmove slot_move"""
TRAP = """static _Noreturn void qq_trap(uint32_t c) {
 __CPROVER_assert(0, "unexpected trap");
 __CPROVER_assume(0);
}"""


# In one thread, load and compare-exchange see the actual current word.
# The emitted gate code still decides whether to admit, retry or seal.
ATOMIC_WORD = """static uint64_t word_load(uint64_t address) {
 return *(const uint64_t *)(uintptr_t)address;
}
static uint64_t word_compare(uint64_t address, uint64_t expected, uint64_t desired) {
 uint64_t *p=(uint64_t *)(uintptr_t)address;
 uint64_t old=*p;
 if (old==expected) *p=desired;
 return old;
}
#define qq_at_ld(p) word_load(p)
#define qq_cas(p,e,d) word_compare(p,e,d)
"""


def model(text, name):
    text = install_copy_model(text, COPY)
    text, traps = re.subn(r"^QQ_COLD static _Noreturn void qq_trap\(uint32_t c\) ?\{.*\}$",
                          TRAP, text, flags=re.M)
    if traps != 1 or "qq_trap(1)" not in text or text.count('QQ_SYM("nondet_uint")') != 1:
        raise ValueError("unrecognized C11 runtime or missing assertion")
    if name == "vector_exchange" and "QQ_EXTENT(" in text:
        # The emitter can place either extent definition before or after the extern.
        # Model both in place so CBMC checks every size, including the unknown size zero.
        symbol = re.search(r'^extern uint64_t (\w+)\(void\) QQ_SYM\("nondet_uint"\);$', text, re.M)
        if not symbol:
            raise ValueError("unrecognized C11 extent query")
        text, definitions = re.subn(r"^#define QQ_EXTENT\(p\) .+$",
                                    f"#define QQ_EXTENT(p) ((void)(p), {symbol[1]}())", text, flags=re.M)
        if definitions != 2:
            raise ValueError("expected C11 builtin and fallback extent definitions")
    if name == "gate_word":
        text, atomic = re.subn(r'^extern .*QQ_SYM\("nondet_uint"\);$',
                               lambda m: ATOMIC_WORD + m[0], text, flags=re.M)
        if atomic != 1 or any(text.count(op + "(") < 3 for op in ("qq_at_ld", "qq_cas")):
            raise ValueError("unrecognized C11 gate operations")
    return re.sub(r"signal\(SIGPIPE, ?SIG_IGN\);", "", text)


def check(folder, qq, flags, name, source, *, zero_window=False):
    def run(*cmd):
        rc, out, err, expired = run_cmd(list(map(str, cmd)), 90, folder)
        if rc or expired or err:
            raise ValueError(f"{name} exit={rc} timeout={expired}\n{out[-2000:]}{err}")
        return out

    (folder / "main.qq").write_text(source, encoding="utf-8")
    run(qq, "build", "-t", "c11", "--release", *flags, "-o", "driver.c", "main.qq")
    gate = name == "gate_word"
    c = model((folder / "driver.c").read_text(encoding="utf-8"), name)
    (folder / "model.c").write_text(c, encoding="utf-8")
    # Arena and writer setup can copy 24-byte descriptors.
    # Require the unwinding assertion for every loop.
    unwind = ("--unwind", "9" if zero_window else "26" if name == "arena" else "18")
    append = name.startswith("append_")
    exchange = name.endswith("_exchange")
    if append or gate or exchange:
        steps = "3" if gate else "5" if exchange else "10"
        unwind = ("--unwind", steps, "--unwindset", "slot_move.0:26,slot_move.1:26")
    # SAT avoids long array reasoning for symbolic permutations and heap copies.
    sat = append or exchange or name in (
        "reverse", "rotate", "owner_rotate", "padded_copy", "keys_f32", "keys_f64", "arena",
    )
    solver = () if gate or zero_window or sat else ("--z3",)
    if append or name == "vector_exchange":
        # Stage 0 keeps writer and vector slots in frames larger than CBMC's 64-byte default.
        solver = ("--max-field-sensitivity-array-size", "256")
    data = json.loads(run("cbmc", "model.c", *unwind, "--unwinding-assertions",
                          "--memory-leak-check", "--bounds-check", "--pointer-check", "--pointer-overflow-check",
                          "--div-by-zero-check", "--signed-overflow-check", *solver, "--slice-formula", "--json-ui"))
    results = [p for row in data for p in row.get("result", [])]
    if ([row["cProverStatus"] for row in data if "cProverStatus" in row] != ["success"]
            or not any(p["description"] == "unexpected trap" for p in results)
            or any(p["status"] != "SUCCESS" for p in results)
            or any("no body for function" in row.get("messageText", "") and
                   "nondet_uint" not in row["messageText"] for row in data)):
        raise ValueError(f"incomplete bounded proof of {name}")
    return len(results)


def run_proofs(compilers, cases, zero_cases, jobs):
    std = Path(std_path())
    modules = {name: (std / name).read_bytes() for name in ("_core_unsafe.qq", "_bit_repr.qq")}

    def prove(job):
        (compiler, flags), (name, source) = job
        # The emitters and solver use fixed filenames. Give each proof its own directory.
        with tempfile.TemporaryDirectory(prefix="qq_slot_case_") as tmp:
            folder = Path(tmp)
            for filename, data in modules.items():
                (folder / filename).write_bytes(data)
            if name == "gate_pair":
                count = check_gate_pair(folder, compiler, flags, COPY)
            else:
                count = check(folder, compiler, flags, name, source, zero_window=name in zero_cases)
            return f"PASS {compiler.name} {name} with {count} checked properties"

    # Report in the same order regardless of which solver finishes first.
    with ThreadPoolExecutor(jobs) as pool:
        for result in pool.map(prove, product(compilers, cases)):
            print(result, flush=True)
