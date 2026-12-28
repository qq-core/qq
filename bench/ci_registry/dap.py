import shutil


def suites(c):
    checks = [("test_dap_adapters", [*c.sh, "--fixtures-only"])]
    if shutil.which("readelf"):
        checks.append(("test_dap_dwarf", [*c.sh, "--inspect-only"]))
    return checks
