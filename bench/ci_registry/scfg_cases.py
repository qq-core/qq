from . import Variant


def suites(c):
    pair = c.pair
    groups = 4
    script = "test_scfg_stdlib_cutover"

    def job(*args):
        return Variant(script, (*pair, *args), lambda: None)

    return [
        (script, (*pair, "--callers-only")),
        ("test_scfg_apps_cutover", pair),
        ("test_scfg_cutover_imports", job("--imports-only", "main")),
        ("test_scfg_cutover_c11", job("--imports-only", "c11")),
        ("test_scfg_cutover_mir", job("--imports-only", "mir")),
        *((f"{script}_{i}", job("--sdk-part", str(i), str(groups))) for i in range(1, groups + 1)),
        *((name, pair) for name in (
            "test_scfg_catch_discard", "test_scfg_coalesce_assign", "test_scfg_cutover_gate", "test_scfg_erased",
            "test_scfg_erased_calls", "test_scfg_format_retention", "test_scfg_globals",
            "test_scfg_iter_moves", "test_scfg_loop_invariants", "test_scfg_match_moves",
            "test_scfg_nested_operands", "test_scfg_owned_captures", "test_scfg_receiver_global",
            "test_scfg_scalar_fields", "test_scfg_temporary_view_diagnostic", "test_scfg_unpack_replacement",
        )),
        *((name, c.sh) for name in (
            "test_scfg_inferred_close", "test_scfg_named_local_view",
            "test_scfg_postconditions", "test_scfg_view_descriptor",
        )),
    ]
