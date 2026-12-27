//! Bounded, single-request HTTP for the local dashboard.
//!
//! The caller must bind only to loopback, set socket read/write timeouts, and
//! close each connection after one response. No pipelined request is executed.

use std::io::{self, Read, Write};

const MAX_HEADER: usize = 8192;
const MAX_BODY: usize = 512;

#[derive(Debug, PartialEq)]
pub enum Request {
    Asset(&'static str),
    Index,
    Refresh,
    Read(String, String),
    Search(String),
    Ping,
    Close,
}

fn digest(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn session_matches(given: &str, expected: &str) -> bool {
    if given.len() != expected.len() {
        return false;
    }
    given
        .bytes()
        .zip(expected.bytes())
        .fold(0_u8, |n, (a, b)| n | (a ^ b))
        == 0
}

fn plain_text(value: &str) -> bool {
    let mut parts = value.split(';').map(str::trim);
    if !parts
        .next()
        .is_some_and(|p| p.eq_ignore_ascii_case("text/plain"))
    {
        return false;
    }
    match (parts.next(), parts.next()) {
        (None, None) => true,
        (Some(parameter), None) => parameter.split_once('=').is_some_and(|(name, value)| {
            name.trim().eq_ignore_ascii_case("charset")
                && value.trim().eq_ignore_ascii_case("utf-8")
        }),
        _ => false,
    }
}

fn header_name(value: &str) -> bool {
    !value.is_empty()
        && value
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"!#$%&'*+-.^_`|~".contains(&b))
}

fn read_part(stream: &mut impl Read, buffer: &mut [u8]) -> Result<usize, u16> {
    loop {
        match stream.read(buffer) {
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(e)
                if matches!(
                    e.kind(),
                    io::ErrorKind::TimedOut | io::ErrorKind::WouldBlock
                ) =>
            {
                return Err(408);
            }
            Err(_) => return Err(400),
            Ok(n) => return Ok(n),
        }
    }
}

/// Parse one request. Buffered bytes beyond Content-Length are rejected.
/// Later bytes are never interpreted because the caller closes the connection.
pub fn receive(stream: &mut impl Read, host: &str, token: &str) -> Result<Request, u16> {
    if !host.strip_prefix("127.0.0.1:").is_some_and(|p| {
        !p.is_empty()
            && p.bytes().all(|b| b.is_ascii_digit())
            && p.parse::<u16>().is_ok_and(|n| n > 0)
    }) || !digest(token)
    {
        return Err(500);
    }
    let mut bytes = Vec::with_capacity(1024);
    let mut part = [0_u8; 1024];
    let end = loop {
        let n = read_part(stream, &mut part)?;
        if n == 0 {
            return Err(400);
        }
        bytes.extend_from_slice(&part[..n]);
        if let Some(index) = bytes.windows(4).position(|s| s == b"\r\n\r\n") {
            if index + 4 > MAX_HEADER {
                return Err(431);
            }
            break index + 4;
        }
        if bytes.len() >= MAX_HEADER {
            return Err(431);
        }
    };
    let header = std::str::from_utf8(&bytes[..end - 4]).map_err(|_| 400_u16)?;
    if !header.is_ascii() {
        return Err(400);
    }
    let mut lines = header.split("\r\n");
    let first = lines.next().ok_or(400_u16)?;
    let mut words = first.split(' ');
    let method = words.next().ok_or(400_u16)?;
    let path = words.next().ok_or(400_u16)?;
    if words.next() != Some("HTTP/1.1") || words.next().is_some() {
        return Err(400);
    }
    let mut fields = std::collections::HashMap::new();
    for line in lines {
        let (name, value) = line.split_once(':').ok_or(400_u16)?;
        if !header_name(name) || value.bytes().any(|b| b < 32 && b != b'\t' || b == 127) {
            return Err(400);
        }
        let name = name.to_ascii_lowercase();
        if fields
            .insert(name, value.trim_matches([' ', '\t']))
            .is_some()
        {
            return Err(400);
        }
    }
    if fields.get("host").copied() != Some(host) {
        return Err(403);
    }
    if ["transfer-encoding", "expect", "upgrade"]
        .iter()
        .any(|key| fields.contains_key(*key))
    {
        return Err(400);
    }
    let length = match fields.get("content-length") {
        Some(value) if !value.is_empty() && value.bytes().all(|b| b.is_ascii_digit()) => {
            value.parse::<usize>().map_err(|_| 413_u16)?
        }
        Some(_) => return Err(400),
        None if method == "GET" => 0,
        None => return Err(411),
    };
    if length > MAX_BODY {
        return Err(413);
    }
    if method == "GET" {
        if length != 0 || bytes.len() != end {
            return Err(400);
        }
        return match path {
            "/" => Ok(Request::Asset("/")),
            "/app.js" => Ok(Request::Asset("/app.js")),
            "/style.css" => Ok(Request::Asset("/style.css")),
            "/demo.js" => Ok(Request::Asset("/demo.js")),
            "/mark.svg" => Ok(Request::Asset("/mark.svg")),
            "/atlas.js" => Ok(Request::Asset("/atlas.js")),
            _ => Err(404),
        };
    }
    if method != "POST" {
        return Err(405);
    }
    if fields.get("origin").copied() != Some(format!("http://{host}").as_str())
        || !fields
            .get("x-hub-session")
            .is_some_and(|value| session_matches(value, token))
    {
        return Err(403);
    }
    if !fields
        .get("content-type")
        .is_some_and(|value| plain_text(value))
    {
        return Err(415);
    }
    if !matches!(
        path,
        "/api/index" | "/api/refresh" | "/api/read" | "/api/search" | "/api/ping" | "/api/close"
    ) {
        return Err(404);
    }
    let path = path.to_owned();
    if bytes.len() > end + length {
        return Err(400);
    }
    while bytes.len() < end + length {
        let n = read_part(stream, &mut part)?;
        if n == 0 || bytes.len() + n > end + length {
            return Err(400);
        }
        bytes.extend_from_slice(&part[..n]);
    }
    let body = std::str::from_utf8(&bytes[end..]).map_err(|_| 400_u16)?;
    match path.as_str() {
        "/api/read" => {
            let (entry, version) = body.split_once(' ').ok_or(400_u16)?;
            if !digest(entry) || !(version == "current" || digest(version)) {
                return Err(400);
            }
            Ok(Request::Read(entry.to_owned(), version.to_owned()))
        }
        "/api/search" if !body.chars().any(char::is_control) => {
            Ok(Request::Search(body.to_owned()))
        }
        "/api/search" => Err(400),
        _ if !body.is_empty() => Err(400),
        "/api/index" => Ok(Request::Index),
        "/api/refresh" => Ok(Request::Refresh),
        "/api/ping" => Ok(Request::Ping),
        "/api/close" => Ok(Request::Close),
        _ => Err(404),
    }
}

/// Write a non-cacheable response and instruct the client to close its socket.
pub fn respond(stream: &mut impl Write, code: u16, mime: &str, body: &[u8]) -> io::Result<()> {
    if !(100..=599).contains(&code)
        || mime.is_empty()
        || !mime.is_ascii()
        || mime.bytes().any(|b| b < 32 || b == 127)
    {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "invalid response metadata",
        ));
    }
    let reason = match code {
        200 => "OK",
        400 => "Bad Request",
        403 => "Forbidden",
        404 => "Not Found",
        405 => "Method Not Allowed",
        408 => "Request Timeout",
        411 => "Length Required",
        413 => "Content Too Large",
        415 => "Unsupported Media Type",
        431 => "Request Header Fields Too Large",
        500 => "Internal Server Error",
        503 => "Service Unavailable",
        _ => "Response",
    };
    write!(
        stream,
        "HTTP/1.1 {code} {reason}\r\nContent-Type: {mime}\r\nContent-Length: {}\r\nConnection: close\r\nCache-Control: no-store\r\nPragma: no-cache\r\nReferrer-Policy: no-referrer\r\nX-Content-Type-Options: nosniff\r\nX-Frame-Options: DENY\r\nCross-Origin-Resource-Policy: same-origin\r\nPermissions-Policy: camera=(), microphone=(), geolocation=()\r\nContent-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; object-src 'none'\r\n\r\n",
        body.len()
    )?;
    stream.write_all(body)?;
    stream.flush()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Cursor;
    const HOST: &str = "127.0.0.1:42001";
    const TOKEN: &str = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";

    fn post(path: &str, body: &str) -> String {
        format!(
            "POST {path} HTTP/1.1\r\nHost: {HOST}\r\nOrigin: http://{HOST}\r\nX-Hub-Session: {TOKEN}\r\nContent-Type: text/plain;charset=UTF-8\r\nContent-Length: {}\r\n\r\n{body}",
            body.len()
        )
    }
    fn parse(raw: impl AsRef<[u8]>) -> Result<Request, u16> {
        receive(&mut Cursor::new(raw.as_ref()), HOST, TOKEN)
    }

    #[test]
    fn routes_are_explicit() {
        for path in [
            "/",
            "/app.js",
            "/style.css",
            "/demo.js",
            "/mark.svg",
            "/atlas.js",
        ] {
            assert_eq!(
                parse(format!("GET {path} HTTP/1.1\r\nHost: {HOST}\r\n\r\n")),
                Ok(Request::Asset(path))
            );
        }
        for (path, request) in [
            ("/api/index", Request::Index),
            ("/api/refresh", Request::Refresh),
            ("/api/ping", Request::Ping),
            ("/api/close", Request::Close),
        ] {
            assert_eq!(parse(post(path, "")), Ok(request));
            assert_eq!(parse(post(path, "x")), Err(400));
        }
        for path in [
            "/../index",
            "/%2e%2e/index",
            "/?token=x",
            "/api/index?x=1",
            "http://localhost/",
            "/api/unknown",
        ] {
            assert_eq!(parse(post(path, "")), Err(404));
        }
    }

    #[test]
    fn read_and_search_body_formats() {
        assert_eq!(
            parse(post("/api/read", &format!("{TOKEN} current"))),
            Ok(Request::Read(TOKEN.into(), "current".into()))
        );
        assert_eq!(
            parse(post("/api/read", &format!("{TOKEN} {TOKEN}"))),
            Ok(Request::Read(TOKEN.into(), TOKEN.into()))
        );
        for body in [
            "",
            "x current",
            "../private current",
            &format!("{TOKEN} current extra"),
            &format!("{} current", TOKEN.to_uppercase()),
        ] {
            assert_eq!(parse(post("/api/read", body)), Err(400));
        }
        assert_eq!(
            parse(post("/api/search", "示例 memory")),
            Ok(Request::Search("示例 memory".into()))
        );
        for body in ["line\nnext", "tab\t", "\0", "\u{0085}"] {
            assert_eq!(parse(post("/api/search", body)), Err(400));
        }
        assert_eq!(
            parse(post("/api/search", &"a".repeat(512))),
            Ok(Request::Search("a".repeat(512)))
        );
        assert_eq!(parse(post("/api/search", &"a".repeat(513))), Err(413));
    }

    #[test]
    fn exact_host_origin_and_session_are_required() {
        let valid = post("/api/index", "");
        for (old, new) in [
            (format!("Host: {HOST}"), "Host: localhost:42001".into()),
            (format!("Origin: http://{HOST}"), "Origin: null".into()),
            (
                format!("Origin: http://{HOST}"),
                "Origin: http://127.0.0.1:42002".into(),
            ),
            (
                format!("X-Hub-Session: {TOKEN}"),
                format!("X-Hub-Session: {}", "0".repeat(64)),
            ),
        ] {
            assert_eq!(parse(valid.replace(&old, &new)), Err(403));
        }
        for header in [
            format!("Host: {HOST}\r\n"),
            format!("Origin: http://{HOST}\r\n"),
            format!("X-Hub-Session: {TOKEN}\r\n"),
        ] {
            assert_eq!(parse(valid.replace(&header, "")), Err(403));
        }
    }

    #[test]
    fn critical_duplicate_headers_and_transfer_encodings_fail() {
        let valid = post("/api/index", "");
        for duplicate in [
            format!("hOsT: {HOST}"),
            format!("Origin: http://{HOST}"),
            format!("X-Hub-Session: {TOKEN}"),
            "Content-Length: 0".into(),
            "Content-Type: text/plain".into(),
            "Transfer-Encoding: chunked".into(),
            "Expect: 100-continue".into(),
            "Upgrade: websocket".into(),
        ] {
            assert_eq!(
                parse(valid.replace("\r\n\r\n", &format!("\r\n{duplicate}\r\n\r\n"))),
                Err(400)
            );
        }
    }

    #[test]
    fn content_type_parameters_are_bounded() {
        for mime in [
            "text/plain",
            "TEXT/PLAIN; CHARSET = UTF-8",
            "text/plain ; charset=utf-8",
        ] {
            assert_eq!(
                parse(post("/api/index", "").replace("text/plain;charset=UTF-8", mime)),
                Ok(Request::Index)
            );
        }
        for mime in [
            "application/json",
            "text/plain;charset=latin-1",
            "text/plain;charset=utf-8;foo=bar",
            "text/plain;",
            "text/plain;utf-8",
        ] {
            assert_eq!(
                parse(post("/api/index", "").replace("text/plain;charset=UTF-8", mime)),
                Err(415)
            );
        }
    }

    #[test]
    fn length_is_mandatory_and_exact() {
        let valid = post("/api/search", "abc");
        assert_eq!(parse(valid.replace("Content-Length: 3\r\n", "")), Err(411));
        for length in ["-1", "+3", "3,3", "3 3"] {
            assert_eq!(
                parse(valid.replace("Content-Length: 3", &format!("Content-Length: {length}"))),
                Err(400)
            );
        }
        for length in ["2", "4"] {
            assert_eq!(
                parse(valid.replace("Content-Length: 3", &format!("Content-Length: {length}"))),
                Err(400)
            );
        }
        assert_eq!(parse(format!("{valid}GET / HTTP/1.1\r\n\r\n")), Err(400));
        assert_eq!(
            parse(valid.replace(
                "Content-Length: 3",
                "Content-Length: 999999999999999999999999999"
            )),
            Err(413)
        );
    }

    #[test]
    fn malformed_http_and_header_limits_fail() {
        let valid = post("/api/index", "");
        for raw in [
            valid.replace("HTTP/1.1", "HTTP/1.0"),
            valid.replace("POST /", "POST  /"),
            valid.replace("Host:", "Host :"),
            valid.replace("Host:", " Host:"),
            valid.replace("Host:", "Bad\0Name:"),
            valid.replace("Host:", "Bad\nName:"),
            valid.replace("\r\n", "\n"),
            valid.replace("Host:", "Host:\0"),
        ] {
            assert_eq!(parse(raw), Err(400));
        }
        assert_eq!(
            parse(format!(
                "GET / HTTP/1.1\r\nHost: {HOST}\r\nX-Large: {}\r\n\r\n",
                "x".repeat(MAX_HEADER)
            )),
            Err(431)
        );
        assert_eq!(parse("x".repeat(MAX_HEADER)), Err(431));
        assert_eq!(parse(valid.replace("POST", "OPTIONS")), Err(405));
        assert_eq!(parse(valid.replace("POST", "GET")), Err(404));
    }

    struct Fragmented<'a> {
        data: &'a [u8],
        width: usize,
    }
    impl Read for Fragmented<'_> {
        fn read(&mut self, out: &mut [u8]) -> io::Result<usize> {
            let size = out.len().min(self.width).min(self.data.len());
            out[..size].copy_from_slice(&self.data[..size]);
            self.data = &self.data[size..];
            Ok(size)
        }
    }
    #[test]
    fn fragmented_input_is_supported() {
        let raw = post("/api/search", "片段正文");
        for width in [1, 2, 3, 7, 64] {
            assert_eq!(
                receive(
                    &mut Fragmented {
                        data: raw.as_bytes(),
                        width
                    },
                    HOST,
                    TOKEN
                ),
                Ok(Request::Search("片段正文".into()))
            );
        }
        let mut invalid = post("/api/search", "x").into_bytes();
        *invalid.last_mut().unwrap() = 255;
        assert_eq!(parse(invalid), Err(400));
    }

    #[test]
    fn responses_bound_metadata_and_preserve_binary_body() {
        let mut result = Vec::new();
        respond(&mut result, 200, "application/octet-stream", &[0, 255]).unwrap();
        let end = result.windows(4).position(|s| s == b"\r\n\r\n").unwrap() + 4;
        let header = std::str::from_utf8(&result[..end]).unwrap();
        for expected in [
            "Content-Length: 2\r\n",
            "Connection: close\r\n",
            "Cache-Control: no-store\r\n",
            "Referrer-Policy: no-referrer\r\n",
            "X-Frame-Options: DENY\r\n",
            "frame-ancestors 'none'",
            "connect-src 'self'",
            "script-src 'self'",
        ] {
            assert!(header.contains(expected), "missing {expected}");
        }
        assert!(!header.contains("Access-Control-Allow"));
        assert_eq!(&result[end..], &[0, 255]);
        for mime in ["text/html\r\nInjected: yes", "text/\0plain", ""] {
            assert!(respond(&mut Vec::new(), 200, mime, &[]).is_err());
        }
    }

    #[test]
    fn timeout_and_truncated_requests_terminate() {
        struct TimedOut;
        impl Read for TimedOut {
            fn read(&mut self, _: &mut [u8]) -> io::Result<usize> {
                Err(io::Error::new(io::ErrorKind::TimedOut, "timeout"))
            }
        }
        assert_eq!(receive(&mut TimedOut, HOST, TOKEN), Err(408));
        let request = post("/api/read", &format!("{TOKEN} current"));
        for end in [0, 1, 20, request.len() - 1] {
            assert_eq!(parse(&request.as_bytes()[..end]), Err(400));
        }
        for host in [
            "localhost:42001",
            "0.0.0.0:42001",
            "127.0.0.1:0",
            "127.0.0.1:65536",
        ] {
            assert_eq!(receive(&mut Cursor::new(&request), host, TOKEN), Err(500));
        }
        assert_eq!(receive(&mut Cursor::new(&request), HOST, "short"), Err(500));
    }

    #[test]
    fn get_cannot_carry_a_body_or_pipeline() {
        let get = format!("GET / HTTP/1.1\r\nHost: {HOST}\r\n\r\n");
        assert_eq!(parse(format!("{get}x")), Err(400));
        assert_eq!(parse(format!("{get}{get}")), Err(400));
        assert_eq!(
            parse(get.replace("\r\n\r\n", "\r\nContent-Length: 1\r\n\r\nx")),
            Err(400)
        );
        assert_eq!(
            parse(post("/api/index", "").replace("Content-Type: text/plain;charset=UTF-8\r\n", "")),
            Err(415)
        );
    }
}
