from mir_driver import PILOT, ROOT, case_names, declared_tests

from . import Variant, _MIN_SUITES


def _test_files(folder, required, *patterns, include=None):
    missing = required.copy()
    for path in sorted({p for pattern in patterns for p in (ROOT / folder).glob(pattern)}):
        name, file = path.stem.removesuffix("_test"), path.relative_to(ROOT).as_posix()
        if (include is None or include(name, file)) and next(case_names(path), None) is not None:
            missing.discard(name)
            yield name, file
    if missing:
        raise ValueError(f"missing compiler test suites in {folder}: {sorted(missing)}")


def _batches(files, limit):
    count = (len(files) + limit - 1) // limit
    for i in range(count):
        yield files[i::count]


def suites(c):
    execute = (*c.sh, "--require-execution")
    arrays = "test_mirv2_c11_arrays"
    jobs = [
        ("test_mir_abi", execute),
        ("test_mir_wasm", c.sh),
        ("test_mir_bridge", execute),
        ("test_mir_native_arg_homes", c.sh),
        ("test_mir_x64_stack_forward", execute),
        ("test_mir_x64_sequence", execute),
        ("test_mir_x64_spills", c.sh),
        ("test_mir_x64_traps", c.sh),
        ("test_mirv2_c11", c.sh),
        (arrays, (*c.sh, "--profile", "checked")),
        (f"{arrays}_release", Variant(arrays, (*c.sh, "--profile", "release"), lambda: None)),
    ]
    if len(jobs) < _MIN_SUITES["mir_abi"]:
        raise ValueError("incomplete MIR ABI suites")
    # Larger compiler suites need room for a separate verified build per file.
    groups = (
        (PILOT, "mir_*_test.qq", "test_shared_", 10, {"mir_entry", "mir_abi", "mir_coalesce"}),
        ("selfhost/mir2", "*_test.qq", "test_shared_mir2_", 10, {"verify"}),
        ("selfhost/src", "mirv2_*_test.qq", "test_shared_", 6,
         {"mirv2_bridge", "mirv2_c11", "mirv2_c11_invoke", "mirv2_rv_target"}),
        ("selfhost/src", "a64_*_test.qq", "test_shared_", 6, {"a64_asm_range", "a64_fixup", "a64_load"}),
        ("selfhost/src", "verify_mc_thumb*_test.qq", "test_", 6, {"verify_mc_thumb", "verify_mc_thumb_stack"}),
    )
    # The direct burndown and x64 cmov suites already run these release drivers.
    covered = {"selfhost/src/verify_mc_x64_cmov_test.qq", "selfhost/src/verify_x64_decode_test.qq"}
    jobs.append(("test_shared_mir", c.both))
    for folder, pattern, prefix, limit, required in groups:
        options = () if folder == PILOT else ("--verify-output",)
        files = list(_test_files(folder, required, pattern))
        for batch in _batches(files, limit):
            names, paths = zip(*batch)
            covered.update(paths)
            label = "mir_typed_abi" if folder == PILOT and "mir_abi" in names else names[0]
            args = (*c.both, *options, "--tests-only", *paths)
            jobs.append((prefix + label, Variant("test_shared_mir", args, lambda: None)))
    minimum = {"cgen": 2}
    roots = {*minimum, "agg_eq", "mir_bridge", "mir_bridge_cfg", "mir_bridge_receiver_x64",
             "rv32_result", "serve_inc_chk", "word_ranges", "verify_elf_layout", "verify_mc_a64", "x64_opt2"}
    def direct(name, file):
        if file in covered:
            return False
        if name in minimum:
            return len(declared_tests(ROOT / file)) >= minimum[name]
        return name in roots or name.startswith(("pe_", "verify_", "x64_"))
    files = [p for _, p in _test_files("selfhost/src", roots, "*_test.qq", "verify_*.qq", include=direct)]
    # Spread costly compiler builds across jobs, with at most eight drivers per timeout.
    for index, batch in enumerate(_batches(files, 8)):
        args = (*c.sh, "--direct-tests", *batch)
        jobs.append((f"test_compiler_drivers_{index}", Variant("test_shared_mir", args, lambda: None)))
    return jobs
