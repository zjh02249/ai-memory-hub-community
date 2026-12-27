//! Read-only bridge to the existing archive format. Commands are fixed, and
//! the desktop selects the directory before a browser can connect.
use crate::{session, wire::Request};
use std::io::{self, BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, mpsc};
use std::thread;
use std::time::Duration;

const ADAPTER: &str = include_str!("archive_reader.py");
const MAX_RESPONSE: u64 = 64 * 1024 * 1024;
const REQUEST_TIMEOUT: Duration = Duration::from_secs(40);

/// Independent of the Source mutex, so closing can interrupt an active read.
#[derive(Clone, Default)]
pub struct Shutdown {
    worker: Arc<Mutex<Option<Child>>>,
    closed: Arc<AtomicBool>,
}

impl Shutdown {
    fn terminate(&self) {
        let mut slot = self.worker.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(mut worker) = slot.take() {
            if worker.try_wait().ok().flatten().is_none() {
                if worker.kill().is_err() {
                    // Keep ownership for another close attempt. Never wait on a
                    // still-running process if the OS refused termination.
                    *slot = Some(worker);
                    return;
                }
                let _ = worker.wait();
            }
        }
    }

    pub fn stop(&self) {
        self.closed.store(true, Ordering::Release);
        self.terminate();
    }
}

#[derive(Default)]
pub struct Source {
    pub archive: Option<PathBuf>,
    pub python: Option<PathBuf>,
    process: Option<Reader>,
    shutdown: Shutdown,
}

struct Reader {
    shutdown: Shutdown,
    commands: mpsc::SyncSender<String>,
    responses: mpsc::Receiver<io::Result<Vec<u8>>>,
}

fn python_path() -> Option<PathBuf> {
    let path = std::env::var_os("PATH")?;
    let name = if cfg!(windows) {
        "python.exe"
    } else {
        "python3"
    };
    std::env::split_paths(&path)
        .filter(|p| p.is_absolute() && !p.ends_with("WindowsApps"))
        .map(|p| p.join(name))
        .find(|p| p.is_file())
}

impl Reader {
    fn open(archive: &Path, python: Option<PathBuf>, shutdown: Shutdown) -> io::Result<Self> {
        let interpreter = python
            .or_else(python_path)
            .filter(|path| path.is_absolute() && path.is_file())
            .ok_or(io::ErrorKind::NotFound)?;
        let mut cmd = Command::new(interpreter);
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x08000000); // CREATE_NO_WINDOW
        }
        // Read the adapter from an embedded string, independent of the checkout,
        // current directory, installed packages, and PYTHONPATH.
        cmd.args(["-I", "-S", "-B", "-u", "-X", "utf8", "-c", ADAPTER])
            .arg(archive);
        Self::spawn(cmd, shutdown)
    }

    fn spawn(mut cmd: Command, shutdown: Shutdown) -> io::Result<Self> {
        let mut slot = shutdown.worker.lock().unwrap_or_else(|e| e.into_inner());
        if shutdown.closed.load(Ordering::Acquire) {
            return Err(io::ErrorKind::Interrupted.into());
        }
        if slot.is_some() {
            return Err(io::ErrorKind::AlreadyExists.into());
        }
        let mut worker = cmd
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()?;
        let pipes = worker.stdin.take().zip(worker.stdout.take());
        *slot = Some(worker);
        drop(slot);
        let Some((mut input, output)) = pipes else {
            shutdown.terminate();
            return Err(io::ErrorKind::BrokenPipe.into());
        };
        let (commands, queries) = mpsc::sync_channel::<String>(1);
        let (results, responses) = mpsc::sync_channel(1);
        let started = thread::Builder::new()
            .name("archive-reader-io".into())
            .spawn(move || {
                let mut output = BufReader::new(output);
                while let Ok(command) = queries.recv() {
                    let result = (|| {
                        writeln!(input, "{command}")?;
                        input.flush()?;
                        let mut response = Vec::new();
                        output
                            .by_ref()
                            .take(MAX_RESPONSE)
                            .read_until(b'\n', &mut response)?;
                        if response.pop() != Some(b'\n') {
                            return Err(io::ErrorKind::InvalidData.into());
                        }
                        if response.last() == Some(&b'\r') {
                            response.pop();
                        }
                        if response.first() != Some(&b'{') {
                            return Err(io::ErrorKind::InvalidData.into());
                        }
                        Ok(response)
                    })();
                    let failed = result.is_err();
                    if results.send(result).is_err() || failed {
                        break;
                    }
                }
            });
        if let Err(error) = started {
            shutdown.terminate();
            return Err(error);
        }
        Ok(Self {
            shutdown,
            commands,
            responses,
        })
    }

    fn ask(&mut self, command: &str) -> io::Result<Vec<u8>> {
        self.ask_with_timeout(command, REQUEST_TIMEOUT)
    }

    fn ask_with_timeout(&mut self, command: &str, timeout: Duration) -> io::Result<Vec<u8>> {
        if self.shutdown.closed.load(Ordering::Acquire) {
            return Err(io::ErrorKind::Interrupted.into());
        }
        self.commands
            .try_send(command.into())
            .map_err(|_| io::ErrorKind::BrokenPipe)?;
        match self.responses.recv_timeout(timeout) {
            Ok(result) => result,
            Err(mpsc::RecvTimeoutError::Timeout) => {
                self.shutdown.terminate();
                Err(io::ErrorKind::TimedOut.into())
            }
            Err(mpsc::RecvTimeoutError::Disconnected) => Err(io::ErrorKind::BrokenPipe.into()),
        }
    }
}

