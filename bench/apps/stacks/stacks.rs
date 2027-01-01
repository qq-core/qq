use std::collections::HashMap;
use std::io::{self, BufRead, BufWriter, Write};
use std::{env, fs, str};

fn main() -> io::Result<()> {
    let input = fs::read(env::args_os().nth(1).unwrap())?;
    let mut own = HashMap::<&[u8], u64>::new();
    let mut rest = input.as_slice();
    while !rest.is_empty() {
        let start = rest;
        let line = &start[..rest.skip_until(b'\n')?];
        let line = line
            .strip_suffix(b"\r\n")
            .or_else(|| line.strip_suffix(b"\n"))
            .unwrap_or(line);
        let sep = line
            .iter()
            .rposition(|&b| b == b' ')
            .expect("missing sample count");
        let count = str::from_utf8(&line[sep + 1..]).unwrap();
        *own.entry(&line[..sep]).or_default() += count.parse::<u64>().unwrap();
    }

    // Expand each distinct stack once, regardless of how often it was sampled.
    let mut total = own.clone();
    for (&stack, &samples) in &own {
        let mut path = stack;
        while let Some(end) = path.iter().rposition(|&byte| byte == b';') {
            path = &path[..end];
            *total.entry(path).or_default() += samples;
        }
    }

    let mut rows: Vec<_> = total.into_iter().collect();
    rows.sort_unstable();
    let mut out = BufWriter::new(io::stdout().lock());
    for (path, samples) in rows {
        let local = own.get(path).copied().unwrap_or_default();
        out.write_all(path)?;
        writeln!(out, "\t{samples}\t{local}")?;
    }
    out.flush()
}
