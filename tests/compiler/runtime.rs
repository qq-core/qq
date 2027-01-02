use crate::common::{TempDir, compile_src, run_all_backends};
use qq::backend::c11;
use qq::interp;
use std::process::Command;

mod driver;

#[test]
fn all_initialized_zero_sized_global_keeps_addressable_storage() {
    let src = "\
struct Z: pad byte[0]
mut G Z = Z{}
main() uint uses state:
 p = &G
 if (p as uint) != 0: 1 else: 0
";
    let dir = TempDir::new("global_zst");
    dir.write("main.qq", src);
    let result = Command::new(env!("CARGO_BIN_EXE_qqc"))
        .current_dir(&dir.0)
        .env("QQ_STD", concat!(env!("CARGO_MANIFEST_DIR"), "/std"))
        .args(["build", "-t", "c11", "-o", "main.c", "main.qq"])
        .output().expect("run Stage 0 C11 build");
    assert!(result.status.success(), "{}", String::from_utf8_lossy(&result.stderr));
    let c_src = std::fs::read_to_string(dir.0.join("main.c")).expect("read emitted C11");
    assert!(c_src.contains("uint8_t qq_globals[16];"), "missing ZST backing storage");
    let bin = dir.0.join("main");
    c11::compile_c_to_bin(&c_src, &bin, "0").expect("compile emitted C11");
    let run = Command::new(&bin).output().expect("run emitted C11");
    assert_eq!(run.status.code(), Some(1), "{:?}", run);
}

#[test]
fn empty_array_views_keep_the_field_address() {
    let src = "\
struct Tag:
struct Row: n uint,anchor Tag,tags Tag[2],tail uint
at(a const []Tag,p const *Tag) bool uses mem: a.ptr==p && &a[0]==p
main() uint uses mem:
 r Row
 if r.tags.ptr==&r.anchor&&at(r.tags,&r.anchor)&&at(r.tags[1..],&r.anchor): 1 else: 0
";
    let (_, _, p) = compile_src(src).unwrap();
    run_all_backends("empty_array_views", &p, 1, None);
}

