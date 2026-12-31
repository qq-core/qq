import shutil

from validate_bins import _objdump_cmd


def profile_tools() -> tuple[bool, bool]:
    if not shutil.which("readelf"):
        return False, False
    return bool(shutil.which("addr2line")), bool(shutil.which(_objdump_cmd()))


def suites(c, *, tools=None):
    checks = [
        ("test_qq_profile", []),
        ("test_profile_compare", []),
        ("test_profile_events", c.sh),
        ("test_profile_linux", (*c.sh, "Records", "Symbols")),
        ("test_profile_macho", c.sh),
        ("test_cli_profile", c.sh),
    ]
    elf, frames = profile_tools() if tools is None else tools
    if elf:
        checks.append(("test_profile_elf", c.sh))
    if frames:
        checks.append(("test_profile_paths", c.sh))
    return checks
