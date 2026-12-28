def suites(c):
    return [("test_rv32_raw_optional", (*c.sh, "--require-emu"))]