#[test]
fn test_driver_checks_exit_status() {
    let dir = TempDir::new("test_exit");
    dir.write("exits.qq", r#"stop() uses io: exit(271)
test "direct": exit(7)
test "nested": stop()
test "zero": exit(0)
test "wrapped": exit(256)
test "normal" { puts("a\r\nb\rc"); eputs("x\ny\r") }
"#);
    for args in [&["-t", "interp"][..], &["-t", "native"], &["--diff"]] {
        let result = std::process::Command::new(env!("CARGO_BIN_EXE_qqc")).current_dir(&dir.0)
            .args(["test", "--json", "--fail-only"]).args(args).arg("exits.qq").output().unwrap();
        let out = String::from_utf8(result.stdout).unwrap();
        assert_eq!(result.status.code(), Some(1), "{args:?}: {out}");
        assert_eq!(out.lines().count(), 1, "{args:?}: {out}");
        assert!(out.contains("exit=7") && out.contains("exit=15") && out.contains("\"passed\":3,\"failed\":2"), "{args:?}: {out}");
    }
}

#[test]
fn c_allocation_and_socket_calls() {
    let (_, _, p_c) = compile_src("main() uses alloc mem io net:\n p = alloc(8)\n q = realloc(p, 16)\n _ = write_fd(1, q, 0)\n fd = 0 as int\n ev = 1\n re = 0\n _ = poll_fds(&fd, &ev, &re, 1, 5000000000 as int)\n free(q)\n").unwrap();
    let cs = c11::emit_c(&p_c, p_c.main_fn, false);
    assert!(cs.contains("static inline uint8_t *qq_realloc("), "realloc must not have QQ_MALLOC");
    assert!(cs.contains("ti < 0 ? -1 : ti > INT32_MAX ? INT32_MAX : (int)ti"), "poll_fds must clamp timeout");
    assert!(cs.contains("signal(SIGPIPE, SIG_IGN)"), "standalone writes must tolerate broken pipes");
    let lib = c11::emit_c(&p_c, None, false);
    assert!(lib.contains("MSG_NOSIGNAL") && lib.contains("ENOTSOCK"), "library writes preserve host SIGPIPE");
}

#[test]
fn c11_binary_stdio_is_executable_only() {
    let read_src = "main() int uses io:\n data byte[1]\n trust { read_fd(0, &data[0], 1) }\n";
    let write_src = "main() int uses io:\n data byte[1]\n data[0]='x'\n trust { write_fd(1, &data[0], 1) }\n";
    let numeric_src = "main() uses io:\n print_f(-0.5)\n";
    let fallible_src = "main()!oops:\n fail oops\n";
    let quiet_src = "main() int:\n 0\n";
    for (src, input, output) in [
        (read_src, true, false), (write_src, false, true), (numeric_src, false, true),
        (fallible_src, false, true), (quiet_src, false, false),
    ] {
        let (_, _, mir) = compile_src(src).unwrap();
        let unit = c11::emit_c(&mir, None, false);
        let helper = "void qq_enable_binary_stream(";
        assert!(!unit.contains(helper));
        let entry = mir.main_fn.unwrap();
        let app = c11::emit_c(&mir, Some(entry), false);
        assert_eq!(app.contains(helper), input || output);
        if let Some(h) = app.find(helper) {
            assert!(h < app.find(" qq_f0(").unwrap());
        }
        let stdin = "qq_enable_binary_stdin();";
        let setup_output = "qq_enable_binary_output();";
        let main = &app[app.find("int main(").unwrap()..];
        assert_eq!(main.contains(stdin), input);
        assert_eq!(main.contains(setup_output), output);
        for report in [c11::emit_c(&mir, Some(entry), true), c11::emit_test_driver_c(&mir, &[entry])] {
            assert_eq!(report.contains(helper), input);
            assert_eq!(report.contains(stdin), input);
            assert!(!report.contains(setup_output));
            assert!(report.contains("_setmode(_fileno(stdout), _O_BINARY)"));
        }
    }
}

#[test]
fn c11_address_helpers_follow_lowered_operations() {
    let emit = |src| {
        let (_, _, mir) = compile_src(src).unwrap();
        c11::emit_c(&mir, mir.main_fn, false)
    };
    let zero = emit("main() uint uses mem:\n a byte[2]\n p=a.ptr\n _=p+1\n *(p+0) as uint\n");
    assert!(!zero.contains("qq_ptr_") && !zero.contains("QQ_EXTENT") && !zero.contains("qq_add_scaled"));
    let sub = emit("main() uint uses mem:\n a byte[2]\n p=&a[1]\n *(p-1) as uint\n");
    assert!(sub.contains("*qq_ptr_add(") && sub.contains("*qq_ptr_sub("));
    let scaled = emit("compute(a *uint,n uint) uint uses mem:
 v=0
 for i..n: v=v+(*(a+(i<<3))*5+1)
 v
main() uint uses mem:
 x uint[2]=[2,3]
 compute(x.ptr,x.len)
");
    assert!(scaled.contains("#define QQ_EXTENT(") && scaled.contains("uint64_t qq_add_scaled("));
    assert!(!scaled.contains("qq_ptr_sub("));
}

#[test]
fn c11_atomic_helpers_include_only_required_dependencies() {
    for (op, needed) in [
        ("load(&x)", "take ld"),
        ("store(&x,2)\n x", "put st"),
        ("add(&x,2)", "take put add"),
        ("sub(&x,2)", "take put add sub"),
        ("xchg(&x,2)", "take put xchg"),
        ("cas(&x,3,2)", "take put cas"),
    ] {
        let src = format!("main() uint uses sync mem:\n x uint=3\n atomic_{op}\n");
        let (_, _, mir) = compile_src(&src).unwrap();
        let c = c11::emit_c(&mir, mir.main_fn, false);
        for name in ["take", "put", "ld", "st", "add", "sub", "xchg", "cas"] {
            let prefix = if name == "cas" { "qq_" } else { "qq_at_" };
            let ret = if matches!(name, "put" | "st") { "void" } else { "uint64_t" };
            let decl = format!("static inline {ret} {prefix}{name}(");
            let expected = usize::from(needed.split_whitespace().any(|n| n == name));
            assert_eq!(c.matches(&decl).count(), expected, "{op} {name}");
        }
    }
}

#[test]
fn unix_ms_uses_wall_clock() {
    let (_, _, p) = compile_src("main() uint uses io: if 946684800000 <= sys_unix_ms() < 4102444800000: 1 else: 0\n").unwrap();
    run_all_backends("unix_ms", &p, 1, None);
}

#[test]
fn c11_library_signal_install_uses_disabled_stub() {
    let (_, _, mir) = compile_src("signal_install_probe() bool uses io sync: signal_install() != 0\nsignal_take_probe() int uses io sync: signal_take() as int\n").unwrap();
    let c = c11::emit_c(&mir, None, false);
    assert!(c.contains("static uint64_t qq_signal_install(void) { return 0; }"));
    assert!(c.contains("static uint64_t qq_signal_take(void) { return 0; }"));
    assert!(!c.contains("qq_signal_handler"));
}

#[test]
fn interpreter_limits() {
    let (_, _, p_rec) = compile_src("a(n uint) uint: if n == 0: 0 else: 1 + b(n - 1)\nb(n uint) uint: if n == 0: 0 else: (a(n - 1) ^ 3)\nmain() uint: a(2000)\n").unwrap();
    assert_eq!(interp::run(&p_rec, p_rec.main_fn.unwrap()).trapped, Some(0x21));
    for src in ["main() uses io: _ = getenv(\"HOME\")\n", "main() int uses io: sys_unix_ms()\n"] {
        let (_, _, p_os) = compile_src(src).unwrap();
        assert_eq!(interp::run(&p_os, p_os.main_fn.unwrap()).trapped, Some(0x24));
    }
    let (_, _, p_ro) = compile_src("main() uses mem:\n s = \"hello\"\n p = s.ptr as *byte\n p[0] = 65\n").unwrap();
    assert_eq!(interp::run(&p_ro, p_ro.main_fn.unwrap()).trapped, Some(0x20));
    let (_, _, p_nf) = compile_src("main() uses mem:\n f = 0 as fn()\n f()\n").unwrap();
    assert_eq!(interp::run(&p_nf, p_nf.main_fn.unwrap()).trapped, Some(0x23));
    let (_, _, p_sl) = compile_src("main() uses sync: sleep_ns(20000000000)\n").unwrap();
    assert_eq!(interp::run_opts(&p_sl, p_sl.main_fn.unwrap(), &[], true).trapped, Some(0x22));
}

#[test]
fn random_output_bounds() {
    // WASM sys_random n > u32::MAX is delegated to bin/qq; interp traps OOB.
    let (_, _, p_sr) = compile_src("main() int uses mem io:\n b byte[4]\n sys_random(&b[0], 4294967297)\n").unwrap();
    assert_eq!(interp::run_opts(&p_sr, p_sr.main_fn.unwrap(), &[], true).trapped, Some(0x20));
}

#[test]
fn hash_seed_respects_interpreter_os_sandbox() {
    let (_, _, p) = compile_src("main() uint: sys_hash_seed()\n").unwrap();
    let denied = interp::run(&p, p.main_fn.unwrap());
    assert_eq!(
        denied.trapped,
        Some(0x24),
        "hash entropy must respect allow_os=false"
    );

    let allowed = interp::run_opts(&p, p.main_fn.unwrap(), &[], true);
    assert!(
        allowed.trapped.is_none() && allowed.value != 0,
        "allowed hash seed: {allowed:?}"
    );
}

#[test]
fn indirect_calls_and_memory_access() {
    // interp CallIndirect rejects non-addr-taken & fallible fns (trap 0x23)
    let (_, _, p_m1) = compile_src("ok_fn() uint: 1\nhidden() uint: 2\nmain() uint uses mem:\n p = ok_fn\n q = ((p as uint) + 1) as fn() uint\n q()\n").unwrap();
    assert_eq!(interp::run_opts(&p_m1, p_m1.main_fn.unwrap(), &[], true).trapped, Some(0x23));
    let (_, _, p_m1f) = compile_src(
        "ok_fn() uint: 1\nbad() uint !e: 2\nmain() uint uses mem:\n _ = ok_fn\n q = 2 as fn() uint\n q()\n",
    )
    .unwrap();
    assert_eq!(interp::run_opts(&p_m1f, p_m1f.main_fn.unwrap(), &[], true).trapped, Some(0x23));

    // interp guard page read/write traps 0x20
    let (_, _, p_m2r) = compile_src("main() uint uses mem: (0x40000000 as *uint)[0]\n").unwrap();
    assert_eq!(interp::run_opts(&p_m2r, p_m2r.main_fn.unwrap(), &[], true).trapped, Some(0x20));
    let (_, _, p_m2w) = compile_src("main() uint uses mem:\n (0x40000000 as *uint)[0] = 1\n 0\n").unwrap();
    assert_eq!(interp::run_opts(&p_m2w, p_m2w.main_fn.unwrap(), &[], true).trapped, Some(0x20));
}

#[test]
fn indexed_assignment() {
    let (_, _, p_ok) = compile_src("bump(i *uint) uint:\n *i = 2\n 2\nmain() uint:\n a uint[3] = [10, 20, 30]\n i = 1\n s = a[0..bump(&i)]\n s[0] + s[1] + i\n").unwrap();
    run_all_backends("index_order", &p_ok, 32, None);
}

#[cfg(unix)]
#[test]
fn process_output_limit() {
    // rt_run_proc caps infinite stdout (`yes`) and traps 0x22
    let (_, _, py) = compile_src("main() int uses io mem:\n a = \"yes\"\n ps uint[1] = [a.ptr as uint]\n ls uint[1] = [a.len]\n run_proc(&ps[0], &ls[0], 1)\n").unwrap();
    let r = interp::run_opts(&py, py.main_fn.unwrap(), &[], true);
    assert_eq!(r.trapped, Some(0x22), "expected 0x22 trap on yes, got {r:?}");
}

#[test]
fn indirect_return_layout() {
    // CallIndirect rejects has_sret mismatch (fn() Big vs fn(uint)) even when addr-taken
    let (_, _, ps) = compile_src(
        "\
struct Big: a uint, b uint, c uint
mk() Big: Big{a=1 b=2 c=3}
main() uint uses mem:
 p = mk
 q = (p as uint) as fn(uint)
 q(0)
 0
",
    )
    .unwrap();
    assert_eq!(interp::run_opts(&ps, ps.main_fn.unwrap(), &[], true).trapped, Some(0x23));
}

#[test]
fn single_evaluation_of_assignment() {
    // lower_assign_qq evaluates pure-RHS target only once
    let (_, _, pq) = compile_src(
        "\
mut g_cnt uint = 0
mut g_slot ?uint = none
_idx() *?uint uses state:
 g_cnt++
 &g_slot
main() uint uses state:
 *_idx() ??= 42
 *_idx() ??= 99
 v = g_slot ?? 0
 g_cnt * 100 + v
",
    )
    .unwrap();
    run_all_backends("a5_qq_once", &pq, 242, None);
}

#[test]
fn allocation_and_step_limits() {
    // double-free, invalid free, realloc freed -> 0x20; free(0)/realloc(0,8) valid
    let (_, _, p_ok) = compile_src("main() uint uses alloc mem:\n free(0 as *byte)\n p = realloc(0 as *byte, 8)\n *p = 77 as byte\n v = *p as uint\n free(p)\n v\n").unwrap();
    assert_eq!(interp::run(&p_ok, p_ok.main_fn.unwrap()).value, 77);
    for (tag, src) in [
        ("dfree", "main() uses alloc mem:\n p = alloc(8); a = p as uint; free(p); free(a as *byte)\n"),
        ("ifree", "main() uses alloc mem:\n free(0x4000_2000 as *byte)\n"),
        ("rfree", "main() uses alloc mem:\n p = alloc(8); a = p as uint; free(p); _ = realloc(a as *byte, 16)\n"),
        ("rbad", "main() uses alloc mem:\n _ = realloc(0x4000_2000 as *byte, 16)\n"),
    ] {
        let (_, _, pr) = compile_src(src).unwrap();
        assert_eq!(interp::run(&pr, pr.main_fn.unwrap()).trapped, Some(0x20), "{tag}");
    }

    // argv is read-only (writing traps 0x20)
    let (_, _, pa) = compile_src("main() uses io mem:\n s = arg(0)\n p = s.ptr as *byte\n *p = 65 as byte\n").unwrap();
    assert_eq!(interp::run_opts(&pa, pa.main_fn.unwrap(), &["hi".into()], false).trapped, Some(0x20));

    // MemCopy/MemZero charge steps proportional to len >> 6
    let (_, _, ps1) = compile_src("main() uses alloc mem:\n p = alloc(65536)\n memzero(p, 65536)\n free(p)\n").unwrap();
    let r_big = interp::run(&ps1, ps1.main_fn.unwrap());
    assert!(r_big.trapped.is_none() && r_big.steps >= 1000, "steps={}", r_big.steps);

    // CallIndirect exact sret_size mismatch traps 0x23
    let (_, _, psr) = compile_src("struct S24: a uint, b uint, c uint\nstruct S32: a uint, b uint, c uint, d uint\nmk32() S32: S32{a=1 b=2 c=3 d=4}\nmain() uint uses mem:\n p = mk32\n q = (p as uint) as fn() S24\n r = q()\n r.a\n").unwrap();
    assert_eq!(interp::run(&psr, psr.main_fn.unwrap()).trapped, Some(0x23));
}

#[test]
fn exclusive_file_creation() {
    let dir = TempDir::new("exclusive_file");
    let literal = |name: &str| dir.0.join(name).to_str().unwrap().as_bytes().escape_ascii().to_string();
    let p_s = literal(if cfg!(windows) { "excl.txt" } else { r#"excl\".txt"# });
    let p_rec = literal("rec.txt");
    let unix = cfg!(unix);

    // File modes must neither create unexpectedly nor truncate existing contents.
    let excl_src = format!(
        "main() uint uses io mem:\n\
        \x20p = \"{p_s}\"\n\
        \x20for flag in [5, 6, 4294967296, 18446744073709551615]:\n\
        \x20\x20assert(open_fd(p, flag, 0) == (-1 as int))\n\
        \x20assert(!file_exists(p))\n\
        \x20fd = open_fd(p, 4, 0)\n\
        \x20assert(fd >= (3 as int))\n\
        \x20msg = \"keep\"\n\
        \x20assert(write_fd(fd, msg.ptr, msg.len) == (4 as int))\n\
        \x20assert(close_fd(fd) == (0 as int))\n\
        \x20assert(open_fd(p, 4, 0) == (-1 as int))\n\
        \x20rfd = open_fd(p, 0, 0)\n\
        \x20buf byte[8]\n\
        \x20n = read_fd(rfd, &buf[0], 8)\n\
        \x20assert(close_fd(rfd) == (0 as int))\n\
        \x20assert(n == (4 as int) && buf[0] == 'k' && buf[3] == 'p')\n\
        \x20for flag in [6, 4294967296, 18446744073709551615]:\n\
        \x20\x20assert(open_fd(p, flag, 0) == (-1 as int))\n\
        \x20rw = open_fd(p, 5, 0)\n\
        \x20assert(rw >= (3 as int) && file_size(rw) == (4 as int))\n\
        \x20assert(read_fd(rw, &buf[0], 1) == (1 as int) && buf[0] == 'k')\n\
        \x20assert(write_fd(rw, msg.ptr, 1) == (1 as int))\n\
        \x20assert(file_size(rw) == (4 as int) && close_fd(rw) == (0 as int))\n\
        \x20assert(remove_file(p) == (0 as int))\n\
        \x20if {unix}:\n\
        \x20\x20wide = open_fd(p, 4, 1 << 32)\n\
        \x20\x20words uint[3]\n\
        \x20\x20assert(wide >= 0 && file_stat(wide as uint, &words) == 0)\n\
        \x20\x20assert(close_fd(wide as uint) == 0 && remove_file(p) == 0)\n\
        \x20\x20assert((words[2] & 0o777) == 0)\n\
        \x20for i..75:\n\
        \x20\x20_ = i\n\
        \x20\x20f = open_fd(\"{p_rec}\", 1, 0)\n\
        \x20\x20assert(f >= (3 as int) && f < (100 as int))\n\
        \x20\x20assert(close_fd(f) == (0 as int))\n\
        \x20assert(remove_file(\"{p_rec}\") == (0 as int))\n\
        \x201\n"
    );
    let (_, _, pm) = compile_src(&excl_src).unwrap();
    let ri = interp::run_opts(&pm, pm.main_fn.unwrap(), &[], true);
    assert!(ri.trapped.is_none() && ri.value == 1, "interp excl: {ri:?}");
    let c_bin = dir.0.join("excl_c");
    let c_src = qq::backend::c11::emit_c(&pm, pm.main_fn, true);
    qq::backend::c11::compile_c_to_bin(&c_src, &c_bin, "0").unwrap();
    let rc = qq::backend::run_bin_reported(&c_bin, &[]).unwrap();
    assert!(rc.trapped.is_none() && rc.value == 1, "c11 excl: {rc:?}");
}

#[test]
fn network_effects() {
    // Interp networking sandbox: !allow_os traps 0x24
    for (tag, body) in [
        ("listen", "_ = tcp_listen(\"127.0.0.1\", 0)"),
        ("port", "_ = tcp_local_port(100 as int)"),
        ("accept", "_ = tcp_accept(100 as int)"),
        ("conn", "_ = tcp_connect(\"127.0.0.1\", 1)"),
        ("timed", "_ = tcp_connect(\"127.0.0.1\", 1, false, 1000)"),
        ("nb", "_ = fd_set_nonblock(0 as int, true)"),
        ("poll", "fds int[1]; ev uint[1]; rev uint[1]; _ = poll_fds(&fds[0], &ev[0], &rev[0], 1, 0 as int)"),
    ] {
        let s = format!("main() uses net mem:\n {body}\n");
        let (_, _, p) = compile_src(&s).unwrap();
        assert_eq!(interp::run_opts(&p, p.main_fn.unwrap(), &[], false).trapped, Some(0x24), "{tag}");
    }
}

#[test]
fn loopback_and_polling() {
    // Interp networking round-trip + invalid poll fd + fd_set_nonblock(0, true) == -1
    let net_src = "\
main() uint uses io net mem:
 assert(fd_set_nonblock(0 as int, true) == (-1 as int))
 assert(fd_set_nonblock(3 as int, true) == (-1 as int))
 assert(tcp_listen(\"127.0.0.1\", 70000) == (-1 as int))
 assert(tcp_listen(\"localhost\", 0) == (-1 as int))
 ln = tcp_listen(\"127.0.0.1\", 0)
 assert(ln >= (100 as int))
 port = tcp_local_port(ln)
 assert(port > (0 as int))
 assert(fd_set_nonblock(ln, true) == (0 as int))
 assert(tcp_accept(ln) == (-11 as int))
 cli = tcp_connect(\"127.0.0.1\", port as uint)
 assert(cli >= (100 as int))
 fds int[3] = [ln, 150 as int, -1 as int]
 ev uint[3] = [1, 1, 1]
 rev uint[3]
 rc = poll_fds(&fds[0], &ev[0], &rev[0], 3, 2000 as int)
 assert(rc >= (1 as int) && (rev[1] == 4) && (rev[2] == 0))
 fds2 int[1] = [ln]
 ev2 uint[1] = [1]
 rev2 uint[1]
 assert(poll_fds(&fds2[0], &ev2[0], &rev2[0], 1, 2000 as int) == (1 as int) && (rev2[0] & 1) == 1)
 srv = tcp_accept(ln)
 assert(srv >= (100 as int))
 assert(fd_set_nonblock(srv, false) == (0 as int))
 msg = \"ping\"
 assert(write_fd(cli, msg.ptr, msg.len) == (4 as int))
 buf byte[8]
 assert(read_fd(srv, &buf[0], 8) == (4 as int) && buf[0] == 'p' && buf[3] == 'g')
 assert(close_fd(cli) == (0 as int))
 assert(close_fd(srv) == (0 as int))
 assert(close_fd(ln) == (0 as int))
 assert(close_fd(ln) == (-1 as int))
 7
";
    let (_, _, pn) = compile_src(net_src).unwrap();
    let rn = interp::run_opts(&pn, pn.main_fn.unwrap(), &[], true);
    assert!(rn.trapped.is_none() && rn.value == 7, "interp net: {rn:?}");
}

#[test]
fn socket_limits() {
    // Poll and socket limits both trap with 0x22.
    let (_, _, pc) = compile_src("
main() uses net mem:
 fds int[517]; ev uint[517]; rev uint[517]
 _ = poll_fds(fds.ptr,ev.ptr,rev.ptr,fds.len,0)
").unwrap();
    assert_eq!(interp::run_opts(&pc, pc.main_fn.unwrap(), &[], true).trapped, Some(0x22));
    let (_, _, pmx) = compile_src(r#"main() uses io net:
 for _..192: assert(tcp_listen("127.0.0.1", 0) >= 0)
 puts("full")
 _ = tcp_listen("127.0.0.1", 0)
"#).unwrap();
    let r = interp::run_opts(&pmx, pmx.main_fn.unwrap(), &[], true);
    assert_eq!((r.trapped, r.stdout.as_str()), (Some(0x22), "full\n"));
}

#[test]
fn heap_access_and_reallocation() {
    // Miri-style heap UAF / exact-byte OOB / shrink UAF / redzone OOB (all trap 0x20)
    for (tag, body) in [
        ("uaf_r", "p = alloc(8); a = p as uint; free(p); *(a as *byte) as uint"),
        ("uaf_w", "p = alloc(8); a = p as uint; free(p); *(a as *byte) = 1 as byte; 0"),
        ("oob_1", "p = alloc(4); v = p[4] as uint; free(p); v"),
        ("oob_16_rz", "p = alloc(16); q = alloc(16); v = p[16] as uint; free(p); free(q); v"),
        ("shrink_uaf", "p = alloc(16); p = realloc(p, 4); v = p[8] as uint; free(p); v"),
        ("alloc0_r", "p = alloc(0); v = *p as uint; free(p); v"),
    ] {
        let s = format!("main() uint uses alloc mem:\n {body}\n");
        let (_, _, pr) = compile_src(&s).unwrap();
        assert_eq!(interp::run(&pr, pr.main_fn.unwrap()).trapped, Some(0x20), "{tag}");
    }

    // Valid alloc / realloc shrink+grow (in-place + move) / free / reuse still passes
    let ok_src = "\
main() uint uses alloc mem:
 p = alloc(16)
 for i..16: p[i] = (i + 1) as byte
 p = realloc(p, 4)
 assert(p[0] == 1 && p[3] == 4)
 p = realloc(p, 12)
 p[11] = 77 as byte
 p = realloc(p, 128)
 assert(p[0] == 1 && p[3] == 4 && p[11] == 77)
 p[127] = 99 as byte
 free(p)
 q = alloc(16)
 q[0] = 42 as byte
 v = q[0] as uint
 free(q)
 v
";
    let (_, _, po) = compile_src(ok_src).unwrap();
    let ro = interp::run(&po, po.main_fn.unwrap());
    assert!(ro.trapped.is_none() && ro.value == 42, "heap ok: {ro:?}");
}
