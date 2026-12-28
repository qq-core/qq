use std::collections::HashMap;
use std::io::{self, BufWriter, Write};
use std::{env, fs};

fn number(field: &[u8]) -> u64 {
    let digits = field.strip_prefix(b"+").unwrap_or(field);
    assert!(!digits.is_empty(), "missing number");
    // At most 19 decimal digits always fit in a u64.
    let check_overflow = digits.len() >= 20;
    digits.iter().fold(0_u64, |value, &byte| {
        let digit = u64::from(byte.wrapping_sub(b'0'));
        assert!(digit < 10, "invalid decimal digit");
        if check_overflow {
            value
                .checked_mul(10)
                .and_then(|value| value.checked_add(digit))
                .expect("integer overflow")
        } else {
            value * 10 + digit
        }
    })
}

fn main() -> io::Result<()> {
    let input = fs::read(env::args_os().nth(1).unwrap())?;
    let mut own = HashMap::<&[u8], u64>::new();
    for line in input.split_inclusive(|&byte| byte == b'\n') {
        let line = line
            .strip_suffix(b"\r\n")
            .or_else(|| line.strip_suffix(b"\n"))
            .unwrap_or(line);
        let mut fields = line.rsplitn(2, |&byte| byte == b' ');
        let count = number(fields.next().unwrap());
        let path = fields.next().unwrap();
        *own.entry(path).or_default() += count;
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
