def suites(c):
    paired = (
        "test_scfg_coalesce_assign", "test_scfg_cutover_gate", "test_scfg_erased",
        "test_scfg_erased_calls", "test_scfg_format_retention", "test_scfg_globals",
        "test_scfg_iter_moves", "test_scfg_loop_invariants", "test_scfg_match_moves",
        "test_scfg_nested_operands", "test_scfg_owned_captures", "test_scfg_receiver_global",
        "test_scfg_scalar_fields", "test_scfg_temporary_view_diagnostic",
    )
    selfhost = (
        "test_scfg_catch_discard", "test_scfg_inferred_close", "test_scfg_named_local_view",
        "test_scfg_postconditions", "test_scfg_unpack_replacement", "test_scfg_view_descriptor",
    )
    return [(name, c.pair) for name in paired] + [(name, c.sh) for name in selfhost]
