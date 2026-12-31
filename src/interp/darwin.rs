//! The macOS interpreter passes only checked guest bytes to Security.framework.
use super::Vm;
use std::ffi::c_void;
use std::ptr::{NonNull, null, null_mut};

type Ref = *mut c_void;

#[link(name = "CoreFoundation", kind = "framework")]
unsafe extern "C" {
    fn CFRelease(obj: Ref);
    fn CFDataCreate(allocator: Ref, bytes: *const u8, len: isize) -> Ref;
    fn CFStringCreateWithBytes(allocator: Ref, bytes: *const u8, len: isize, encoding: u32, external: u8) -> Ref;
    fn CFArrayCreate(allocator: Ref, values: *const Ref, count: isize, callbacks: *const c_void) -> Ref;
}

#[link(name = "Security", kind = "framework")]
unsafe extern "C" {
    fn SecCertificateCreateWithData(allocator: Ref, data: Ref) -> Ref;
    fn SecPolicyCreateSSL(server: u8, host: Ref) -> Ref;
    fn SecPolicyCreateRevocation(flags: usize) -> Ref;
    fn SecTrustCreateWithCertificates(chain: Ref, policies: Ref, trust: *mut Ref) -> i32;
    fn SecTrustSetNetworkFetchAllowed(trust: Ref, allow: u8) -> i32;
    fn SecTrustEvaluateWithError(trust: Ref, error: *mut Ref) -> bool;
}

// Every successful Create transfers one retained reference, including a non-null out parameter.
#[repr(transparent)]
struct Owned(NonNull<c_void>);

impl Drop for Owned {
    fn drop(&mut self) {
        // SAFETY: Each handle is released exactly once after its last use.
        unsafe { CFRelease(self.0.as_ptr()) }
    }
}

fn owned(obj: Ref) -> Option<Owned> { NonNull::new(obj).map(Owned) }

fn array(items: &[Owned]) -> Option<Owned> {
    // SAFETY: Owned has pointer layout. Null callbacks borrow the live elements through evaluation.
    unsafe { owned(CFArrayCreate(null_mut(), items.as_ptr().cast(), items.len() as isize, null())) }
}

fn verify(chain: &[&[u8]], host: &[u8]) -> Option<bool> {
    // SAFETY: The bounded inputs stay live through copying and all framework objects have scoped owners.
    unsafe {
        let name = owned(CFStringCreateWithBytes(null_mut(), host.as_ptr(), host.len() as isize, 0x08000100, 0))?;
        let rules = [
            owned(SecPolicyCreateSSL(1, name.0.as_ptr()))?,
            owned(SecPolicyCreateRevocation(3 | 16))?, // Cached OCSP or CRL only.
        ];
        let policies = array(&rules)?;
        let mut certs = Vec::with_capacity(chain.len());
        for der in chain {
            let data = owned(CFDataCreate(null_mut(), der.as_ptr(), der.len() as isize))?;
            certs.push(owned(SecCertificateCreateWithData(null_mut(), data.0.as_ptr()))?);
        }
        let list = array(&certs)?;
        let mut out = null_mut();
        let status = SecTrustCreateWithCertificates(list.0.as_ptr(), policies.0.as_ptr(), &mut out);
        let trust = owned(out)?;
        Some(status == 0 && SecTrustSetNetworkFetchAllowed(trust.0.as_ptr(), 0) == 0
            && SecTrustEvaluateWithError(trust.0.as_ptr(), null_mut()))
    }
}

impl Vm<'_> {
    fn view(&mut self, addr: u64) -> Option<(u64, u64)> {
        let off = self.slice_range(addr, 16)?.start;
        Some((self.read_u64_at(off), self.read_u64_at(off + 8)))
    }

    pub(super) fn rt_darwin_policy(&mut self, args: &[u64]) -> Option<u64> {
        self.require_os()?;
        let &[chain, name] = args else { return Some(0) };
        let (base, count) = self.view(chain)?;
        let (p, n) = self.view(name)?;
        if !(1..=16).contains(&count) || !(1..=254).contains(&n) { return Some(0); }
        let host = self.slice_range(p, n)?;
        let items = self.slice_range(base, count * 16)?;
        let mut remaining = 1_048_576;
        let mut ranges = Vec::with_capacity(count as usize);
        for off in items.step_by(16) {
            let len = self.read_u64_at(off + 8);
            if len == 0 || len > remaining { return Some(0); }
            remaining -= len;
            ranges.push(self.slice_range(self.read_u64_at(off), len)?);
        }
        let bytes = &self.mem[host];
        let host = bytes.strip_suffix(b".").unwrap_or(bytes);
        if host.is_empty() || host.len() > 253 { return Some(0); }
        let ders: Vec<_> = ranges.into_iter().map(|r| &self.mem[r]).collect();
        Some(u64::from(verify(&ders, host).unwrap_or(false)))
    }
}
