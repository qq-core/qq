#[cfg(unix)]
use crate::common::run_output_retry_etxtbsy;
use crate::common::TempDir;
#[cfg(unix)]
use std::process::Command;

#[cfg(unix)]
#[test]
fn seed_preserves_existing_temporary_paths() {
    for args in [&["run", "-t", "native", "main.qq"][..], &["test", "--diff", "main.qq"], &["build", "-t", "native", "main.qq"]] {
        let dir = TempDir::new("seed_paths");
        dir.write("main.qq", "main(): _=0\ntest \"ok\": assert(true)\n");
        // exec keeps the shell PID, simulating paths left behind by an earlier run.
        let result = std::process::Command::new("sh")
            .args(["-ec", r#"
                printf %s "$$" > pid
                mkdir "qq_link_$$_0"
                printf keep > "qq_link_$$_0/keep"
                printf keep > "qqc_run_c_$$"
                printf keep > "qqc_tc_$$_0"
                exec "$@"
            "#, "sh", env!("CARGO_BIN_EXE_qqc")])
            .args(args).current_dir(&dir.0).env("TMPDIR", dir.0.canonicalize().unwrap()).output().unwrap();
        assert!(result.status.success(), "{result:?}");
        let pid = std::fs::read_to_string(dir.0.join("pid")).unwrap();
        for f in [format!("qq_link_{pid}_0/keep"), format!("qqc_run_c_{pid}"), format!("qqc_tc_{pid}_0")] {
            assert_eq!(std::fs::read_to_string(dir.0.join(f)).unwrap(), "keep");
        }
    }
}

#[test]
fn failed_native_link_preserves_output() {
    let dir = TempDir::new("failed_link");
    dir.write("existing", "previous build");
    let out = dir.0.join("existing");
    assert!(qq::backend::c11::compile_c_to_bin("#error failed", &out, "0").is_err());
    assert_eq!(std::fs::read_to_string(out).unwrap(), "previous build");
    assert_eq!(std::fs::read_dir(&dir.0).unwrap().count(), 1);
}

#[cfg(unix)]
#[test]
fn c11_build_replaces_output_symlinks() {
    use std::os::unix::fs::symlink;

    for target_kind in ["c11", "native"] {
        for explicit in [false, true] {
            for absolute in [false, true] {
                for existing in [false, true] {
                    let project = TempDir::new("output_link");
                    let outside = TempDir::new("output_target");
                    project.write("main.qq", "main(): _=0\n");
                    let target = outside.0.join("target");
                    if existing { outside.write("target", "keep"); }
                    let link_target = if absolute {
                        target.clone()
                    } else {
                        std::path::PathBuf::from("..").join(outside.0.file_name().unwrap()).join("target")
                    };
                    let output_name = match (target_kind, explicit) {
                        ("c11", true) => "generated.c",
                        ("c11", false) => "a.c",
                        (_, true) => "generated.bin",
                        (_, false) => "a.out",
                    };
                    let output = project.0.join(output_name);
                    symlink(link_target, &output).unwrap();

                    let mut cmd = std::process::Command::new(env!("CARGO_BIN_EXE_qqc"));
                    cmd.current_dir(&project.0).args(["build", "-t", target_kind]);
                    if explicit { cmd.args(["-o", output_name]); }
                    let result = cmd.arg("main.qq").output().unwrap();
                    assert!(result.status.success(), "{target_kind}: {}", String::from_utf8_lossy(&result.stderr));
                    if existing {
                        assert_eq!(std::fs::read_to_string(&target).unwrap(), "keep");
                    } else {
                        assert!(!target.exists());
                    }
                    assert!(std::fs::symlink_metadata(&output).unwrap().file_type().is_file());
                    assert!(!std::fs::read(&output).unwrap().is_empty());
                }
            }
        }
    }
}

#[test]
fn c11_build_overwrites_regular_output() {
    let dir = TempDir::new("c11_regular_output");
    dir.write("main.qq", "main(): _=0\n");
    let output = dir.write("generated.c", "previous build");
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(&output, std::fs::Permissions::from_mode(0o640)).unwrap();
    }
    let result = std::process::Command::new(env!("CARGO_BIN_EXE_qqc"))
        .current_dir(&dir.0)
        .args(["build", "-t", "c11", "-o", "generated.c", "main.qq"])
        .output().unwrap();
    assert!(result.status.success(), "{}", String::from_utf8_lossy(&result.stderr));
    assert_ne!(std::fs::read_to_string(&output).unwrap(), "previous build");
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        assert_eq!(std::fs::metadata(output).unwrap().permissions().mode() & 0o777, 0o640);
    }
}

#[cfg(unix)]
#[test]
fn seed_forwards_coverage_flags() {
    let dir = TempDir::with_std();
    let qq = dir.write("bin/qq", "#!/bin/sh\nprintf '%s\\n' \"$@\"\nexit 19\n");
    std::fs::set_permissions(qq, std::os::unix::fs::PermissionsExt::from_mode(0o700)).unwrap();
    let seed = dir.0.join("bin/qqc");
    if std::fs::hard_link(env!("CARGO_BIN_EXE_qqc"), &seed).is_err() {
        std::fs::copy(env!("CARGO_BIN_EXE_qqc"), &seed).unwrap();
    }
    let args = ["test", "-t", "native", "main.qq", "--coverage", "--min-coverage=83", "--lcov", "report one.info"];
    let mut cmd = Command::new(&seed);
    cmd.current_dir(&dir.0).args(args);
    let result = run_output_retry_etxtbsy(&mut cmd);
    assert_eq!((result.status.code(), result.stdout), (Some(19), (args.join("\n") + "\n").into_bytes()));
}

#[cfg(any(unix, windows))]
#[test]
fn seed_interprets_poll_but_skips_threaded_callers() {
    let dir = TempDir::new("interp_poll");
    dir.write("main.qq", r#"
_poll() uses net mem:
 fds int[1]=[-1]
 events uint[1]=[1]
 ready uint[1]=[99]
 assert(poll_fds(fds.ptr,events.ptr,ready.ptr,1,0)==0&&ready[0]==0)

_work(x uint): _=x
_worker() uses net mem sync:
 _poll()
 _=thread_join(thread_spawn(_work,0))

iface Work:
 run() uses net mem sync
 value() uint
struct Worker: n uint
Worker.run() uses net mem sync: _worker()
Worker.value() uint: n

test "poll": _poll()
test "value":
 w=Worker{5}
 d Work=&w
 assert(d.value()==5)
test "worker": _worker()
test "dispatch":
 w=Worker{}
 d Work=&w
 d.run()
"#);
    let result = std::process::Command::new(env!("CARGO_BIN_EXE_qqc"))
        .current_dir(&dir.0)
        .args(["test", "-t", "interp", "--json", "main.qq"])
        .output().unwrap();
    assert!(result.status.success(), "{result:?}");
    let out = String::from_utf8(result.stdout).unwrap();
    for name in ["poll", "value"] {
        assert!(out.contains(&format!(r#""name":"{name}","ok":true"#)), "{out}");
    }
    for name in ["worker", "dispatch"] {
        let expected = format!(r#""name":"{name}","ok":false,"detail":"requires native","skipped":true"#);
        assert!(out.contains(&expected), "{out}");
    }
}
