#![forbid(unsafe_code)]

use flate2::{Compression, bufread::MultiGzDecoder, write::GzEncoder};
use std::ffi::{OsStr, OsString};
use std::fs::{self, File};
use std::io::{self, BufReader, BufWriter, Read, Write};
use std::path::Path;
use std::process::{self, ExitCode};

const BUFFER: usize = 64 * 1024;

enum Operation {
    Compress(Compression),
    Extract(u64),
}

fn byte_limit(arg: &OsStr) -> Result<u64, &'static str> {
    arg.to_str()
        .filter(|arg| arg.bytes().all(|byte| byte.is_ascii_digit()))
        .and_then(|arg| arg.parse().ok())
        .ok_or("invalid decoded byte limit")
}

fn arguments(args: &[OsString]) -> Result<(&Path, &Path, Operation), &'static str> {
    let (input, output, operation) = match args {
        [flag, input, output, limit] if flag == "-d" => {
            (input, output, Operation::Extract(byte_limit(limit)?))
        }
        [flag, input, output] if flag == "-d" => (input, output, Operation::Extract(u64::MAX)),
        [input, output, level] => {
            let level = match level.to_str() {
                Some("1") => 1,
                Some("6") => 6,
                Some("9") => 9,
                _ => return Err("compression level must be 1, 6, or 9"),
            };
            (input, output, Operation::Compress(Compression::new(level)))
        }
        [input, output] if input != "-d" => {
            (input, output, Operation::Compress(Compression::new(6)))
        }
        _ => return Err("usage: gzip-flate2 INPUT OUTPUT [1|6|9] or -d INPUT OUTPUT [MAX_BYTES]"),
    };
    Ok((Path::new(input), Path::new(output), operation))
}

fn transform(input: File, output: File, operation: Operation) -> io::Result<()> {
    let mut input = BufReader::with_capacity(BUFFER, input);
    let mut output = BufWriter::with_capacity(BUFFER, output);
    match operation {
        Operation::Compress(level) => {
            let mut encoder = GzEncoder::new(output, level);
            io::copy(&mut input, &mut encoder)?;
            output = encoder.finish()?;
        }
        Operation::Extract(limit) => {
            let mut decoder = MultiGzDecoder::new(input).take(limit);
            io::copy(&mut decoder, &mut output)?;
            // Read through the trailer and any remaining empty members at the exact limit.
            if decoder.into_inner().read(&mut [0])? != 0 {
                return Err(io::Error::other("decoded byte limit exceeded"));
            }
        }
    }
    output.flush()
}

fn run(input: &Path, output: &Path, operation: Operation) -> io::Result<()> {
    let source = File::open(input)?;
    let canonical = input.canonicalize()?;
    if output.try_exists()? && output.canonicalize()? == canonical {
        return Err(io::Error::other("output aliases input"));
    }
    let mut name = output
        .file_name()
        .ok_or_else(|| io::Error::other("output has no file name"))?
        .to_os_string();
    name.push(format!(".{}.tmp", process::id()));
    let temporary = output.with_file_name(name);
    let writer = File::create_new(&temporary)?;
    let result = transform(source, writer, operation).and_then(|()| fs::rename(&temporary, output));
    if result.is_err() {
        let _ = fs::remove_file(temporary);
    }
    result
}

fn main() -> ExitCode {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    let (input, output, operation) = match arguments(&args) {
        Ok(arguments) => arguments,
        Err(message) => {
            eprintln!("gzip-flate2: {message}");
            return ExitCode::from(2);
        }
    };
    if let Err(error) = run(input, output, operation) {
        eprintln!("gzip-flate2: {error}");
        return ExitCode::FAILURE;
    }
    ExitCode::SUCCESS
}
