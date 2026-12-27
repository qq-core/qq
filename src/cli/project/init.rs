use crate::cli::{Output, init_fs::Root, pkg_lock};
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::{env, fs};

fn init_error(stdout: &mut Output, as_json: bool, code: i32, message: std::fmt::Arguments<'_>) -> i32 {
    if as_json {
        stdout.print(format_args!("{{\"ok\":false,\"err\":\"{}\"}}\n", crate::span::json_esc(&message.to_string())));
    } else {
        eprintln!("{message}");
    }
    code
}

pub(in crate::cli) fn cmd_init(args: &[String], stdout: &mut Output) -> i32 {
    let as_json = args.iter().any(|arg| arg == "--json");
    let mut positional = args.iter().filter(|arg| *arg != "--json");
    let (dir, lib) = match (positional.next(), positional.next(), positional.next()) {
        (Some(dir), None, None) if !dir.is_empty() && !dir.starts_with('-') => (PathBuf::from(dir), false),
        (Some(a), Some(b), None) if a == "--lib" || b == "--lib" => {
            let name = if a == "--lib" { b } else { a };
            if !pkg_lock::valid_name(name) {
                return init_error(stdout, as_json, 2, format_args!("qqc init: bad name: {name}"));
            }
            (PathBuf::from(name), true)
        }
        _ => {
            let usage = "usage: qqc init <dir> [--json] | qqc init --lib <name> [--json]";
            return init_error(stdout, as_json, 2, format_args!("{usage}"));
        }
    };
    let name = dir
        .file_name()
        .and_then(|s| s.to_str())
        .filter(|s| !s.is_empty() && *s != ".")
        .map(String::from)
        .or_else(|| {
            env::current_dir()
                .ok()
                .and_then(|p| p.file_name().and_then(|s| s.to_str()).map(String::from))
        })
        .unwrap_or_else(|| "app".into());

    if let Err(e) = create_project(&dir, &name, lib) {
        return init_error(stdout, as_json, 1, format_args!("qqc init: {e}"));
    }
    if as_json {
        let path = crate::span::json_esc(&dir.to_string_lossy());
        stdout.print(format_args!("{{\"ok\":true,\"dir\":\"{}\",\"lib\":{lib}}}\n", path));
    } else {
        stdout.print(format_args!("initialized qq project '{name}' in {}\n", dir.display()));
    }
    0
}

fn create_project(dir: &Path, name: &str, lib: bool) -> io::Result<()> {
    fs::create_dir_all(dir)?;
    let root = Root::open(dir)?;
    let has_manifest = root.entry_exists("qq.toml")?;
    if lib && has_manifest {
        return Err(io::Error::other(format!("exists: {}", dir.join("qq.toml").display())));
    }
    let source = if lib { "lib.qq" } else { "main.qq" };
    let src = root.open_or_create_dir("src")?;
    let exists = src.regular_file_exists(source).map_err(|e| {
        io::Error::other(format!("{}: {e}", dir.join(format!("src/{source}")).display()))
    })?;
    if !has_manifest {
        // TOML basic strings also require DEL to be escaped.
        let name = crate::span::json_esc(name).replace('\x7f', "\\u007f");
        let toml = format!("name = \"{name}\"\nversion = \"0.1.0\"\nentry = \"src/{source}\"\nsrc = \"src\"\n");
        match root.create_file("qq.toml") {
            Ok(mut file) => file.write_all(toml.as_bytes())?,
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists && !lib => {}
            Err(e) => return Err(e),
        }
    }
    if !exists {
        let mut code = String::from("message(s str) str: if s==\"\": \"hi\" else: s\n\n");
        if !lib {
            code.push_str("main() uses io: puts(message(arg(1)))\n\n");
        }
        code.push_str("test \"smoke\":\n assert(message(\"\")==\"hi\")\n assert(message(\"qq\")==\"qq\")\n");
        src.create_file(source)?.write_all(code.as_bytes())?;
    }
    Ok(())
}
