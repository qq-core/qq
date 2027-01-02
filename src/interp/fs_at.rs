//! Map both directory operands through the guest descriptor table.
use super::Vm;
use super::MAX_OUT_BYTES;

// Match the hosted C ABI query, including OS-only replies for machines without a direct target.
fn process_abi() -> u64 {
    let wide = cfg!(all(target_pointer_width = "64", target_endian = "little"));
    if cfg!(windows) {
        if wide && cfg!(target_arch = "x86_64") { 0x3003e } else { 0x30000 }
    } else if cfg!(target_os = "macos") {
        if wide && cfg!(target_arch = "aarch64") { 0x200b7 } else { 0x20000 }
    } else if cfg!(target_os = "linux") {
        if wide && cfg!(target_arch = "x86_64") { 0x1003e }
        else if wide && cfg!(target_arch = "aarch64") { 0x100b7 }
        else if wide && cfg!(target_arch = "riscv64") { 0x100f3 }
        else { 0x10000 }
    } else {
        0
    }
}

impl Vm<'_> {
    #[cfg(unix)]
    pub(crate) fn stream_fd(&self, id: i64) -> Option<i32> {
        (self.stream && (0..=2).contains(&id)).then_some(id as i32)
    }

    pub(crate) fn listing(&self, dir: u64, name: &[u8]) -> Option<Vec<u8>> {
        let mut buf = Vec::new();
        let mut count = 0;
        let mut append = |kind, bytes: &[u8]| {
            if count >= 1_000_000 || bytes.len() + 2 > MAX_OUT_BYTES - buf.len() { return None; }
            count += 1;
            buf.push(kind);
            buf.extend_from_slice(bytes);
            buf.push(0);
            Some(())
        };
        if dir == u64::MAX {
            #[cfg(unix)]
            let path = <std::ffi::OsStr as std::os::unix::ffi::OsStrExt>::from_bytes(name);
            #[cfg(not(unix))]
            let path = std::str::from_utf8(name).ok()?;
            for entry in std::fs::read_dir(path).ok()? {
                let e = entry.ok()?;
                let kind = match e.file_type() {
                    Ok(ft) if ft.is_file() => 1,
                    Ok(ft) if ft.is_dir() => 2,
                    Ok(ft) if ft.is_symlink() => 3,
                    _ => 0,
                };
                append(kind, e.file_name().as_encoded_bytes())?;
            }
        } else {
            if name != b"." { return None; }
            #[cfg(any(target_os = "linux", target_os = "macos"))]
            unix::entries(self.files.get(&(dir as i64))?, append)?;
            #[cfg(not(any(target_os = "linux", target_os = "macos")))]
            return None;
        }
        Some(buf)
    }

    pub(super) fn rt_fs_at(&mut self, a: &[u64]) -> Option<u64> {
        let name = self.slice_range(a[2], a[3])?;
        let other = self.slice_range(a[4], a[5])?;
        if a[1] == 0x100 {
            let valid = a[0] == u64::MAX && name.is_empty() && other.is_empty();
            return Some(if valid { process_abi() } else { -2i64 as u64 });
        }
        #[cfg(any(target_os = "linux", target_os = "macos", windows))]
        if a[1] & 255 == 15 {
            let result = if name.is_empty() && other.is_empty() {
                self.files.get(&(a[0] as i64)).map_or(-2, |file| lock_file(file, a[1] >> 8))
            } else {
                -2
            };
            return Some(result as u64);
        }
        #[cfg(any(target_os = "linux", target_os = "macos"))]
        if a[1] & 255 == 17 {
            let result = if name.is_empty() && other.is_empty() {
                unix::regular_pair(self, a[0] as i64, (a[1] >> 8) as i64).map_or(-2, i64::from)
            } else { -2 };
            return Some(result as u64);
        }
        #[cfg(any(target_os = "linux", target_os = "macos"))]
        let result = unix::call(self, a[0] as i64, a[1], name, other);
        #[cfg(windows)]
        let result = windows(self.files.get(&(a[0] as i64)), a[1], &self.mem[name], &self.mem[other]);
        #[cfg(not(any(target_os = "linux", target_os = "macos", windows)))]
        let result = { let _ = (name, other); -2i64 };
        Some(result as u64)
    }
}

