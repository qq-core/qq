from . import Variant


def suites(c):
    opts = (*c.sh, "--target", "x86_64-linux", "--require-runner")
    return [("test_x64_match_cleanup", Variant("test_native_match_cleanup", opts, lambda: None))]
