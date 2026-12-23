use std::fs::{self, File, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::thread;
use std::time::{Duration, Instant};

/// Portable advisory lock file using atomic `create_new` with stale-PID recovery.
/// Avoids external libc/fs2 crate dependencies while serializing concurrent
/// `compile` / `jsm-wrap` invocations reliably across processes.
pub struct StateLock {
    path: PathBuf,
}

impl StateLock {
    pub fn acquire(state_dir: &Path, timeout: Duration) -> Result<Self, String> {
        fs::create_dir_all(state_dir)
            .map_err(|e| format!("failed to create state dir {}: {e}", state_dir.display()))?;
        let lock_path = state_dir.join(".lock");
        let deadline = Instant::now() + timeout;

        loop {
            match OpenOptions::new()
                .write(true)
                .create_new(true)
                .open(&lock_path)
            {
                Ok(mut f) => {
                    let _ = writeln!(f, "{}", std::process::id());
                    let _ = f.sync_all();
                    return Ok(Self { path: lock_path });
                }
                Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => {
                    if is_stale_lock(&lock_path) {
                        let _ = fs::remove_file(&lock_path);
                        continue;
                    }
                    if Instant::now() >= deadline {
                        return Err(format!(
                            "timed out waiting for lock {} after {}s",
                            lock_path.display(),
                            timeout.as_secs()
                        ));
                    }
                    thread::sleep(Duration::from_millis(50));
                }
                Err(e) => {
                    return Err(format!("failed to create lock {}: {e}", lock_path.display()));
                }
            }
        }
    }
}

impl Drop for StateLock {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.path);
    }
}

fn is_stale_lock(path: &Path) -> bool {
    let Ok(raw) = fs::read_to_string(path) else {
        return false;
    };
    let Ok(pid) = raw.trim().parse::<u32>() else {
        // Corrupt or empty lock older than 10s is stale
        return fs::metadata(path)
            .and_then(|m| m.modified())
            .ok()
            .and_then(|t| t.elapsed().ok())
            .map(|age| age > Duration::from_secs(10))
            .unwrap_or(false);
    };
    #[cfg(target_os = "linux")]
    {
        !Path::new(&format!("/proc/{pid}")).exists()
    }
    #[cfg(not(target_os = "linux"))]
    {
        let _ = pid;
        false
    }
}

/// Write bytes atomically with fsync before rename to survive sudden VM stops.
pub fn write_atomic_synced(dst: &Path, bytes: &[u8]) -> Result<(), String> {
    if let Some(parent) = dst.parent() {
        fs::create_dir_all(parent)
            .map_err(|e| format!("failed creating parent dir {}: {e}", parent.display()))?;
    }
    let tmp = dst.with_extension(format!("tmp.{}", std::process::id()));
    let mut f = File::create(&tmp)
        .map_err(|e| format!("failed creating temp file {}: {e}", tmp.display()))?;
    f.write_all(bytes)
        .map_err(|e| format!("failed writing temp file {}: {e}", tmp.display()))?;
    f.sync_all()
        .map_err(|e| format!("failed syncing temp file {}: {e}", tmp.display()))?;
    drop(f);
    fs::rename(&tmp, dst)
        .map_err(|e| format!("failed renaming {} -> {}: {e}", tmp.display(), dst.display()))?;
    Ok(())
}
