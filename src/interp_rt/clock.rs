//! Guest clocks and bounded waits.

use crate::{interp::Vm, mir::RuntimeFn};
use std::time::Duration;

// A failed monotonic read must not panic the interpreter or restart a timed wait.
#[cfg(all(any(target_os = "macos", target_os = "linux"), target_pointer_width = "64"))]
mod host {
    #[repr(C)]
    struct Timespec { sec: i64, nsec: i64 }
    unsafe extern "C" { fn clock_gettime(id: i32, ts: *mut Timespec) -> i32; }

    fn read(id: i32) -> Option<Timespec> {
        let mut ts = Timespec { sec: 0, nsec: 0 };
        // SAFETY: Darwin and Linux LP64 use two signed 64-bit fields.
        if unsafe { clock_gettime(id, &mut ts) } != 0 || !(0..1_000_000_000).contains(&ts.nsec) { return None; }
        Some(ts)
    }

    pub(crate) struct Monotonic(i128);
    impl Monotonic {
        pub(crate) fn now() -> Option<Self> {
            // CLOCK_MONOTONIC on Linux, CLOCK_UPTIME_RAW on Darwin.
            let ts = read(if cfg!(target_os = "linux") { 1 } else { 8 })?;
            if ts.sec < 0 { return None; }
            Some(Self(i128::from(ts.sec) * 1_000_000_000 + i128::from(ts.nsec)))
        }

        pub(crate) fn elapsed_ns(&self) -> Option<u64> {
            u64::try_from(Self::now()?.0 - self.0).ok()
        }
    }

    pub(crate) fn clock_ms(boot: bool) -> i64 {
        // Linux CLOCK_BOOTTIME and Darwin CLOCK_MONOTONIC both count suspended time.
        let id = if !boot { 0 } else if cfg!(target_os = "linux") { 7 } else { 6 };
        let Some(ts) = read(id) else { return i64::MIN; };
        i64::try_from(i128::from(ts.sec) * 1000 + i128::from(ts.nsec / 1_000_000)).unwrap_or(i64::MIN)
    }
}

#[cfg(not(all(any(target_os = "macos", target_os = "linux"), target_pointer_width = "64")))]
mod host {
    pub(crate) struct Monotonic(std::time::Instant);
    impl Monotonic {
        pub(crate) fn now() -> Option<Self> { Some(Self(std::time::Instant::now())) }
        pub(crate) fn elapsed_ns(&self) -> Option<u64> { self.0.elapsed().as_nanos().try_into().ok() }
    }

    pub(crate) fn clock_ms(boot: bool) -> i64 {
        if boot {
            #[cfg(windows)]
            {
                #[link(name = "kernel32")]
                unsafe extern "system" {
                    // SAFETY: No arguments or caller preconditions on supported Windows versions.
                    safe fn GetTickCount64() -> u64;
                }
                return i64::try_from(GetTickCount64()).unwrap_or(i64::MIN);
            }
            #[cfg(not(windows))]
            return i64::MIN;
        }
        let ns = match std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH) {
            Ok(d) => d.as_nanos() as i128,
            Err(e) => -(e.duration().as_nanos() as i128),
        };
        i64::try_from(ns.div_euclid(1_000_000)).unwrap_or(i64::MIN)
    }
}

pub(crate) use host::{Monotonic, clock_ms};

impl Vm<'_> {
    pub(crate) fn rt_wait(&mut self, op: RuntimeFn, args: [u64; 3], max_ns: u64) -> Option<u64> {
        let [cond_or_ns, mutex, ms] = args;
        let ns = if op == RuntimeFn::CondWaitTimeout {
            if cond_or_ns == 0 || mutex == 0 || ms == 0 {
                return Some(0);
            }
            // Stage 0 has no guest thread that can signal the condition.
            ms.saturating_mul(1_000_000)
        } else {
            cond_or_ns
        };
        self.require_os()?;
        if ns > max_ns {
            return self.trap(0x22);
        }
        std::thread::sleep(Duration::from_nanos(ns));
        Some(0)
    }
}