#[cfg(any(target_os = "linux", target_os = "macos", windows))]
fn lock_file(file: &std::fs::File, mode: u64) -> i64 {
    use std::fs::TryLockError;
    use std::io::ErrorKind;
    loop {
        let result = match mode {
            1 => file.lock_shared().map_err(TryLockError::Error),
            2 => file.lock().map_err(TryLockError::Error),
            3 => file.try_lock_shared(),
            4 => file.try_lock(),
            5 => {
                #[cfg(windows)]
                {
                    use std::os::windows::io::AsRawHandle;
                    // SAFETY: the owned file keeps its handle alive. The lock range starts at zero.
                    let released = unsafe { UnlockFile(file.as_raw_handle().cast(), 0, 0, u32::MAX, u32::MAX) != 0 };
                    return if released { 0 } else { -2 };
                }
                #[cfg(not(windows))]
                file.unlock().map_err(TryLockError::Error)
            }
            _ => return -2,
        };
        return match result {
            Ok(()) => 0,
            Err(TryLockError::WouldBlock) => 1,
            Err(TryLockError::Error(error)) if error.kind() == ErrorKind::Interrupted => continue,
            Err(TryLockError::Error(_)) => -2,
        };
    }
}

#[cfg(any(target_os = "linux", target_os = "macos"))]
mod unix {
    use super::super::MAX_FDS;
    use crate::interp_rt::next_free_fd;
    use std::ops::Range;
    use std::ffi::{CStr, CString, c_char, c_int, c_void};
    use std::fs::File;
    use std::io;
    use std::os::fd::{AsRawFd, FromRawFd};
    use std::os::unix::fs::{MetadataExt, PermissionsExt};

    const MAC: bool = cfg!(target_os = "macos");
    const ARM: bool = cfg!(any(target_arch = "arm", target_arch = "aarch64"));
    const NOFOLLOW: i32 = if MAC { 0x100 } else if ARM { 0x8000 } else { 0x20000 };
    const DIRECTORY: i32 = if MAC { 0x100000 } else if ARM { 0x4000 } else { 0x10000 };
    const CLOEXEC: i32 = if MAC { 0x1000000 } else { 0x80000 };
    const NONBLOCK: i32 = if MAC { 0x4 } else { 0x800 };
    const NOCTTY: i32 = if MAC { 0x20000 } else { 0x100 };
    const PATH: i32 = if MAC { 0 } else { 0x200000 };
    #[cfg(target_os = "macos")]
    const NOFOLLOW_ANY: i32 = 0x20000000;
    #[cfg(target_os = "macos")]
    const SEARCH: i32 = 0x40000000;
    const CREATE_EXCL: i32 = if MAC { 1 | 0x200 | 0x800 } else { 1 | 0x40 | 0x80 };
    const AT_REMOVEDIR: i32 = if MAC { 0x80 } else { 0x200 };
    const CWD: i32 = if MAC { -2 } else { -100 };

    #[cfg(target_os = "macos")]
    type Mode = u16;
    #[cfg(target_os = "linux")]
    type Mode = u32;

    unsafe extern "C" {
        #[cfg_attr(all(target_os = "macos", target_arch = "x86_64"), link_name = "fdopendir$INODE64")]
        fn fdopendir(fd: c_int) -> *mut c_void;
        #[cfg_attr(all(target_os = "macos", target_arch = "x86_64"), link_name = "readdir$INODE64")]
        #[cfg_attr(all(target_os = "linux", target_pointer_width = "32", target_env = "gnu"), link_name = "readdir64")]
        fn readdir(dir: *mut c_void) -> *const u8;
        fn closedir(dir: *mut c_void) -> c_int;
        #[cfg_attr(target_os = "macos", link_name = "__error")]
        #[cfg_attr(target_os = "linux", link_name = "__errno_location")]
        fn errno_ptr() -> *mut c_int;
        fn openat(dir: c_int, path: *const c_char, flags: c_int, ...) -> c_int;
        fn mkdirat(dir: c_int, path: *const c_char, mode: Mode) -> c_int;
        fn unlinkat(dir: c_int, path: *const c_char, flags: c_int) -> c_int;
        fn renameat(dir: c_int, old: *const c_char, to: c_int, new: *const c_char) -> c_int;
        fn geteuid() -> u32;
        fn fchmod(fd: c_int, mode: u32) -> c_int;
    }

