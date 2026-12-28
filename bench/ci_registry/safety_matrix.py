from cases import build_cases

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
    return [("safety_matrix", [
        "--both", "--strict", "--qq", c.qqc, "--selfhost", c.qq,
        "-k", "vec_ref", "-k", "explicit_record_prefix", "-k", "closure_initializer_",
        "-k", "compare_member_reflected_", "-j", "1",
    ])]
