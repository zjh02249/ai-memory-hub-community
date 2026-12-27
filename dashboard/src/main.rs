#![cfg_attr(all(windows, not(debug_assertions)), windows_subsystem = "windows")]
//! Memory Atlas. One explicit archive, one short-lived loopback session.
mod reader;
mod session;
mod wire;

use reader::{Shutdown, Source};
use std::ffi::OsString;
use std::io::{self, Write};
use std::net::{Ipv4Addr, TcpListener, TcpStream};
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};
use wire::{Request, respond};

const JSON: &str = "application/json; charset=utf-8";
const OK: &[u8] = br#"{"ok":true}"#;
// Leave room for browser preconnections while bounding idle socket workers.
const MAX_CLIENTS: usize = 32;

fn asset(path: &str) -> Option<(&'static str, &'static [u8])> {
    Some(match path {
        "/" => (
            "text/html; charset=utf-8",
            include_bytes!("../web/index.html"),
        ),
        "/style.css" => (
            "text/css; charset=utf-8",
            include_bytes!("../web/style.css"),
        ),
        "/app.js" => (
            "text/javascript; charset=utf-8",
            include_bytes!("../web/app.js"),
        ),
        "/atlas.js" => (
            "text/javascript; charset=utf-8",
            include_bytes!("../web/atlas.js"),
        ),
        "/demo.js" => (
            "text/javascript; charset=utf-8",
            include_bytes!("../web/demo.js"),
        ),
        "/mark.svg" => ("image/svg+xml", include_bytes!("../web/mark.svg")),
        _ => return None,
    })
}

struct Session {
    host: String,
    token: String,
    source: Mutex<Source>,
    shutdown: Shutdown,
    alive: Mutex<Instant>,
    closed: AtomicBool,
    clients: AtomicUsize,
}

fn reader_failure(kind: io::ErrorKind) -> &'static [u8] {
    match kind {
        io::ErrorKind::TimedOut => br#"{"ok":false,"error":"reader_timeout"}"#,
        _ => br#"{"ok":false,"error":"reader_unavailable"}"#,
    }
}

impl Session {
    fn close(&self) {
        self.closed.store(true, Ordering::Release);
        self.shutdown.stop();
    }

    fn handle(&self, mut stream: TcpStream) -> io::Result<()> {
        stream.set_read_timeout(Some(Duration::from_secs(3)))?;
        stream.set_write_timeout(Some(Duration::from_secs(12)))?;
        let request = match wire::receive(&mut stream, &self.host, &self.token) {
            Ok(request) => request,
            Err(status) => return respond(&mut stream, status, "text/plain", b"Request refused"),
        };
        if let Request::Asset(path) = request {
            return match asset(path) {
                Some((mime, data)) => respond(&mut stream, 200, mime, data),
                None => respond(&mut stream, 404, "text/plain", b"Not found"),
            };
        }
        if self.closed.load(Ordering::Acquire) {
            return respond(&mut stream, 403, "text/plain", b"Closed");
        }
        *self.alive.lock().unwrap() = Instant::now();
        match request {
            Request::Close => {
                self.close();
                respond(&mut stream, 200, JSON, OK)
            }
            Request::Ping => respond(&mut stream, 200, JSON, OK),
            _ => {
                let data = match self.source.try_lock() {
                    Ok(mut source) => source.data(&request),
                    Err(_) => {
                        return respond(
                            &mut stream,
                            503,
                            JSON,
                            br#"{"ok":false,"error":"reader_busy"}"#,
                        );
                    }
                };
                match data {
                    Ok(bytes) => respond(&mut stream, 200, JSON, &bytes),
                    Err(err) => respond(&mut stream, 503, JSON, reader_failure(err.kind())),
                }
            }
        }
    }
}

fn parse(args: impl IntoIterator<Item = OsString>) -> io::Result<(Source, bool)> {
    let mut source = Source::default();
    let mut headless = false;
    let mut demo = false;
    let mut args = args.into_iter();
    let invalid = || io::Error::from(io::ErrorKind::InvalidInput);
    while let Some(arg) = args.next() {
        match arg.to_str() {
            Some("--headless") if !headless => headless = true,
            Some("--demo") if !demo && source.archive.is_none() => demo = true,
            Some("--archive") if !demo && source.archive.is_none() => {
                source.archive = Some(args.next().ok_or_else(invalid)?.into());
            }
            Some("--python") if source.python.is_none() => {
                source.python = Some(args.next().ok_or_else(invalid)?.into());
            }
            _ if !demo && source.archive.is_none() && PathBuf::from(&arg).is_absolute() => {
                source.archive = Some(PathBuf::from(arg)); // Explorer drag and drop
            }
            _ => return Err(invalid()),
        }
    }
    if source.archive.as_ref().is_some_and(|p| !p.is_absolute())
        || source
            .python
            .as_ref()
            .is_some_and(|p| !p.is_absolute() || source.archive.is_none())
    {
        return Err(invalid());
    }
    Ok((source, headless))
}

fn launch(url: &str) -> io::Result<()> {
    for relative in [
        r"Microsoft\Edge\Application\msedge.exe",
        r"Google\Chrome\Application\chrome.exe",
    ] {
        for folder in ["ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"] {
            let Some(base) = std::env::var_os(folder) else {
                continue;
            };
            let exe = PathBuf::from(base).join(relative);
            if !exe.is_absolute() || !exe.is_file() {
                continue;
            }
            let private = if relative.contains("Edge") {
                "--inprivate"
            } else {
                "--incognito"
            };
            let launched = Command::new(exe)
                .arg(private)
                .arg(format!("--app={url}"))
                .args([
                    "--no-first-run",
                    "--disable-extensions",
                    "--disable-translate",
                ])
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .spawn();
            if launched.is_ok() {
                return Ok(());
            }
        }
    }
    Err(io::ErrorKind::NotFound.into())
}

