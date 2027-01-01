from cases import build_cases

from . import Variant

REQUIRED_CASES = {
    "s11_vec_ref_oob", "s11_vec_ref_mut_oob", "vec_ref_const", "vec_ref_growth",
    "vec_ref_mut_pop", "vec_ref_owner", "vec_ref_mut_const_receiver",
    "explicit_record_prefix", "explicit_record_prefix_spacing",
    "closure_initializer_origin", "closure_initializer_generic_alias",
    "closure_initializer_incompatible_arms", "closure_initializer_capture_bounds",
    "compare_member_reflected_kind", "compare_member_reflected_item",
    "compare_member_reflected_incompatible", "compare_member_reflected_logic_operand",
    "compare_member_reflected_unknown", "compare_member_reflected_live_error",
}


def suites(c):
    missing = REQUIRED_CASES - {case.name for case in build_cases()}
    if missing:
        raise ValueError(f"missing strict safety matrix fixtures {sorted(missing)}")
    both = ("--both", "--strict", "--qq", c.qqc, "--selfhost", c.qq)
    origins = (*both, "-k", "retaining_call_origin_", "-j", "1")
    return [
        ("fuzz_soundness", [*c.both, "--quick", "--jobs", "2", "--no-minimize", "--json-out", str(c.report)]),
        ("safety_report", [*c.both, "--seed-checks-only"]),
        ("test_array_slice_escape", c.pair),
        ("test_audit_tcb", c.sh),
        ("test_bool_enum_arith", c.pair),
        ("test_closure_indirection", c.pair),
        ("test_cmp_eval_order_soundness", c.pair),
        ("test_global_init_safety", c.pair),
        ("test_lvalue_const_assign", c.pair),
        ("test_method_ptr_getter", c.pair),
        ("test_pointer_slice_bounds", c.sh),
        ("test_ptr_field_borrow", c.pair),
        ("test_ptr_minmax_assign", c.pair),
        ("test_return_cleanup", c.both),
        ("test_safety_oracle_process", ()),
        ("test_self_rebind_safety", c.pair),
        ("test_warn_leaks", c.both),
        ("safety_matrix", [
            *both, "-k", "vec_ref", "-k", "explicit_record_prefix", "-k", "closure_initializer_",
            "-k", "compare_member_reflected_", "-j", "1",
        ]),
        ("safety_matrix_retaining_origin", Variant("safety_matrix", origins, lambda: None)),
        ("test_shared_field_calls", c.sh),
    ]
