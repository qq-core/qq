use std::ffi::{c_uint, c_ulong};

unsafe extern "C" {
    fn crc32(crc: c_ulong, buf: *const u8, len: c_uint) -> c_ulong;
}

fn main() {
    let mut buf = [0u8; 4096];
    for (i, byte) in buf.iter_mut().enumerate() {
        *byte = (i * 37 + 17) as u8;
    }

    let mut crc = 0;
    for _ in 0..1024 {
        // The array stays live and zlib only reads the supplied bytes.
        crc = unsafe { crc32(crc, buf.as_ptr(), buf.len() as c_uint) };
    }
    println!("{crc}");
}
