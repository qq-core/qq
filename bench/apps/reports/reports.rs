use std::io::{self, Write};
use std::{collections::HashMap, env, fs};

#[derive(Default)]
struct Report {
    errors: u64,
    total: u64,
    times: Vec<u64>,
}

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
    let mut reports = HashMap::<&[u8], Report>::new();
    for line in input.split_inclusive(|&byte| byte == b'\n') {
        let line = match line.strip_suffix(b"\n") {
            Some(body) => body.strip_suffix(b"\r").unwrap_or(body),
            None => line,
        };
        let mut fields = line.split(|&byte| byte == b'\t');
        let route = fields.next().unwrap();
        let mut next_number = || number(fields.next().unwrap());
        let report = reports.entry(route).or_default();
        if next_number() >= 500 {
            report.errors += 1;
        }
        report.total += next_number();
        report.times.push(next_number());
        assert!(fields.next().is_none(), "extra field");
    }

    let mut rows: Vec<_> = reports.into_iter().collect();
    rows.sort_unstable_by_key(|(route, _)| *route);
    let mut out = io::stdout().lock();
    for (route, mut report) in rows {
        report.times.sort_unstable();
        let n = report.times.len();
        let percentile = |p: usize| report.times[(n * p - 1) / 100];
        out.write_all(route)?;
        writeln!(
            out,
            "\t{n}\t{}\t{}\t{}\t{}\t{}",
            report.errors,
            report.total,
            percentile(50),
            percentile(95),
            percentile(99)
        )?;
    }
    out.flush()
}