impl Drop for Reader {
    fn drop(&mut self) {
        self.shutdown.terminate();
    }
}

fn command(request: &Request) -> Option<String> {
    match request {
        Request::Index => Some("index".into()),
        Request::Refresh => Some("refresh".into()),
        Request::Read(id, version) => Some(format!("read {id} {version}")),
        Request::Search(text) => Some(format!("search {}", session::hex(text.as_bytes()))),
        _ => None,
    }
}

impl Source {
    pub fn shutdown(&self) -> Shutdown {
        self.shutdown.clone()
    }

    pub fn data(&mut self, request: &Request) -> io::Result<Vec<u8>> {
        if self.shutdown.closed.load(Ordering::Acquire) {
            return Err(io::ErrorKind::Interrupted.into());
        }
        let Some(root) = &self.archive else {
            return Ok(br#"{"ok":true,"demo":true}"#.to_vec());
        };
        let query = command(request).ok_or(io::ErrorKind::InvalidInput)?;
        if self.process.is_none() {
            self.process = Some(Reader::open(
                root,
                self.python.clone(),
                self.shutdown.clone(),
            )?);
        }
        let result = self
            .process
            .as_mut()
            .ok_or(io::ErrorKind::BrokenPipe)?
            .ask(&query);
        if result.is_err() {
            self.process = None;
        }
        result
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Instant;

    fn fixture(script: &str) -> Command {
        let mut cmd =
            Command::new(python_path().expect("Python is required for reader lifecycle tests"));
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x08000000);
        }
        cmd.args(["-I", "-S", "-B", "-u", "-c", script]);
        cmd
    }

    #[test]
    fn data_commands_only() {
        assert_eq!(
            command(&Request::Search("茶".into())).as_deref(),
            Some("search e88cb6")
        );
        assert_eq!(command(&Request::Ping), None);
        assert_eq!(command(&Request::Close), None);
        let mut source = Source::default();
        assert_eq!(
            source.data(&Request::Index).unwrap(),
            br#"{"ok":true,"demo":true}"#
        );
        assert!(source.process.is_none());
    }

    #[test]
    fn blocked_reader_times_out_and_can_be_replaced() {
        let shutdown = Shutdown::default();
        let mut reader = Reader::spawn(
            fixture("import sys,time;sys.stdin.readline();time.sleep(60)"),
            shutdown.clone(),
        )
        .unwrap();
        let start = Instant::now();
        assert_eq!(
            reader
                .ask_with_timeout("index", Duration::from_millis(120))
                .unwrap_err()
                .kind(),
            io::ErrorKind::TimedOut
        );
        assert!(start.elapsed() < Duration::from_secs(3));
        assert!(shutdown.worker.lock().unwrap().is_none());
        drop(reader);
        let mut replacement = Reader::spawn(
            fixture("import sys;sys.stdin.readline();print('{\"ok\":true}')"),
            shutdown.clone(),
        )
        .unwrap();
        assert_eq!(
            replacement
                .ask_with_timeout("index", Duration::from_secs(5))
                .unwrap(),
            br#"{"ok":true}"#
        );
        drop(replacement);
        assert!(shutdown.worker.lock().unwrap().is_none());
    }

    #[test]
    fn explicit_close_interrupts_active_read_and_prevents_restart() {
        let shutdown = Shutdown::default();
        let mut reader = Reader::spawn(
            fixture("import sys,time;sys.stdin.readline();time.sleep(60)"),
            shutdown.clone(),
        )
        .unwrap();
        let started = Instant::now();
        let active =
            thread::spawn(move || reader.ask_with_timeout("index", Duration::from_secs(10)));
        thread::sleep(Duration::from_millis(120));
        shutdown.stop();
        assert!(active.join().unwrap().is_err());
        assert!(started.elapsed() < Duration::from_secs(3));
        assert!(shutdown.worker.lock().unwrap().is_none());
        assert!(Reader::spawn(fixture("print('{}')"), shutdown).is_err());
        let mut source = Source::default();
        source.shutdown().stop();
        assert_eq!(
            source.data(&Request::Index).unwrap_err().kind(),
            io::ErrorKind::Interrupted
        );
    }

    #[test]
    fn failed_adapter_is_discarded_before_next_read() {
        let root = std::env::temp_dir().join(format!(
            "atlas-reader-fixture-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir(&root).unwrap();
        let mut source = Source {
            archive: Some(root.clone()),
            python: python_path(),
            ..Source::default()
        };
        source.process = Some(
            Reader::spawn(
                fixture("import sys;sys.stdin.readline();sys.exit(1)"),
                source.shutdown(),
            )
            .unwrap(),
        );
        assert!(source.data(&Request::Index).is_err());
        assert!(source.process.is_none());
        // A fresh adapter can respond to this deliberately empty synthetic root.
        let result = source.data(&Request::Index).unwrap();
        assert!(result.starts_with(b"{\"ok\":false,"));
        assert!(source.process.is_some());
        source.shutdown().stop();
        drop(source);
        std::fs::remove_dir(root).unwrap();
    }
}
