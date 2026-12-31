from .shared_mir import _variants


def suites(c):
    required = {"verify_mc_thumb", "verify_mc_thumb_stack"}
    return _variants(c, "selfhost/src", "verify_mc_thumb*_test.qq", "test_", required, ("--verify-output",))
