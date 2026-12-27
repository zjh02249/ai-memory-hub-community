//! Session secrets stay out of API query strings and server logs.
use std::fmt::Write;
use std::io;

pub fn hex(input: &[u8]) -> String {
    let mut text = String::with_capacity(input.len() * 2);
    for byte in input {
        write!(&mut text, "{byte:02x}").expect("writing to String");
    }
    text
}

#[cfg(windows)]
fn random_bytes(bytes: &mut [u8; 32]) -> io::Result<()> {
    #[link(name = "bcrypt")]
    unsafe extern "system" {
        fn BCryptGenRandom(
            alg: *mut std::ffi::c_void,
            buffer: *mut u8,
            len: u32,
            flags: u32,
        ) -> i32;
    }
    // SAFETY: a valid 32-byte buffer, system-preferred RNG, no algorithm handle.
    let status = unsafe { BCryptGenRandom(std::ptr::null_mut(), bytes.as_mut_ptr(), 32, 2) };
    if status == 0 {
        Ok(())
    } else {
        Err(io::Error::other("No system randomness"))
    }
}

#[cfg(not(windows))]
fn random_bytes(bytes: &mut [u8; 32]) -> io::Result<()> {
    use std::io::Read;
    std::fs::File::open("/dev/urandom")?.read_exact(bytes)
}

pub fn new_token() -> io::Result<String> {
    let mut bytes = [0; 32];
    random_bytes(&mut bytes)?;
    Ok(hex(&bytes))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tokens_are_distinct_and_url_safe() {
        let first = new_token().unwrap();
        assert_eq!(first.len(), 64);
        assert!(first.bytes().all(|c| c.is_ascii_hexdigit()));
        assert_ne!(first, new_token().unwrap());
        assert_eq!(hex("茶".as_bytes()), "e88cb6");
    }
}
