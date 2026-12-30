import shutil


def suites(c):
    checks = [
        ("test_qq_profile", []),
        ("test_profile_compare", []),
        ("test_profile_events", c.sh),
        ("test_profile_linux", (*c.sh, "Records", "Symbols")),
        ("test_profile_macho", c.sh),
        ("test_cli_profile", c.sh),
    ]
    if shutil.which("readelf") and shutil.which("addr2line"):
        checks.append(("test_profile_elf", c.sh))
    return checks