fn run() -> io::Result<()> {
    let (source, headless) = parse(std::env::args_os().skip(1))?;
    // Closing the process cannot depend on the final Arc being dropped by an
    // HTTP worker. This guard also covers listener and browser-launch errors.
    struct StopOnExit(Shutdown);
    impl Drop for StopOnExit {
        fn drop(&mut self) {
            self.0.stop();
        }
    }
    let shutdown = source.shutdown();
    let _stop_on_exit = StopOnExit(shutdown.clone());
    let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0))?;
    let state = Arc::new(Session {
        host: listener.local_addr()?.to_string(),
        token: session::new_token()?,
        source: Mutex::new(source),
        shutdown,
        alive: Mutex::new(Instant::now()),
        closed: AtomicBool::new(false),
        clients: AtomicUsize::new(0),
    });
    let url = format!("http://{}/#{}", state.host, state.token);
    if headless {
        writeln!(io::stdout(), "{url}")?;
        io::stdout().flush()?;
    } else {
        launch(&url)?;
    }
    listener.set_nonblocking(true)?;
    while !state.closed.load(Ordering::Acquire)
        && state.alive.lock().unwrap().elapsed() < Duration::from_secs(240)
    {
        match listener.accept() {
            Ok((stream, peer)) => {
                // Windows accepted sockets can inherit the listener's mode.
                // Reads below use finite timeouts and must be blocking.
                stream.set_nonblocking(false)?;
                if !peer.ip().is_loopback() || state.clients.load(Ordering::Relaxed) >= MAX_CLIENTS
                {
                    continue;
                }
                let state = Arc::clone(&state);
                state.clients.fetch_add(1, Ordering::Relaxed);
                thread::spawn(move || {
                    let _ = state.handle(stream);
                    state.clients.fetch_sub(1, Ordering::Release);
                });
            }
            Err(err) if err.kind() == io::ErrorKind::WouldBlock => {
                thread::sleep(Duration::from_millis(18))
            }
            Err(err) => return Err(err),
        }
    }
    state.close();
    drop(listener);
    // Reader termination is explicit. Wait briefly for the final HTTP response.
    for _ in 0..50 {
        if state.clients.load(Ordering::Acquire) == 0 {
            break;
        }
        thread::sleep(Duration::from_millis(20));
    }
    Ok(())
}

fn main() {
    if run().is_err() {
        let message = "Memory Atlas 无法启动。请确认参数是本机绝对路径，且已安装 Edge 或 Chrome。";
        eprintln!("{message}");
        #[cfg(windows)]
        if !std::env::args_os().any(|a| a == "--headless") {
            #[link(name = "user32")]
            unsafe extern "system" {
                fn MessageBoxW(
                    hwnd: *mut std::ffi::c_void,
                    text: *const u16,
                    title: *const u16,
                    style: u32,
                ) -> i32;
            }
            let text: Vec<_> = message.encode_utf16().chain([0]).collect();
            let title: Vec<_> = "Memory Atlas".encode_utf16().chain([0]).collect();
            // SAFETY: the two terminated UTF-16 buffers live through this synchronous call.
            unsafe {
                MessageBoxW(std::ptr::null_mut(), text.as_ptr(), title.as_ptr(), 0x10);
            }
        }
        std::process::exit(1);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn distinguishes_reader_timeouts_without_exposing_process_errors() {
        assert_eq!(
            reader_failure(io::ErrorKind::TimedOut),
            br#"{"ok":false,"error":"reader_timeout"}"#,
        );
        assert_eq!(
            reader_failure(io::ErrorKind::NotFound),
            br#"{"ok":false,"error":"reader_unavailable"}"#,
        );
    }

    #[test]
    fn close_does_not_wait_for_source_lock() {
        let source = Source::default();
        let state = Arc::new(Session {
            host: "127.0.0.1:42001".into(),
            token: "0".repeat(64),
            shutdown: source.shutdown(),
            source: Mutex::new(source),
            alive: Mutex::new(Instant::now()),
            closed: AtomicBool::new(false),
            clients: AtomicUsize::new(0),
        });
        let mut locked_source = state.source.lock().unwrap();
        let (completed, result) = std::sync::mpsc::channel();
        let closing = Arc::clone(&state);
        let thread = thread::spawn(move || {
            closing.close();
            completed.send(()).unwrap();
        });
        result.recv_timeout(Duration::from_secs(1)).unwrap();
        assert!(state.closed.load(Ordering::Acquire));
        assert_eq!(
            locked_source.data(&Request::Index).unwrap_err().kind(),
            io::ErrorKind::Interrupted
        );
        thread.join().unwrap();
    }

    #[test]
    fn default_is_demo_and_paths_are_explicit() {
        let (source, quiet) = parse([]).unwrap();
        assert!(source.archive.is_none() && source.python.is_none() && !quiet);
        for args in [
            vec!["--archive"],
            vec!["--archive", "relative"],
            vec!["--demo", "--archive", "invalid"],
            vec!["--invalid"],
        ] {
            assert!(parse(args.into_iter().map(OsString::from)).is_err());
        }
        let path = std::env::temp_dir();
        let (selected, _) = parse([path.clone().into_os_string()]).unwrap();
        assert_eq!(selected.archive, Some(path));
        assert!(asset("/../Cargo.toml").is_none());
        assert!(asset("/").is_some());
    }
}
