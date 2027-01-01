from . import DIGEST_TARGETS


def suites(c):
    return [
        ("crypto_oracle", [*c.both, "--targets", DIGEST_TARGETS]),
        ("fuzz_tier3_parsers", [*c.sh, "--quick", "--fail-on-findings", "--jobs", "2"]),
        ("fuzz_wave2b_proto", [*c.sh, "--quick", "--fail-on-findings"]),
        ("test_cond_wait_timeout", c.both),
        ("test_async_timer_window", [*c.both, "--virtual-clock"]),
        ("test_dir_limits", c.sh),
        ("test_fs_at_setgid", c.both),
        ("test_fs_exec_modes", [*c.sh, "--targets", "native,x86_64-linux,interp,wasm32,aarch64-linux,riscv64-linux"]),
        ("test_fs_traversal", c.both),
        ("test_gzip_streaming_stage0", c.both),
        ("test_http_connection_qq_fixtures", c.fixture("http_connection")),
        ("test_json_objiter_qq_fixtures", c.fixture("json")),
        ("test_kv_recovery", c.sh),
        ("test_poll_fds", c.both),
        ("test_process_capture", c.sh),
        ("test_reactor", [*c.sh, "--stage0-native-qqc", c.qqc,
                          "--targets", "x86_64-linux", "aarch64-linux", "riscv64-linux"]),
        ("test_serde_map_layout", c.both),
        ("test_sigpipe", [*c.both, "--targets", "native,x86_64-linux,aarch64-linux,riscv64-linux"]),
        ("test_stdlib_inline", c.both),
        ("test_verify_stdlib", c.sh),
        ("test_verify_stdlib_inventory", []),
        ("test_intrinsic_dispatch", c.both),
        ("test_sys_stdlib", c.sh),
        ("test_torture_stdlib", []),
        ("test_tcp_deadline_window", c.both),
        ("test_tls_native_parity", c.both),
        ("test_tls_webpki", [*c.sh, "--target", "x86_64-linux"]),
    ]
