"""Checked module replay for AArch64 and RISC-V Linux release builds."""


def suites(c):
    return [("test_mod_cache_build_elf", c.sh)]
