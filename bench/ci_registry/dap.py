import shutil


def suites(c):
    checks = [
        ("test_dap_adapters", [*c.sh, "--fixtures-only"]),
        ("test_posix_child", c.both),
    ]
    if shutil.which("readelf"):
        for suite in ("test_dap_dwarf", "test_dap_receiver", "test_dap_blocks"):
            checks.append((suite, [*c.sh, "--inspect-only"]))
    return checks
