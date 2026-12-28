//! Datagram calls use guest socket IDs. No host pointers cross the VM boundary.

use super::{GuestSock, MAX_SOCKS, SOCK_FD_BASE, Vm, next_free_fd, ok_i64};
use std::net::{Ipv4Addr, Ipv6Addr, SocketAddr, SocketAddrV4, SocketAddrV6, UdpSocket};

const ADDR_LEN: u64 = 32;
const MAX_PACKET: u64 = 65_535;

// Yield after one packet attempt so the caller can recheck cancellation and deadlines.
fn packet_result(result: std::io::Result<usize>) -> u64 {
    match result {
        Err(e) if super::socket_interrupted(&e) => super::WOULD_BLOCK,
        other => super::socket_result(other),
    }
}

// Port and IP octets are in network order. Family and scope ID are little-endian.
fn decode(a: &[u8]) -> Option<SocketAddr> {
    let port = u16::from_be_bytes([a[2], a[3]]);
    match u16::from_le_bytes([a[0], a[1]]) {
        2 => Some(SocketAddr::V4(SocketAddrV4::new(ipv4(&a[4..]), port))),
        10 => {
            let ip = Ipv6Addr::from(<[u8; 16]>::try_from(&a[8..24]).ok()?);
            let scope = u32::from_le_bytes(a[24..28].try_into().ok()?);
            Some(SocketAddr::V6(SocketAddrV6::new(ip, port, 0, scope)))
        }
        _ => None,
    }
}

fn ipv4(a: &[u8]) -> Ipv4Addr { Ipv4Addr::new(a[0], a[1], a[2], a[3]) }

pub(super) fn encode(a: &mut [u8], addr: SocketAddr) {
    a.fill(0);
    a[2..4].copy_from_slice(&addr.port().to_be_bytes());
    match addr {
        SocketAddr::V4(v4) => {
            a[0] = 2;
            a[4..8].copy_from_slice(&v4.ip().octets());
        }
        SocketAddr::V6(v6) => {
            a[0] = 10;
            a[8..24].copy_from_slice(&v6.ip().octets());
            a[24..28].copy_from_slice(&v6.scope_id().to_le_bytes());
        }
    }
}

fn membership(s: &UdpSocket, group: SocketAddr, a: &[u8], join: bool) -> std::io::Result<()> {
    match group {
        SocketAddr::V4(g) if join => s.join_multicast_v4(g.ip(), &ipv4(&a[8..])),
        SocketAddr::V4(g) => s.leave_multicast_v4(g.ip(), &ipv4(&a[8..])),
        SocketAddr::V6(g) if join => s.join_multicast_v6(g.ip(), g.scope_id()),
        SocketAddr::V6(g) => s.leave_multicast_v6(g.ip(), g.scope_id()),
    }
}

#[cfg(any(unix, windows))]
fn buffer_size(socket: &UdpSocket, op: u64, n: u64) -> u64 {
    #[cfg(unix)]
    use std::{ffi::c_void, os::fd::AsRawFd};
    #[cfg(windows)]
    use std::{ffi::c_char, os::windows::io::{AsRawSocket, RawSocket}};

    // Only use socket option numbers on hosts with a known ABI.
    let (level, recv, send) = if cfg!(any(
        windows, target_vendor = "apple", target_os = "freebsd", target_os = "openbsd", target_os = "netbsd",
    )) {
        (0xffff, 0x1002, 0x1001)
    } else if cfg!(all(any(target_os = "linux", target_os = "android"),
        any(target_arch = "x86", target_arch = "x86_64", target_arch = "arm", target_arch = "aarch64", target_arch = "riscv64"))) {
        (1, 8, 7)
    } else { return u64::MAX; };
    #[cfg(unix)]
    unsafe extern "C" {
        fn getsockopt(fd: i32, level: i32, opt: i32, value: *mut c_void, len: *mut u32) -> i32;
        fn setsockopt(fd: i32, level: i32, opt: i32, value: *const c_void, len: u32) -> i32;
    }
    #[cfg(windows)]
    #[link(name = "ws2_32")]
    unsafe extern "system" {
        fn getsockopt(fd: RawSocket, level: i32, opt: i32, value: *mut c_char, len: *mut i32) -> i32;
        fn setsockopt(fd: RawSocket, level: i32, opt: i32, value: *const c_char, len: i32) -> i32;
    }
    #[cfg(unix)]
    let fd = socket.as_raw_fd();
    #[cfg(windows)]
    let fd = socket.as_raw_socket();
    let opt = if op & 1 != 0 { recv } else { send };
    let mut size = std::mem::size_of::<i32>() as _;
    if op < 9 {
        let Ok(value @ 1..) = i32::try_from(n) else { return u64::MAX; };
        // SAFETY: the socket is borrowed, and this option reads exactly one int.
        return ok_i64(unsafe { setsockopt(fd, level, opt, (&raw const value).cast(), size) } == 0);
    }
    let mut value = 0i32;
    // SAFETY: both outputs live through this call. The size bounds the write to one int.
    if unsafe { getsockopt(fd, level, opt, (&raw mut value).cast(), &mut size) } != 0 { return u64::MAX; }
    u64::try_from(value).unwrap_or(u64::MAX)
}

