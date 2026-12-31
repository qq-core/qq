from mir_driver import PILOT, ROOT, case_names

from . import Variant


def _test_files(folder, required, *patterns):
    missing = required.copy()
    for path in sorted({p for pattern in patterns for p in (ROOT / folder).glob(pattern)}):
        if next(case_names(path), None) is not None:
            name = path.stem.removesuffix("_test")
            missing.discard(name)
            yield name, path.relative_to(ROOT).as_posix()
    if missing:
        raise ValueError(f"missing compiler test suites in {folder}: {sorted(missing)}")


def suites(c):
    groups = (
        (PILOT, "mir_*_test.qq", "test_shared_", {"mir_entry", "mir_abi", "mir_coalesce"}),
        ("selfhost/mir2", "*_test.qq", "test_shared_mir2_", {"verify"}),
        ("selfhost/src", "mirv2_*_test.qq", "test_shared_", {"mirv2_bridge", "mirv2_c11", "mirv2_c11_invoke"}),
        ("selfhost/src", "a64_*_test.qq", "test_shared_", {"a64_asm_range", "a64_fixup", "a64_load"}),
    )
    jobs = [("test_shared_mir", c.both)]
    for folder, pattern, prefix, required in groups:
        options = () if folder == PILOT else ("--verify-output",)
        for name, file in _test_files(folder, required, pattern):
            label = "mir_typed_abi" if name == "mir_abi" and folder == PILOT else name
            args = (*c.both, *options, "--tests-only", file)
            jobs.append((prefix + label, Variant("test_shared_mir", args, lambda: None)))
    roots = {"agg_eq", "cgen_self", "mir_bridge", "mir_bridge_cfg", "mir_bridge_receiver_x64",
             "rv64_ctz_branch", "serve_inc_chk", "word_ranges", "verify_mc_thumb", "verify_elf_layout", "verify_mc_a64"}
    # The direct burndown and x64 cmov suites already run these release drivers.
    covered = {"selfhost/src/verify_mc_x64_cmov_test.qq", "selfhost/src/verify_x64_decode_test.qq"}
    files = [file for name, file in _test_files("selfhost/src", roots, "*_test.qq", "verify_*.qq")
             if name in roots or name.startswith("verify_") and file not in covered]
    # Spread costly compiler builds across jobs, with at most eight drivers per timeout.
    batches = (len(files) + 7) // 8
    for index in range(batches):
        args = (*c.sh, "--direct-tests", *files[index::batches])
        jobs.append((f"test_compiler_drivers_{index}", Variant("test_shared_mir", args, lambda: None)))
    return jobs
