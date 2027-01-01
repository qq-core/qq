import shutil

from . import Variant


def suites(c):
    if not (shutil.which("g++") or shutil.which("clang++")):
        raise ValueError("test_emit_header_field_names requires g++ or clang++")
    rows = [
        ("test_c11_float_compare", c.both),
        ("test_callback_input_diagnostics", c.both),
        ("test_clang_plan", c.sh),
        ("test_coalesce_assign_move", c.pair),
        ("test_coalesce_assign_view", c.pair),
        ("test_effect_guards", c.both),
        ("test_elem_field_close", c.pair),
        ("test_emit_header_field_names", c.both),
        ("test_err_payload", [c.qqc, c.qq]),
        ("test_err_runtime", [c.qqc, c.qq]),
        ("test_incr_cache", c.both),
        ("test_indirect_named_arguments", c.both),
        ("test_nonopt_coalesce_assign", c.pair),
        ("test_split_fnptr", c.both),
        ("test_branch_peer_inference", c.both),
        ("test_branch_literal_peers", c.both),
        ("test_recursive_branch_returns", c.both),
        ("test_callable_contracts", c.both),
        ("test_closure_callable_headers", c.both),
        ("test_const_owner_place_diagnostics", c.pair),
        ("test_diverging_return", c.both),
        ("test_e134_binding_diagnostics", c.pair),
        ("test_global_init_callback_effects", c.pair),
        ("test_readonly_fields", c.both),
        ("test_sigs_callable_effects", c.both),
        ("test_specialization_arity", c.both),
        ("test_generic_type_qualification", c.both),
        ("test_diag_deferred_close", c.sh),
        ("test_diag_deferred_projection", c.sh),
        ("test_diag_managed_use", c.sh),
        ("test_err_contract_order", c.both),
        ("test_generic_parameter_names", c.both),
        ("test_indexed_owner_reads", c.sh),
        ("test_scoped_capture_cleanup", c.sh),
        ("test_stage0_globals", ["--qqc", c.qqc]),
        ("test_zero_valid_decl", c.both),
        ("test_core_unsafe", [*c.both, "--sanitize"]),
        ("check_sync_gate", c.both),
        ("test_sync_guard_contract", c.both),
    ]
    if shutil.which("cbmc") and shutil.which("z3"):
        # Each compiler uses one runner slot and has its own timeout.
        script = "check_core_slots"
        rows.append((script, ("--qqc", c.qqc, "--compiler", "qqc", "--jobs", "1")))
        args = (*c.sh, "--compiler", "qq", "--jobs", "1")
        rows.append(("check_core_slots_qq", Variant(script, args, lambda: None)))
    return rows
