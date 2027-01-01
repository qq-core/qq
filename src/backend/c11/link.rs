use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};

use super::{Layout, Unit};

// Each translation unit parses the shared header. Only split further
// when optimization of the bodies dominates that repeated cost. The
// worker count affects scheduling alone, keeping the C inputs stable.
fn split_units(opt: &str, bodies: usize, header: usize) -> usize {
    if opt == "3" && bodies >= 32 * 1024 * 1024 && header <= bodies / 16 { 8 } else { 4 }
}

pub(crate) struct TempBin { pub(crate) path: PathBuf }

impl Drop for TempBin {
    fn drop(&mut self) {
        if let Some(dir) = self.path.parent() { let _ = std::fs::remove_dir_all(dir); }
    }
}

// Reserve the directory before linking. A recycled PID can match an older run.
fn reserve_temp(parent: &Path) -> Result<TempBin, String> {
    use std::sync::atomic::AtomicU64;
    static SEQ: AtomicU64 = AtomicU64::new(0);
    let dirs = &mut std::fs::DirBuilder::new();
    #[cfg(unix)]
    std::os::unix::fs::DirBuilderExt::mode(dirs, 0o700);
    loop {
        let d = parent.join(format!("qq_link_{}_{}", std::process::id(), SEQ.fetch_add(1, Ordering::Relaxed)));
        if let Err(e) = dirs.create(&d) {
            if e.kind() == std::io::ErrorKind::AlreadyExists { continue; }
            return Err(format!("mkdir {}: {e}", d.display()));
        }
        return Ok(TempBin { path: d.join("qq").with_extension(std::env::consts::EXE_EXTENSION) });
    }
}

pub fn compile_c_to_bin(c_src: &str, out_path: &Path, opt: &str) -> Result<(), String> {
    // Arbitrary C has no emitted layout. Keep its file-local state in one translation unit.
    Unit { source: c_src, layout: Layout::default() }.compile(out_path, opt, &[])
}

impl<S: AsRef<str>> Unit<S> {
    pub(crate) fn compile_temp(&self, opt: &str, parent: &Path, link_args: &[String]) -> Result<TempBin, String> {
        let bin = reserve_temp(parent)?;
        link_c(self.source.as_ref(), &self.layout, &bin.path, opt, link_args)?;
        Ok(bin)
    }

    pub(crate) fn compile(&self, out_path: &Path, opt: &str, link_args: &[String]) -> Result<(), String> {
        let _ = out_path.to_str().ok_or_else(|| format!("non-UTF-8 output path: {}", out_path.display()))?;
        // Stage beside the requested output so a failed link preserves the previous build.
        let dir = out_path.parent().ok_or("missing output file name")?;
        let bin = self.compile_temp(opt, dir, link_args)?;
        crate::backend::publish_output(&bin.path, out_path)
            .map_err(|e| format!("move {}: {e}", out_path.display()))
    }
}

fn link_c(c_src: &str, layout: &Layout, link_path: &Path, opt: &str, link_args: &[String]) -> Result<(), String> {
    #[cfg(windows)]
    let runtime_args = {
        // The first KiB contains the runtime headers for both split and single-file builds.
        let hdr = c_src.get(..1024).unwrap_or(c_src);
        let mut args = link_args.to_vec();
        if hdr.contains("#define QQ_WINSOCK 1") { args.push("-lws2_32".into()); }
        if hdr.contains("#include <bcrypt.h>") { args.push("-lbcrypt".into()); }
        if hdr.contains("#include <pthread.h>") && !hdr.contains("#ifndef _WIN32\n#include <pthread.h>") {
            args.push("-l:libwinpthread.a".into());
        }
        args
    };
    #[cfg(windows)]
    let link_args = runtime_args.as_slice();
    if let Some(stage_dir) = link_path.parent()
        && let Some(res) = try_link_split(c_src, layout, stage_dir, link_path, opt, link_args)
    {
        return res;
    }
    link_c_single(c_src, link_path, opt, link_args)
}

fn link_c_single(c_src: &str, link_path: &Path, opt: &str, link_args: &[String]) -> Result<(), String> {
    let opt_flag = format!("-O{opt}");
    let link_str = link_path.to_str().ok_or_else(|| format!("non-UTF-8 stage path: {}", link_path.display()))?;
    let temp_dir = link_path.parent().ok_or("missing compiler temp directory")?;
    let debug = link_args.iter().any(|arg| arg == "-g");
    let (file_map, debug_map) = stage_prefix_maps(temp_dir, debug, false);
    let maps = [file_map.as_deref(), debug_map.as_deref()];
    let args = single_link_args(&opt_flag, link_str, link_args, maps);
    let (ok, _, stderr) = crate::backend::run_cmd_with_stdin_in_temp_dir("clang", &args, c_src.as_bytes(), temp_dir)?;
    if ok { Ok(()) } else { Err(format!("clang failed:\n{}", String::from_utf8_lossy(&stderr))) }
}