    fn open(dir: i32, name: &CStr, flags: i32, mode: u32) -> io::Result<File> {
        // SAFETY: name lives through the call and the variadic mode is supplied even for reads.
        let fd = unsafe { openat(dir, name.as_ptr(), flags | NOFOLLOW | CLOEXEC, mode) };
        if fd < 0 { return Err(io::Error::last_os_error()); }
        // SAFETY: openat returned a fresh descriptor which now belongs to this File.
        Ok(unsafe { File::from_raw_fd(fd) })
    }

    #[cfg(target_os = "linux")]
    fn entry_stat(dir: i32, name: &CStr) -> io::Result<(u32, u64, u64)> {
        let m = open(dir, name, PATH, 0)?.metadata()?;
        Ok((m.mode(), m.dev(), m.ino()))
    }

    // Darwin has no O_PATH. Inspect the entry without requiring read access or following a link.
    #[cfg(target_os = "macos")]
    fn entry_stat(dir: i32, name: &CStr) -> io::Result<(u32, u64, u64)> {
        darwin_stat(dir, Some(name))
    }

    #[cfg(target_os = "macos")]
    fn darwin_stat(dir: i32, name: Option<&CStr>) -> io::Result<(u32, u64, u64)> {
        // The Darwin INODE64 ABI starts with these four fields on both arm64 and x86_64.
        #[repr(C)]
        #[derive(Default)]
        struct DarwinStat {
            dev: i32,
            mode: u16,
            _nlink: u16,
            ino: u64,
            _rest: [u64; 16],
        }
        const _: () = {
            use std::mem::offset_of;
            assert!(size_of::<DarwinStat>() == 144 && align_of::<DarwinStat>() == 8);
            assert!(offset_of!(DarwinStat, dev) == 0);
            assert!(offset_of!(DarwinStat, mode) == 4);
            assert!(offset_of!(DarwinStat, ino) == 8);
        };
        const AT_SYMLINK_NOFOLLOW: c_int = 0x20;
        unsafe extern "C" {
            #[cfg_attr(target_arch = "x86_64", link_name = "fstat$INODE64")]
            fn fstat(fd: c_int, st: *mut DarwinStat) -> c_int;
            #[cfg_attr(target_arch = "x86_64", link_name = "fstatat$INODE64")]
            fn fstatat(dir: c_int, path: *const c_char, st: *mut DarwinStat, flags: c_int) -> c_int;
        }
        let mut st = DarwinStat::default();
        // SAFETY: st matches the native struct stat and any name stays live through the call.
        let rc = unsafe {
            match name {
                Some(n) => fstatat(dir, n.as_ptr(), &mut st, AT_SYMLINK_NOFOLLOW),
                None => fstat(dir, &mut st),
            }
        };
        if rc != 0 { return Err(io::Error::last_os_error()); }
        Ok((u32::from(st.mode), st.dev as u64, st.ino))
    }