#[cfg(not(any(unix, windows)))]
fn buffer_size(_: &UdpSocket, _: u64, _: u64) -> u64 { u64::MAX }

impl Vm<'_> {
    pub(super) fn rt_udp(&mut self, op: u64, data: u64, addr: u64, n: u64, fd: i64) -> Option<u64> {
        if addr == 0 || op > 12 || (op != 0 && !(0..=i64::from(i32::MAX)).contains(&fd)) { return Some(u64::MAX); }
        if matches!(op, 4..=6) && (n > MAX_PACKET || (n > 0 && data == 0)) { return Some(u64::MAX); }
        let a = self.slice_range(addr, ADDR_LEN)?;
        if matches!(op, 2 | 3 | 6) { self.check_write(a.start, a.len())?; }
        if op == 0 {
            let Some(bind) = decode(&self.mem[a]) else { return Some(u64::MAX); };
            let id = self.tr(next_free_fd(&self.socks, SOCK_FD_BASE, MAX_SOCKS), 0x22)?;
            let Ok(socket) = UdpSocket::bind(bind) else { return Some(u64::MAX); };
            if socket.set_nonblocking(true).is_err() { return Some(u64::MAX); }
            self.socks.insert(id, GuestSock::Datagram(socket, Vec::new()));
            return Some(id as u64);
        }
        let buf = if matches!(op, 4..=6) {
            let b = self.slice_range(data, n)?;
            if op == 6 { self.check_write(b.start, b.len())?; }
            b
        } else { 0..0 };
        let Some(GuestSock::Datagram(s, packet)) = self.socks.get_mut(&fd) else { return Some(u64::MAX); };
        Some(match op {
            1 | 5 | 11 | 12 => {
                let Some(peer) = decode(&self.mem[a.clone()]) else { return Some(u64::MAX); };
                match op {
                    1 => ok_i64(s.connect(peer).is_ok()),
                    5 => packet_result(s.send_to(&self.mem[buf], peer)),
                    _ => ok_i64(membership(s, peer, &self.mem[a], op == 11).is_ok()),
                }
            }
            2 | 3 => {
                let result = if op == 2 { s.local_addr() } else { s.peer_addr() };
                let Ok(peer) = result else { return Some(u64::MAX); };
                encode(&mut self.mem[a], peer);
                0
            }
            4 => packet_result(s.send(&self.mem[buf])),
            6 => {
                // Read an extra byte to distinguish an exact fit from truncation.
                // Winsock reports an error for short buffers, so give it room for any packet.
                let need = if cfg!(windows) { MAX_PACKET as usize } else { buf.len() + 1 };
                if packet.len() < need { packet.resize(need, 0); }
                packet_result(s.recv_from(packet).map(|(count, peer)| {
                    let copied = count.min(buf.len());
                    self.mem[buf.start..buf.start + copied].copy_from_slice(&packet[..copied]);
                    encode(&mut self.mem[a], peer);
                    count.min(buf.len() + 1)
                }))
            }
            7..=10 => buffer_size(s, op, n),
            _ => u64::MAX,
        })
    }
}

#[cfg(windows)]
#[test]
fn winsock_packet_status() {
    // Rust does not always classify WSAEINTR as Interrupted.
    let status = |code| packet_result(Err(std::io::Error::from_raw_os_error(code))) as i64;
    assert_eq!(status(10004), -11);
    assert_eq!(status(10035), -11);
    assert_eq!(status(10040), -1);
}