const DEBUG_C_FLAGS: &[&str] = &[
    "-g", "-fdebug-compilation-dir=.", "-fno-omit-frame-pointer",
    "-mno-omit-leaf-frame-pointer", "-fno-optimize-sibling-calls",
    // Keep the initial source row visible to ELF line readers.
    #[cfg(target_os = "linux")]
    "-gdwarf-4",
];

fn stage_prefix_maps(dir: &Path, debug: bool, split: bool) -> (Option<String>, Option<String>) {
    // Clang splits at the first '='. Omit unrepresentable debug maps to preserve source paths.
    let debug_maps = debug && !dir.as_os_str().as_encoded_bytes().contains(&b'=');
    let file_map = (debug_maps || split && !debug).then(|| format!("-ffile-prefix-map={}=.", dir.display()));
    let debug_map = debug_maps.then(|| format!("-fdebug-prefix-map={}=.", dir.display()));
    (file_map, debug_map)
}

fn push_debug_c_flags(args: &mut Vec<&str>, opt_flag: &str) {
    args.extend(DEBUG_C_FLAGS);
    if cfg!(target_os = "linux") && opt_flag != "-O0" {
        // Keep the frame record on paths that would skip the prologue.
        args.extend(["-mllvm", "-enable-shrink-wrap=false"]);
    }
}

fn single_link_args<'a>(
    opt_flag: &'a str, link_str: &'a str, link_args: &'a [String], maps: [Option<&'a str>; 2],
) -> Vec<&'a str> {
    let mut args = vec![
        "-std=c11", opt_flag, "-fno-strict-aliasing", "-ffp-contract=off", "-Wno-unused-label",
        "-Wno-unused-variable", "-Wno-unused-function", "-Wno-incompatible-pointer-types",
    ];
    #[cfg(target_os = "linux")] args.push("-pthread");
    #[cfg(target_os = "macos")] args.push("-Wl,-reproducible");
    args.extend(["-x", "c", "-", "-o", link_str]);
    let mut reset_language = false;
    let mut takes_path = false;
    for arg in link_args {
        let arg = arg.as_str();
        if takes_path {
            args.push(arg);
            takes_path = false;
            continue;
        }
        if matches!(arg, "-I" | "-L" | "-l" | "-F" | "-isystem" | "-include") {
            args.push(arg);
            takes_path = true;
            continue;
        }
        // Clang's stdin language override otherwise makes object files look like C source.
        if !reset_language && is_object_input(arg) {
            args.extend(["-x", "none"]);
            reset_language = true;
        }
        if arg == "-g" {
            push_debug_c_flags(&mut args, opt_flag);
            args.extend(maps.into_iter().flatten());
        } else {
            args.push(arg);
        }
    }
    #[cfg(target_os = "linux")] args.push("-lm");
    args
}

fn is_object_input(path: &str) -> bool {
    if path.starts_with('-') {
        return false;
    }
    let p = Path::new(path);
    let ext = p.extension().and_then(|ext| ext.to_str());
    if ext.is_some_and(|ext| {
        ["o", "obj", "a", "lib", "so", "dylib", "dll", "tbd", "bc", "lo"]
            .iter().any(|known| ext.eq_ignore_ascii_case(known))
    }) {
        return true;
    }
    p.file_name().and_then(|name| name.to_str()).is_some_and(|name| {
        name.rfind(".so.").is_some_and(|at| {
            let version = &name[at + 4..];
            !version.is_empty() && version.split('.').all(|part| {
                !part.is_empty() && part.bytes().all(|byte| byte.is_ascii_digit())
            })
        })
    })
}

