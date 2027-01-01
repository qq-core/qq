import shutil


def suites(c):
    coverage = ("test_coverage", "test_cli_coverage", "test_coverage_sdk")
    rows = [(name, (*c.sh, "--std", "std")) for name in coverage]
    rows.append(("test_dap_adapters", [*c.sh, "--fixtures-only"]))
    rows.append(("test_posix_child", c.both))
    if shutil.which("readelf"):
        for suite in ("test_dap_dwarf", "test_dap_receiver", "test_dap_blocks"):
            rows.append((suite, [*c.sh, "--inspect-only"]))

    checks = (
        "test_dx_callback_effects",
        "test_dx_commas",
        "test_dx_handler_indent",
        "test_dx_locations",
        "test_dx_match",
        "test_dx_postconditions",
        "test_dx_private_fields",
        "test_dx_queries",
        "test_dx_sdk",
        "test_branch_error_recovery",
        "test_closure_statement_line",
        "test_diag_borrow_timeline",
        "test_diag_timeline",
        "test_dx_match_constant",
        "test_e123_close_locations",
        "test_e132_operand_locations",
        "test_empty_branch_hint",
        "test_fstr_interpolation_end",
        "test_let_else_fix",
        "test_lex_escape_recovery",
        "test_mixed_catch_diagnostic",
        "test_catch_payload_binding",
        "test_parser_hints",
        "test_for_header_recovery",
        "test_multiline_logic",
        "test_record_slot_locations",
        "test_spaced_record_literals",
    )
    rows.extend((name, c.both) for name in checks)
    return rows
