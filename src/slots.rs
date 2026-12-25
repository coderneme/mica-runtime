//! One kernel lock per active scan lane, shared by all Mica processes
//! using the same local home. There is no lease to clean up after a crash.
use anyhow::{bail, ensure, Context, Result};
use std::fs::{File, OpenOptions, TryLockError};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::Path;
use std::time::{Duration, Instant};

pub const CAPACITY: usize = 4;

fn handle(home: &Path, idx: usize) -> Result<File> {
    let f = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(home.join(format!(".scan-{idx}.lock")))
        .context("cannot open scan slot")?;
    let meta = f.metadata()?;
    ensure!(
        meta.is_file() && meta.nlink() == 1,
        "invalid scan slot file"
    );
    Ok(f)
}

// A partial grant can start immediately. Never wait while holding a slot.
pub fn acquire(home: &Path, wanted: usize, wait: Duration) -> Result<Vec<File>> {
    ensure!((1..=CAPACITY).contains(&wanted), "invalid slot count");
    let start = Instant::now();
    let mut files: Vec<_> = (0..CAPACITY)
        .map(|idx| handle(home, idx))
        .collect::<Result<_>>()?;
    loop {
        let mut granted = Vec::with_capacity(wanted);
        let mut i = 0;
        while i < files.len() && granted.len() < wanted {
            match files[i].try_lock() {
                Ok(()) => granted.push(files.remove(i)),
                Err(TryLockError::WouldBlock) => i += 1,
                Err(TryLockError::Error(e)) => return Err(e).context("cannot lock scan slot"),
            }
        }
        if !granted.is_empty() {
            return Ok(granted);
        }
        let remaining = wait.saturating_sub(start.elapsed());
        if remaining.is_zero() {
            bail!(
                "scan capacity busy: no slot in {} ms; retry later",
                wait.as_millis()
            )
        }
        std::thread::sleep(remaining.min(Duration::from_millis(10)));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn partial_grant_and_release() -> Result<()> {
        let dir = std::env::temp_dir().join(format!("mica-stage-{}", std::process::id()));
        std::fs::create_dir(&dir)?;
        let a = acquire(&dir, 3, Duration::ZERO)?;
        let b = acquire(&dir, 4, Duration::ZERO)?;
        assert_eq!((a.len(), b.len()), (3, 1));
        assert!(acquire(&dir, 1, Duration::ZERO).is_err());
        drop(a);
        assert_eq!(acquire(&dir, 4, Duration::ZERO)?.len(), 3);
        drop(b);
        assert_eq!(acquire(&dir, 4, Duration::ZERO)?.len(), 4);
        for idx in 0..CAPACITY {
            std::fs::remove_file(dir.join(format!(".scan-{idx}.lock")))?;
        }
        std::fs::remove_dir(dir)?;
        Ok(())
    }
}