fn try_link_split(
    c_src: &str, layout: &Layout, stage_dir: &Path, link_path: &Path, opt: &str, link_args: &[String],
) -> Option<Result<(), String>> {
    let split = layout.split(c_src, opt)?;
    stage_dir.to_str()?;
    let link_str = link_path.to_str()?;

    let total_b: usize = split.fns.iter().map(|f| f.len()).sum();
    let units = split_units(opt, total_b, split.hdr.len());
    let target = (total_b / units).max(1);
    let mut chunks: Vec<(usize, usize)> = Vec::with_capacity(units);
    let mut fi = 0usize;
    for ui in 0..units {
        let lo = fi;
        let mut acc = 0usize;
        if ui + 1 == units {
            fi = split.fns.len();
        } else {
            while fi < split.fns.len() && acc < target {
                acc += split.fns[fi].len();
                fi += 1;
            }
        }
        if fi > lo { chunks.push((lo, fi)); }
    }
    let n_units = chunks.len();
    if n_units < 2 { return None; }

    let hdr_path = stage_dir.join("qq_common.h");
    if let Err(e) = std::fs::write(&hdr_path, &split.hdr) {
        return Some(Err(format!("write {}: {e}", hdr_path.display())));
    }

    let mut c_paths = Vec::with_capacity(n_units);
    let mut o_paths = Vec::with_capacity(n_units);
    let mut ubuf = String::with_capacity(target + 65_536);
    for (ui, &(lo, hi)) in chunks.iter().enumerate() {
        ubuf.clear();
        ubuf.push_str(if ui == 0 { "#define QQ_SHARED\n" } else { "#define QQ_SHARED extern\n#define QQ_SECONDARY\n" });
        ubuf.push_str("#include \"qq_common.h\"\n");
        if ui == 0 { layout.write_storage(&mut ubuf, c_src); }
        for f in &split.fns[lo..hi] {
            ubuf.push_str(f.external(c_src));
        }
        if ui == 0 { ubuf.push_str(&c_src[split.tail..]); }
        let cp = stage_dir.join(format!("u{ui}.c"));
        let op = stage_dir.join(format!("u{ui}.o"));
        if let Err(e) = std::fs::write(&cp, &ubuf) {
            return Some(Err(format!("write {}: {e}", cp.display())));
        }
        c_paths.push(cp.to_str()?.to_owned());
        o_paths.push(op.to_str()?.to_owned());
    }

    let opt_flag = format!("-O{opt}");
    let debug = link_args.iter().any(|arg| arg == "-g");
    let (file_map, debug_map) = stage_prefix_maps(stage_dir, debug, true);
    let mut workers = std::thread::available_parallelism().map_or(1, std::num::NonZeroUsize::get).min(n_units);
    if let Ok(value) = std::env::var("QQ_CLANG_JOBS")
        && value.bytes().all(|b| b.is_ascii_digit())
        && let Ok(cap) = value.parse::<std::num::NonZeroUsize>()
    {
        workers = workers.min(cap.get());
    }
    let next_idx = AtomicUsize::new(0);
    let failed = AtomicBool::new(false);
    let err_slot: Mutex<Option<String>> = Mutex::new(None);

    let run_worker = || {
        loop {
            if failed.load(Ordering::Relaxed) { return; }
            let idx = next_idx.fetch_add(1, Ordering::Relaxed);
            if idx >= n_units { return; }
            let mut args = vec!["-std=c11", &opt_flag, "-fno-strict-aliasing", "-ffp-contract=off"];
            args.extend(file_map.as_deref());
            args.extend([
                "-Wno-unused-label", "-Wno-unused-variable", "-Wno-unused-function",
                "-Wno-incompatible-pointer-types",
            ]);
            #[cfg(target_os = "linux")] args.push("-pthread");
            // The final link cannot add source locations to objects compiled without them.
            if debug {
                push_debug_c_flags(&mut args, &opt_flag);
                args.extend(debug_map.as_deref());
            }
            args.extend(["-c", &c_paths[idx], "-o", &o_paths[idx]]);
            match crate::backend::run_cmd_with_stdin_in_temp_dir("clang", &args, &[], stage_dir) {
                Ok((true, _, _)) => {}
                Ok((false, _, stderr)) => {
                    failed.store(true, Ordering::Relaxed);
                    let mut slot = err_slot.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
                    if slot.is_none() { *slot = Some(format!("clang failed:\n{}", String::from_utf8_lossy(&stderr))); }
                    return;
                }
                Err(e) => {
                    failed.store(true, Ordering::Relaxed);
                    let mut slot = err_slot.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
                    if slot.is_none() { *slot = Some(e); }
                    return;
                }
            }
        }
    };

    std::thread::scope(|sc| {
        for _ in 1..workers {
            sc.spawn(run_worker);
        }
        run_worker();
    });
    if let Some(err) = err_slot.into_inner().unwrap_or_else(std::sync::PoisonError::into_inner) {
        return Some(Err(err));
    }

    let mut final_args: Vec<&str> = Vec::with_capacity(n_units + link_args.len() + 6);
    #[cfg(target_os = "macos")] final_args.push("-Wl,-reproducible");
    #[cfg(target_os = "linux")] final_args.push("-pthread");
    for op in &o_paths { final_args.push(op); }
    final_args.extend(["-o", link_str]);
    final_args.extend(link_args.iter().map(String::as_str));
    #[cfg(target_os = "linux")] final_args.push("-lm");
    let res = match crate::backend::run_cmd_with_stdin_in_temp_dir("clang", &final_args, &[], stage_dir) {
        Ok((true, _, _)) => Ok(()),
        Ok((false, _, stderr)) => Err(format!("clang failed:\n{}", String::from_utf8_lossy(&stderr))),
        Err(e) => Err(e),
    };
    let _ = std::fs::remove_file(&hdr_path);
    for p in c_paths.iter().chain(&o_paths) { let _ = std::fs::remove_file(p); }
    Some(res)
}