    pub(super) fn entries(dir: &File, mut append: impl FnMut(u8, &[u8]) -> Option<()>) -> Option<()> {
        // Reopening "." gives each listing its own offset, even for an O_PATH handle.
        let child = open(dir.as_raw_fd(), c".", DIRECTORY, 0).ok()?;
        // SAFETY: fdopendir takes ownership on success. On failure child still owns the fd.
        let stream = unsafe { fdopendir(child.as_raw_fd()) };
        if stream.is_null() { return None; }
        std::mem::forget(child);
        // SAFETY: stream stays open until the loop exits. readdir returns a NUL-terminated
        // d_name immediately after d_type in Linux dirent64 and Darwin's inode64 ABI.
        let ok = unsafe {
            let errno = errno_ptr();
            let ty = if MAC { 20 } else { 18 };
            loop {
                *errno = 0;
                let entry = readdir(stream);
                if entry.is_null() { break *errno == 0; }
                let name = CStr::from_ptr(entry.add(ty + 1).cast()).to_bytes();
                if name == b"." || name == b".." { continue; }
                let kind = match *entry.add(ty) { 8 => 1, 4 => 2, 10 => 3, _ => 0 };
                if append(kind, name).is_none() { break false; }
            }
        };
        // SAFETY: the only stream owner closes it exactly once on EOF, limit or error.
        (unsafe { closedir(stream) } == 0 && ok).then_some(())
    }

    // Duplicating a stream needs a spare descriptor. Closing the copy can release byte-range locks.
    #[cfg(target_os = "linux")]
    fn stream_stat(fd: i32) -> io::Result<(u32, u64, u64)> {
        // Linux uses different stat layouts on x86-64 and the generic 64-bit ABI.
        if !cfg!(all(target_pointer_width = "64", any(
            target_arch = "x86_64", target_arch = "aarch64", target_arch = "riscv64"
        ))) {
            let m = std::fs::metadata(format!("/proc/self/fd/{fd}"))?;
            return Ok((m.mode(), m.dev(), m.ino()));
        }
        #[repr(C)]
        #[derive(Default)]
        struct LinuxStat {
            dev: u64,
            ino: u64,
            #[cfg(target_arch = "x86_64")]
            _nlink: u64,
            mode: u32,
            #[cfg(target_arch = "x86_64")]
            _rest: [u64; 14],
            #[cfg(not(target_arch = "x86_64"))]
            _rest: [u64; 13],
        }
        #[cfg(target_pointer_width = "64")]
        const _: () = {
            let x64 = cfg!(target_arch = "x86_64");
            assert!(size_of::<LinuxStat>() == if x64 { 144 } else { 128 });
            assert!(std::mem::offset_of!(LinuxStat, mode) == if x64 { 24 } else { 16 });
        };
        unsafe extern "C" {
            fn fstat(fd: c_int, st: *mut LinuxStat) -> c_int;
        }
        let mut st = LinuxStat::default();
        // SAFETY: fd is a standard stream and the checked layout matches the host stat buffer.
        if unsafe { fstat(fd, &mut st) } != 0 { return Err(io::Error::last_os_error()); }
        Ok((st.mode, st.dev, st.ino))
    }

    // Only live streams have host descriptors. Captured input and output stay virtual.
    fn identity(vm: &super::Vm<'_>, id: i64, regular_only: bool) -> io::Result<Option<(u64, u64)>> {
        let (mode, dev, ino) = if let Some(file) = vm.files.get(&id) {
            let m = file.metadata()?;
            (m.mode(), m.dev(), m.ino())
        } else if vm.socks.contains_key(&id) || (regular_only && !vm.stream && matches!(id, 1 | 2)) {
            return Ok(None);
        } else if let Some(fd) = vm.stream_fd(id) {
            #[cfg(target_os = "macos")]
            let stat = darwin_stat(fd, None)?;
            #[cfg(target_os = "linux")]
            let stat = stream_stat(fd)?;
            stat
        } else {
            return Err(io::ErrorKind::InvalidInput.into());
        };
        Ok((!regular_only || mode & 0o170000 == 0o100000).then_some((dev, ino)))
    }

    pub(super) fn regular_pair(vm: &super::Vm<'_>, a: i64, b: i64) -> Option<bool> {
        let (x, y) = (identity(vm, a, true).ok()?, identity(vm, b, true).ok()?);
        Some(x.is_some() && x == y)
    }

