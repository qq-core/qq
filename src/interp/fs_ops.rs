//! File operations that require host access, called after the interpreter's OS guard.

use super::{RuntimeFn, Vm, ok_i64};
use std::fs::{self, File, Metadata};
use std::io::{self, Seek, SeekFrom};

impl Vm<'_> {
    pub(super) fn rt_fs(&mut self, func: RuntimeFn, a: &[u64]) -> Option<u64> {
        use RuntimeFn::*;
        let fd = a[0] as i64;
        match func {
            FsLockRange => Some(lock_range(self, a) as u64),
            TruncateFd => {
                let Some(f) = self.files.get(&fd) else { return Some(u64::MAX) };
                Some(ok_i64(a[1] <= i64::MAX as u64 && retry(|| f.set_len(a[1])).is_ok()))
            }
            FileSync => {
                let Some(f) = self.files.get(&fd) else { return Some(u64::MAX) };
                Some(ok_i64(retry(|| if a[1] != 0 { f.sync_data() } else { f.sync_all() }).is_ok()))
            }
            SeekFd => {
                let Some(f) = self.files.get_mut(&fd) else { return Some(u64::MAX) };
                let from = match a[2] {
                    0 if a[1] <= i64::MAX as u64 => SeekFrom::Start(a[1]),
                    1 => SeekFrom::Current(a[1] as i64),
                    2 => SeekFrom::End(a[1] as i64),
                    _ => return Some(u64::MAX),
                };
                Some(f.seek(from).unwrap_or(u64::MAX))
            }
            PreadFd | PwriteFd => {
                if a[3] > i64::MAX as u64 { return Some(u64::MAX); }
                if a[2] == 0 { return Some(0); }
                let r = self.slice_range(a[1], a[2])?;
                let read = func == PreadFd;
                if read { self.check_write(r.start, r.len())?; }
                let Some(f) = self.files.get_mut(&fd) else { return Some(u64::MAX) };
                let buf = &mut self.mem[r];
                Some(retry(|| positioned(f, buf, a[3], read)).map_or(u64::MAX, |n| n as u64))
            }
            Stat => {
                let meta = if a[0] == 0 {
                    self.files.get(&(a[1] as i64)).and_then(|f| f.metadata().ok())
                } else {
                    let r = self.slice_range(a[1], a[2])?;
                    path_metadata(&self.mem[r])
                };
                let Some(words) = meta.and_then(stat_words) else { return Some(u64::MAX) };
                let r = self.slice_range(a[3], 24)?;
                self.check_write(r.start, r.len())?;
                for (dst, word) in self.mem[r].as_chunks_mut::<8>().0.iter_mut().zip(words) { *dst = word.to_le_bytes(); }
                Some(0)
            }
            _ => unreachable!(),
        }
    }
}

