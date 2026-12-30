//! Interpreter wake descriptors and socket controls.

use super::GuestSock;
use crate::interp::Vm;
#[cfg(unix)]
use {
    crate::interp::{MAX_SOCKS, SOCK_FD_BASE},
    std::os::unix::net::UnixStream,
};

impl Vm<'_> {
    pub(crate) fn rt_reactor(&mut self, op: u64, out: u64, fd: u64) -> Option<u64> {
        if op == 7 {
            let Some(GuestSock::Stream(stream)) = self.socks.get(&(fd as i64)) else {
                return Some(u64::MAX);
            };
            return Some(if stream.shutdown(std::net::Shutdown::Write).is_ok() { 0 } else { u64::MAX });
        }
        #[cfg(unix)]
        if op == 4 { return self.rt_wake_pair(out); }
        #[cfg(not(unix))]
        let _ = out;
        Some(u64::MAX - 2)
    }

    #[cfg(unix)]
    fn rt_wake_pair(&mut self, out: u64) -> Option<u64> {
        if out == 0 { return Some(u64::MAX); }
        let output = self.slice_range(out, 8)?;
        self.check_write(output.start, output.len())?;
        // Find both slots before creating host handles or updating the guest table.
        let mut free = (SOCK_FD_BASE..SOCK_FD_BASE + MAX_SOCKS as i64)
            .filter(|fd| !self.socks.contains_key(fd));
        let ids = free.next().zip(free.next());
        let (rx_id, tx_id) = self.tr(ids, 0x22)?;
        // AF_UNIX delivers writes to the peer buffer without a TCP input turn.
        let Ok((rx, tx)) = UnixStream::pair() else { return Some(u64::MAX); };
        if rx.set_nonblocking(true).is_err() || tx.set_nonblocking(true).is_err() { return Some(u64::MAX); }
        #[cfg(target_vendor = "apple")]
        if !suppress_sigpipe(&tx) { return Some(u64::MAX); }
        self.socks.insert(rx_id, GuestSock::WakeReader(rx));
        self.socks.insert(tx_id, GuestSock::WakeWriter(tx));
        self.mem[output].copy_from_slice(&(tx_id as u64).to_le_bytes());
        Some(rx_id as u64)
    }
}

#[cfg(target_vendor = "apple")]
pub(super) fn suppress_sigpipe(stream: &impl std::os::fd::AsRawFd) -> bool {
    use std::ffi::c_void;
    const SOL_SOCKET: i32 = 0xffff;
    const SO_NOSIGPIPE: i32 = 0x1022;
    unsafe extern "C" {
        fn setsockopt(fd: i32, level: i32, name: i32, value: *const c_void, len: u32) -> i32;
    }
    let on = 1i32;
    // SAFETY: The stream owns fd and on is a live int for the duration of setsockopt.
    unsafe {
        setsockopt(stream.as_raw_fd(), SOL_SOCKET, SO_NOSIGPIPE, (&raw const on).cast(), std::mem::size_of_val(&on) as u32) == 0
    }
}