    pub(super) fn call(vm: &mut super::Vm<'_>, guest: i64, op: u64, name: Range<usize>, other: Range<usize>) -> i64 {
        if op == 0 { return 0; }
        let (act, aux) = (op & 255, (op >> 8) as i64);
        let (files, name, other) = (&mut vm.files, &vm.mem[name], &vm.mem[other]);
        let fd = |id| files.get(&id).map(AsRawFd::as_raw_fd);
        let Some(dir) = (if act == 8 { fd(aux) } else if guest == -1 { Some(CWD) } else { fd(guest) }) else { return -2 };
        if act == 14 {
            if !(0..=0o777).contains(&aux) || !name.is_empty() || !other.is_empty() { return -2; }
            if guest == -1 { return if aux == 0 { 0 } else { -2 }; }
            let Some(file) = files.get(&guest) else { return -2 };
            return if file.set_permissions(std::fs::Permissions::from_mode(aux as u32)).is_ok() { 0 } else { -2 };
        }
        if (aux != 0 && !matches!(act, 6 | 8 | 9)) || (act != 6 && !other.is_empty()) { return -2; }
        #[cfg(target_os = "macos")]
        if act == 21 {
            if guest != -1 || name.is_empty() || name.len() >= 1024 { return -2; }
            let Ok(path) = CString::new(name) else { return -2; };
            // SAFETY: path is a live NUL-terminated string; openat returns an owned descriptor.
            let mut raw = unsafe { openat(CWD, path.as_ptr(), DIRECTORY | CLOEXEC | NOFOLLOW_ANY, 0) };
            if raw < 0 && io::Error::last_os_error().raw_os_error() == Some(13) {
                raw = unsafe { openat(CWD, path.as_ptr(), SEARCH | DIRECTORY | CLOEXEC | NOFOLLOW_ANY, 0) };
            }
            if raw < 0 { return if io::Error::last_os_error().kind() == io::ErrorKind::NotFound { -1 } else { -2 }; }
            // SAFETY: this branch is the unique owner of the newly opened descriptor.
            let file = unsafe { File::from_raw_fd(raw) };
            let Some(slot) = next_free_fd(files, 3, MAX_FDS) else { return -2; };
            files.insert(slot, file);
            return slot;
        }
        if act == 10 || act == 16 {
            if !name.is_empty() { return -2; }
            let Some(m) = files.get(&guest).and_then(|f| f.metadata().ok()) else { return -2 };
            if act == 16 {
                return if m.is_file() { i64::try_from(m.nlink()).unwrap_or(-2) } else { -2 };
            }
            // SAFETY: geteuid has no arguments or preconditions.
            return i64::from(m.is_dir() && m.uid() == unsafe { geteuid() } && m.mode() & 0o7777 == 0o700);
        }
        let limit = if cfg!(target_os = "macos") && act == 1 { 1024 } else { 256 };
        let component = |s: &[u8]| !s.is_empty() && s.len() < limit && (act == 1 || s != b"..") && !s.contains(&b'/');
        if !(component(name) || act == 1 && guest == -1 && name == b"/") { return -2; }
        let Ok(n) = CString::new(name) else { return -2 };
        if act == 11 {
            let Ok(child) = open(dir, &n, DIRECTORY, 0) else { return -2 };
            let Ok(meta) = child.metadata() else { return -2 };
            // SAFETY: the open child is owned here for the duration of both calls.
            if !meta.is_dir() || meta.uid() != unsafe { geteuid() } { return -2; }
            return if unsafe { fchmod(child.as_raw_fd(), 0o700) } == 0 { 0 } else { -2 };
        }
        let rc = match act {
            1 | 2 | 9 | 12 => {
                let flags = match act {
                    1 => PATH | DIRECTORY,
                    2 => NONBLOCK | NOCTTY,
                    12 => DIRECTORY,
                    _ if aux <= 0o7777 => CREATE_EXCL,
                    _ => return -2,
                };
                let Some(slot) = next_free_fd(files, 3, MAX_FDS) else { return -2 };
                let opened = open(dir, &n, flags, aux as u32);
                #[cfg(target_os = "macos")]
                let opened = if act == 1 && opened.as_ref().is_err_and(|e| e.raw_os_error() == Some(13)) {
                    open(dir, &n, SEARCH | DIRECTORY, 0)
                } else { opened };
                return match opened {
                    Ok(f) if act != 2 || f.metadata().is_ok_and(|m| m.is_file()) => { files.insert(slot, f); slot }
                    Ok(_) => -2,
                    Err(e) if act == 1 && e.kind() == io::ErrorKind::NotFound => -1,
                    Err(_) => -2,
                };
            }
            // SAFETY: each name is a validated CString and each fd borrows a live File or CWD.
            3 => unsafe { mkdirat(dir, n.as_ptr(), 0o700) },
            4 | 5 => unsafe { unlinkat(dir, n.as_ptr(), if act == 5 { AT_REMOVEDIR } else { 0 }) },
            6 => {
                let Some(to) = fd(aux) else { return -2 };
                if !component(other) { return -2; }
                let Ok(o) = CString::new(other) else { return -2 };
                unsafe { renameat(dir, n.as_ptr(), to, o.as_ptr()) }
            }
            7 | 8 => {
                let (mode, dev, ino) = match entry_stat(dir, &n) {
                    Ok(m) => m,
                    Err(e) if act == 7 && e.kind() == io::ErrorKind::NotFound => return -1,
                    Err(_) => return -2,
                };
                if act == 7 {
                    return match mode & 0o170000 { 0o100000 => 1, 0o040000 => 2, 0o120000 => 3, _ => 0 };
                }
                return identity(vm, guest, false).map_or(-2, |src| i64::from(src == Some((dev, ino))));
            }
            _ => return -2,
        };
        if rc == 0 { 0 } else { -2 }
    }
}

