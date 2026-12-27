//! Outbound TCP in the interpreter. The timeout begins after name resolution.

use super::poll::Budget;
use std::net::{SocketAddr, TcpStream, ToSocketAddrs};

pub(super) fn open(host: &str, port: u16, ms: i32) -> Option<TcpStream> {
    let (numeric, resolved);
    let addresses = if let Ok(ip) = host.parse() {
        numeric = SocketAddr::new(ip, port);
        std::slice::from_ref(&numeric)
    } else {
        resolved = (host, port).to_socket_addrs().ok()?;
        resolved.as_slice()
    };
    let mut targets = addresses.iter().filter(|a| a.is_ipv4()).chain(addresses.iter().filter(|a| a.is_ipv6()));
    if ms == 0 { return targets.find_map(|addr| TcpStream::connect(*addr).ok()); }
    timed(targets.copied(), Budget::start(ms)?)
}

#[cfg(not(all(
    any(target_os = "linux", target_os = "macos"), target_pointer_width = "64",
    any(target_arch = "x86_64", target_arch = "aarch64", target_arch = "riscv64")
)))]
fn timed(targets: impl Iterator<Item = SocketAddr>, budget: Budget) -> Option<TcpStream> {
    for addr in targets {
        let ms = budget.remaining()?;
        if ms == 0 { break; }
        let remaining = std::time::Duration::from_millis(ms as u64);
        if let Ok(s) = TcpStream::connect_timeout(&addr, remaining) { return Some(s); }
    }
    None
}

#[cfg(all(
    any(target_os = "linux", target_os = "macos"), target_pointer_width = "64",
    any(target_arch = "x86_64", target_arch = "aarch64", target_arch = "riscv64")
))]
fn timed(targets: impl Iterator<Item = SocketAddr>, budget: Budget) -> Option<TcpStream> {
    // TcpStream::connect_timeout reads an infallible Instant internally, including after EINTR.
    fn begin(addr: SocketAddr) -> Option<(TcpStream, bool)> {
        use std::io::{self, ErrorKind};
        use std::os::fd::FromRawFd;

        const DARWIN: bool = cfg!(target_os = "macos");
        const SOCK_STREAM: i32 = 1;
        const SOCK_CLOEXEC: i32 = if DARWIN { 0 } else { 0o2000000 };
        const EINPROGRESS: i32 = if DARWIN { 36 } else { 115 };
        unsafe extern "C" {
            fn socket(family: i32, kind: i32, protocol: i32) -> i32;
            fn connect(fd: i32, addr: *const u8, len: u32) -> i32;
        }

        #[repr(align(4))]
        struct Address([u8; 32]);
        let mut storage = Address([0; 32]);
        let bytes = &mut storage.0;
        super::udp::encode(bytes, addr);
        let (family, len): (u16, u8) = match addr {
            SocketAddr::V4(_) => (2, 16),
            SocketAddr::V6(v6) => {
                bytes[4..8].copy_from_slice(&v6.flowinfo().to_be_bytes());
                bytes[24..28].copy_from_slice(&v6.scope_id().to_ne_bytes());
                (if DARWIN { 30 } else { 10 }, 28)
            }
        };
        let header = if DARWIN { [len, family as u8] } else { family.to_ne_bytes() };
        bytes[..2].copy_from_slice(&header);

        // SAFETY: The selected hosts use these socket constants. A successful call transfers one fresh fd.
        let fd = unsafe { socket(i32::from(family), SOCK_STREAM | SOCK_CLOEXEC, 0) };
        if fd < 0 { return None; }
        // SAFETY: The stream takes sole ownership before any fallible operation.
        let stream = unsafe { TcpStream::from_raw_fd(fd) };
        #[cfg(target_os = "macos")]
        {
            const F_SETFD: i32 = 2;
            const FD_CLOEXEC: i32 = 1;
            unsafe extern "C" { fn fcntl(fd: i32, cmd: i32, ...) -> i32; }
            // SAFETY: The live socket accepts an int argument for F_SETFD.
            if unsafe { fcntl(fd, F_SETFD, FD_CLOEXEC) } < 0 || !super::reactor::suppress_sigpipe(&stream) {
                return None;
            }
        }
        stream.set_nonblocking(true).ok()?;
        // SAFETY: The socket stays open and the initialized address covers the family-specific length.
        let pending = unsafe { connect(fd, bytes.as_ptr(), u32::from(len)) } < 0;
        if pending {
            let e = io::Error::last_os_error();
            if e.raw_os_error() != Some(EINPROGRESS) && e.kind() != ErrorKind::Interrupted { return None; }
        }
        Some((stream, pending))
    }

    for (i, addr) in targets.enumerate() {
        if i != 0 && budget.remaining()? == 0 { break; }
        let Some((stream, pending)) = begin(addr) else { continue; };
        // A failed wait ends the entire dial. A refused address still allows fallback.
        if pending && (!budget.writable(&stream)? || !matches!(stream.take_error(), Ok(None))) { continue; }
        if stream.set_nonblocking(false).is_ok() { return Some(stream); }
    }
    None
}
