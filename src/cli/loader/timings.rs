//! Phase measurements for compilation and execution.
use crate::span::json_esc;
use std::time::Duration;

#[derive(Default, Clone, Copy)]
pub struct Timings {
    pub lex: Duration,
    pub parse: Duration,
    pub scan: Duration,
    pub check: Duration,
    pub mir_lower: Duration,
    pub mir_opt: Duration,
    pub verify: Duration,
    pub emit: Duration,
    pub link: Duration,
    pub traps_elided: usize,
}

impl Timings {
    pub fn print(&self, label: &str) {
        let (ms, tot) = (|d: Duration| d.as_secs_f64() * 1e3, self.total());
        eprintln!(
            "[timings:{label}] lex={:.2}ms parse={:.2}ms scan={:.2}ms check={:.2}ms \
             lower={:.2}ms opt={:.2}ms verify={:.2}ms emit={:.2}ms link={:.2}ms total={:.2}ms",
            ms(self.lex), ms(self.parse), ms(self.scan), ms(self.check), ms(self.mir_lower),
            ms(self.mir_opt), ms(self.verify), ms(self.emit), ms(self.link), ms(tot),
        );
    }

    pub fn print_json(&self, label: &str) {
        let (ms, tot) = (|d: Duration| d.as_secs_f64() * 1e3, self.total());
        eprintln!(
            "{{\"timings\":\"{}\",\"lex_ms\":{:.3},\"parse_ms\":{:.3},\"scan_ms\":{:.3},\
             \"check_ms\":{:.3},\"lower_ms\":{:.3},\"opt_ms\":{:.3},\"verify_ms\":{:.3},\
             \"emit_ms\":{:.3},\"link_ms\":{:.3},\"total_ms\":{:.3},\"traps_elided\":{}}}",
            json_esc(label), ms(self.lex), ms(self.parse), ms(self.scan), ms(self.check), ms(self.mir_lower),
            ms(self.mir_opt), ms(self.verify), ms(self.emit), ms(self.link), ms(tot), self.traps_elided
        );
    }

    fn total(&self) -> Duration {
        self.lex + self.parse + self.scan + self.check + self.mir_lower
            + self.mir_opt + self.verify + self.emit + self.link
    }
}