#[test]
fn raw_c_keeps_one_copy_of_file_local_state() {
    use std::fmt::Write;
    let mut c = String::from("static int shared;\n");
    for i in 0..24 { writeln!(c, "static void qq_f{i}(void);").unwrap(); }
    c.push_str(&" ".repeat(512 * 1024));
    c.push('\n');
    for i in 0..24 { writeln!(c, "static void qq_f{i}(void){{\n++shared;\n}}").unwrap(); }
    c.push_str("int main(void) {\n");
    for i in 0..24 { writeln!(c, "qq_f{i}();").unwrap(); }
    c.push_str("return shared != 24;\n}\n");

    let bin = reserve_temp(&std::env::temp_dir()).unwrap();
    compile_c_to_bin(&c, &bin.path, "0").unwrap();
    assert!(std::process::Command::new(&bin.path).status().unwrap().success());
}

#[test]
fn test_single_c_link_resets_language_before_object_inputs() {
    let bin = reserve_temp(&std::env::temp_dir()).expect("reserve stage");
    let object = bin.path.parent().expect("stage directory").join("dep.o");
    let object_str = object.to_str().expect("UTF-8 object path");
    let (ok, _, stderr) = crate::backend::run_cmd_with_stdin(
        "clang",
        &["-std=c11", "-Werror", "-x", "c", "-", "-c", "-o", object_str],
        b"int qq_obj(void) { return 42; }\n",
    )
    .expect("start clang");
    assert!(ok, "clang object compile failed: {}", String::from_utf8_lossy(&stderr));

    let link_args = [object_str.to_owned()];
    let args = single_link_args("-O0", bin.path.to_str().unwrap(), &link_args, [None; 2]);
    assert!(args.windows(2).any(|pair| pair == ["-x", "none"]));
    let mut strict_args = vec!["-Werror"];
    strict_args.extend(args);
    let (ok, _, stderr) = crate::backend::run_cmd_with_stdin(
        "clang",
        &strict_args,
        b"int qq_obj(void); int main(void) { return qq_obj() == 42 ? 0 : 1; }\n",
    )
    .expect("start clang");
    assert!(ok, "object link failed: {}", String::from_utf8_lossy(&stderr));
    assert!(std::process::Command::new(&bin.path).status().unwrap().success());
}

#[test]
fn test_single_c_link_leaves_language_default_for_flags_only() {
    let bin = reserve_temp(&std::env::temp_dir()).expect("reserve stage");
    let cases = [
        Vec::new(),
        vec!["-L.".to_owned()],
        vec!["-L./search.a".to_owned()],
        vec!["-I".to_owned(), "include.o".to_owned()],
    ];
    for link_args in cases {
        let args = single_link_args("-O0", bin.path.to_str().unwrap(), &link_args, [None; 2]);
        assert!(!args.windows(2).any(|pair| pair == ["-x", "none"]));
        let mut strict_args = vec!["-Werror"];
        strict_args.extend(args);
        let (ok, _, stderr) = crate::backend::run_cmd_with_stdin(
            "clang",
            &strict_args,
            b"int main(void) { return 0; }\n",
        )
        .expect("start clang");
        assert!(ok, "flags-only link failed: {}", String::from_utf8_lossy(&stderr));
    }
}

#[test]
fn test_is_object_input_covers_common_linker_suffixes() {
    for path in ["dep.o", "dep.OBJ", "lib.a", "lib.lib", "lib.so", "lib.dylib", "lib.dll", "lib.tbd", "lib.so.1.2"] {
        assert!(is_object_input(path), "missed linker input {path}");
    }
    for path in ["source.c", "include", "-L/usr/lib", "-L./search.a", "-lfoo.a", "-lm"] {
        assert!(!is_object_input(path), "treated option or C source as object {path}");
    }
}
