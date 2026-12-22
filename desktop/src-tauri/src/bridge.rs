use serde_json::Value;
use std::io::{self, BufRead, BufReader, Write};
use std::path::Path;
use std::process::{Child, ChildStdout, Command, Stdio};
use std::sync::Mutex;

#[derive(Default)]
pub struct Bridge(Mutex<Option<Worker>>);

struct Worker {
    child: Child,
    output: BufReader<ChildStdout>,
}

fn command() -> io::Result<Command> {
    let binary = std::env::current_exe()?.with_file_name(format!(
        "logwarden-bridge{}",
        std::env::consts::EXE_SUFFIX
    ));
    if binary.is_file() {
        return Ok(Command::new(binary));
    }
    if !cfg!(debug_assertions) {
        return Err(io::ErrorKind::NotFound.into());
    }
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let python = if cfg!(windows) {
        ".venv/Scripts/python.exe"
    } else {
        ".venv/bin/python"
    };
    let mut cmd = Command::new(root.join(python));
    cmd.current_dir(root)
        .args(["-X", "utf8", "-u", "-m", "logwarden.desktop.bridge"]);
    Ok(cmd)
}

impl Worker {
    fn start() -> io::Result<Self> {
        let mut cmd = command()?;
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x08000000);
        }
        let mut child = cmd
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()?;
        let output = BufReader::new(child.stdout.take().ok_or(io::ErrorKind::BrokenPipe)?);
        Ok(Self { child, output })
    }

    fn request(&mut self, request: Value) -> io::Result<Value> {
        let input = self.child.stdin.as_mut().ok_or(io::ErrorKind::BrokenPipe)?;
        serde_json::to_writer(&mut *input, &request)?;
        input.write_all(b"\n")?;
        input.flush()?;
        let mut line = String::new();
        self.output.read_line(&mut line)?;
        Ok(serde_json::from_str(&line)?)
    }
}

impl Drop for Worker {
    fn drop(&mut self) {
        self.child.stdin.take();
        let _ = self.child.wait();
    }
}

#[tauri::command]
pub async fn desktop_request(app: tauri::AppHandle, request: Value) -> Result<Value, &'static str> {
    use tauri::Manager;
    tauri::async_runtime::spawn_blocking(move || {
        let shared = app.state::<Bridge>();
        let mut worker = shared.0.lock().map_err(|_| "bridge")?;
        if worker.is_none() {
            *worker = Some(Worker::start().map_err(|_| "bridge")?);
        }
        let response = worker.as_mut().ok_or("bridge")?.request(request);
        response.map_err(|_| {
            *worker = None;
            "bridge"
        })
    })
    .await
    .map_err(|_| "bridge")?
}
