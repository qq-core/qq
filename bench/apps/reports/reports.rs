use std::io::{self, BufWriter, Write};
use std::{collections::HashMap, env, fs};

#[derive(Default)]
struct Report {
    errors: u64,
    total: u64,
    times: Vec<u64>,
}

fn next_number(fields: &[u8]) -> (u64, &[u8]) {
    let field = fields.strip_prefix(b"\t").expect("missing tab");
    let digits = field.strip_prefix(b"+").unwrap_or(field);
    let [first @ b'0'..=b'9', rest @ ..] = digits else {
        panic!("missing number");
    };
    let mut result = u64::from(first - b'0');
    let mut tail = rest;
    while let [byte @ b'0'..=b'9', after @ ..] = tail {
        let digit = u64::from(byte - b'0');
        result = result
            .checked_mul(10)
            .and_then(|n| n.checked_add(digit))
            .expect("integer overflow");
        tail = after;
    }
    (result, tail)
}

fn main() -> io::Result<()> {
    let input = fs::read(env::args_os().nth(1).unwrap())?;
    let mut reports = HashMap::<&[u8], Report>::new();
    let mut rest = input.as_slice();
    while !rest.is_empty() {
        let end = rest
            .iter()
            .position(|&byte| matches!(byte, b'\t' | b'\n'))
            .expect("missing fields");
        let (route, fields) = rest.split_at(end);
        let (status, fields) = next_number(fields);
        let (size, fields) = next_number(fields);
        let (latency, next) = next_number(fields);
        rest = match next {
            [] => &[],
            [b'\n', tail @ ..] | [b'\r', b'\n', tail @ ..] => tail,
            _ => panic!("expected end of row"),
        };
        let report = reports.entry(route).or_default();
        if status >= 500 {
            report.errors += 1;
        }
        report.total += size;
        report.times.push(latency);
    }

    let mut rows: Vec<_> = reports.into_iter().collect();
    rows.sort_unstable_by_key(|(route, _)| *route);
    let mut out = BufWriter::new(io::stdout().lock());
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