#[cfg(not(any(target_os = "linux", target_os = "macos")))]
fn lock_range(_: &Vm<'_>, _: &[u64]) -> i64 { -3 }

#[cfg(any(target_os = "linux", target_os = "macos"))]
fn lock_range(vm: &Vm<'_>, a: &[u64]) -> i64 {
    use std::os::fd::AsRawFd;

    if !cfg!(all(target_pointer_width = "64", target_endian = "little",
        any(target_arch = "x86_64", target_arch = "aarch64", target_arch = "riscv64"))) {
        return -3;
    }
    let (op, ofd) = match a[1] {
        16 => return 1,
        1..=5 => (a[1], false),
        17..=21 => (a[1] - 16, true),
        _ => return -2,
    };
    let (start, len) = (a[2], a[3]);
    if len == 0 || len > i64::MAX as u64 || start > i64::MAX as u64 - len { return -2; }
    let Some(file) = vm.files.get(&(a[0] as i64)) else { return -2 };

    #[cfg(target_os = "linux")]
    #[repr(C)]
    struct Flock { kind: i16, whence: i16, pad: i32, start: i64, len: i64, pid: i32, tail: i32 }
    #[cfg(target_os = "macos")]
    #[repr(C)]
    struct Flock { start: i64, len: i64, pid: i32, kind: i16, whence: i16 }
    unsafe extern "C" { fn fcntl(fd: i32, cmd: i32, ...) -> i32; }

    const MAC: bool = cfg!(target_os = "macos");
    const UNLOCK: i16 = 2;
    let kind = match op {
        1 | 4 => if MAC { 1 } else { 0 },
        3 => UNLOCK,
        _ => if MAC { 3 } else { 1 },
    };
    let mut range = Flock {
        kind, whence: 0, start: start as i64, len: len as i64, pid: 0,
        #[cfg(target_os = "linux")] pad: 0,
        #[cfg(target_os = "linux")] tail: 0,
    };
    // F_GETLK and F_SETLK operate on the process. The OFD commands track this open file.
    let (get, set) = match (MAC, ofd) {
        (false, false) => (5, 6),
        (false, true) => (36, 37),
        (true, false) => (7, 8),
        (true, true) => (92, 90),
    };
    let query = op >= 4;
    let cmd = if query { get } else { set };
    // SAFETY: the guest table keeps the file open and the matching flock is writable for the call.
    if unsafe { fcntl(file.as_raw_fd(), cmd, &raw mut range) } == 0 {
        return i64::from(query && range.kind != UNLOCK);
    }
    match io::Error::last_os_error().raw_os_error() {
        Some(22) if ofd => -3,
        Some(38 | 95) if !MAC => -3,
        Some(45 | 78 | 102) if MAC => -3,
        Some(e) if op <= 2 && (e == 13 || e == if MAC { 35 } else { 11 }) => 1,
        _ => -2,
    }
}

fn retry<T>(mut op: impl FnMut() -> io::Result<T>) -> io::Result<T> {
    loop {
        match op() {
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            result => return result,
        }
    }
}

#[cfg(unix)]
fn positioned(f: &mut File, buf: &mut [u8], off: u64, read: bool) -> io::Result<usize> {
    use std::os::unix::fs::FileExt;
    if read { f.read_at(buf, off) } else { f.write_at(buf, off) }
}

#[cfg(not(unix))]
fn positioned(f: &mut File, buf: &mut [u8], off: u64, read: bool) -> io::Result<usize> {
    use std::io::{Read, Write};
    // A guest descriptor is private to this interpreter. Restore its cursor even after failed I/O.
    let pos = f.stream_position()?;
    f.seek(SeekFrom::Start(off))?;
    let result = if read { f.read(buf) } else { f.write(buf) };
    f.seek(SeekFrom::Start(pos))?;
    result
}

fn path_metadata(path: &[u8]) -> Option<Metadata> {
    #[cfg(unix)]
    let path = <std::ffi::OsStr as std::os::unix::ffi::OsStrExt>::from_bytes(path);
    #[cfg(not(unix))]
    let path = std::str::from_utf8(path).ok()?;
    fs::metadata(path).ok()
}

fn stat_words(m: Metadata) -> Option<[u64; 3]> {
    if m.len() > i64::MAX as u64 { return None; }
    #[cfg(unix)]
    let (mtime, mode) = {
        use std::os::unix::fs::MetadataExt;
        (m.mtime(), u64::from(m.mode()))
    };
    #[cfg(not(unix))]
    let (mtime, mode) = {
        let seconds = match m.modified().ok()?.duration_since(std::time::UNIX_EPOCH) {
            Ok(d) => d.as_secs() as i64,
            Err(e) => -(e.duration().as_secs() as i64) - i64::from(e.duration().subsec_nanos() != 0),
        };
        let kind = if m.is_dir() { 0o040111 } else if m.is_file() { 0o100000 } else { 0 };
        (seconds, kind | if m.permissions().readonly() { 0o444 } else { 0o666 })
    };
    Some([m.len(), mtime as u64, mode])
}