#[cfg(windows)]
fn windows(file: Option<&std::fs::File>, op: u64, name: &[u8], other: &[u8]) -> i64 {
    use std::os::windows::io::AsRawHandle;
    if op == 0 { return 2; }
    if op != 8 || name.is_empty() || !other.is_empty() { return -2; }
    let (Some(file), Ok(path)) = (file, std::str::from_utf8(name)) else { return -2 };
    if name.len() > 32766 || path.contains('\0') { return -2; }
    use std::os::windows::ffi::OsStrExt;
    let mut wide: Vec<u16> = std::ffi::OsStr::new(path).encode_wide().collect();
    wide.push(0);
    // Open the reparse point itself so identity checks never resolve a final link.
    let dst = unsafe { CreateFileW(wide.as_ptr(), 0x80, 7, std::ptr::null_mut(), 3, 0x0220_0000, std::ptr::null_mut()) };
    if dst == INVALID_HANDLE { return -2; }
    let a = file_id(file.as_raw_handle() as *mut _);
    let b = file_id(dst);
    unsafe { CloseHandle(dst); }
    match (a, b) { (Some(a), Some(b)) => i64::from(a == b), _ => -2 }
}

#[cfg(windows)]
const INVALID_HANDLE: *mut std::ffi::c_void = -1isize as *mut std::ffi::c_void;

#[cfg(windows)]
#[derive(Clone, Copy, PartialEq, Eq)]
#[repr(C)]
struct FileIdInfo { volume: u64, id: [u8; 16] }

#[cfg(windows)]
#[link(name = "kernel32")]
unsafe extern "system" {
    fn CreateFileW(path: *const u16, access: u32, share: u32, security: *mut std::ffi::c_void,
        creation: u32, flags: u32, template: *mut std::ffi::c_void) -> *mut std::ffi::c_void;
    fn GetFileInformationByHandleEx(handle: *mut std::ffi::c_void, kind: i32,
        info: *mut FileIdInfo, size: u32) -> i32;
    fn CloseHandle(handle: *mut std::ffi::c_void) -> i32;
    fn UnlockFile(handle: *mut std::ffi::c_void, off_lo: u32, off_hi: u32, len_lo: u32, len_hi: u32) -> i32;
}

#[cfg(windows)]
fn file_id(handle: *mut std::ffi::c_void) -> Option<FileIdInfo> {
    let mut id = FileIdInfo { volume: 0, id: [0; 16] };
    (unsafe { GetFileInformationByHandleEx(handle, 18, &mut id, std::mem::size_of::<FileIdInfo>() as u32) } != 0)
        .then_some(id)
}
