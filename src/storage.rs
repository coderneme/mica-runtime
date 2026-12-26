//! Persistent limits belong to the home. Both SQLite and the input operator
//! re-read them so servers can stay alive across a policy change.
use crate::stream;
use anyhow::{bail, ensure, Context, Result};
use rusqlite::{params, Connection, OpenFlags, TransactionBehavior};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs::{self, File, OpenOptions},
    io::{self, Read},
    os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt},
    path::Path,
};

const MAX_DB_PAGES: u64 = 8192;
const MAX_INPUT_BYTES: u64 = 1 << 40;
const DEFAULT_INPUT_BYTES: u64 = 256 * 1024 * 1024;

// The stdin command only needs a home for shared scan slots.
pub fn prepare_dir(path: &Path, name: &str) -> Result<()> {
    ensure!(!path.as_os_str().is_empty(), "empty {name}");
    fs::DirBuilder::new()
        .mode(0o700)
        .recursive(true)
        .create(path)?;
    ensure!(
        path.symlink_metadata()?.is_dir(),
        "{name} must be a real directory"
    );
    Ok(())
}

pub fn database_exists(path: &Path) -> Result<bool> {
    match path.symlink_metadata() {
        Ok(m) => {
            ensure!(m.is_file() && m.nlink() == 1, "invalid database file");
            Ok(true)
        }
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(false),
        Err(e) => Err(e.into()),
    }
}

pub fn migrate(db: &Connection) -> Result<()> {
    db.execute_batch(
        "ALTER TABLE jobs ADD COLUMN input_digest TEXT;
         CREATE TABLE storage_policy (
            id INTEGER PRIMARY KEY CHECK (id=1),
            input_bytes INTEGER NOT NULL CHECK(input_bytes BETWEEN 0 AND 1099511627776),
            db_pages INTEGER NOT NULL CHECK(db_pages BETWEEN 1 AND 8192));",
    )?;
    db.execute(
        "INSERT INTO storage_policy(id,input_bytes,db_pages) VALUES (1,?1,?2)",
        params![DEFAULT_INPUT_BYTES, MAX_DB_PAGES],
    )?;
    db.execute_batch("PRAGMA user_version=3;")?;
    Ok(())
}

// Lock ordering: input lock first, scan slots next, SQLite last. Replies,
// cancellation and inspection do not need to acquire the input lock.
fn input_lock(home: &Path, exclusive: bool) -> Result<File> {
    let file = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(home.join(".inputs.lock"))
        .context("cannot open input lock")?;
    let m = file.metadata()?;
    ensure!(m.is_file() && m.nlink() == 1, "invalid input lock");
    let res = if exclusive {
        file.try_lock()
    } else {
        file.try_lock_shared()
    };
    res.context("inputs busy, retry after scans or maintenance finish")?;
    Ok(file)
}

fn policy(db: &Connection) -> Result<(u64, u64)> {
    Ok(db.query_row(
        "SELECT input_bytes,db_pages FROM storage_policy WHERE id=1",
        [],
        |r| Ok((r.get(0)?, r.get(1)?)),
    )?)
}

fn apply_pages(db: &Connection, pages: u64) -> Result<()> {
    ensure!(
        (1..=MAX_DB_PAGES).contains(&pages),
        "db-pages must be 1..8192"
    );
    let active: u64 = db.query_row(&format!("PRAGMA max_page_count={pages}"), [], |r| r.get(0))?;
    ensure!(
        active == pages,
        "db-pages is below the current database size ({active} pages)"
    );
    Ok(())
}

// max_page_count belongs to the connection. Hold SQLite's writer reservation
// while loading the policy and installing the cap for this write.
pub fn enforce(db: &Connection) -> Result<()> {
    apply_pages(db, policy(db)?.1)
}

#[derive(Default)]
struct Inventory {
    files: u64,
    bytes: u64,
    other: u64,
}

fn inventory(home: &Path) -> Result<Inventory> {
    let dir = home.join("inputs");
    ensure!(
        dir.symlink_metadata()?.is_dir(),
        "inputs must be a real directory"
    );
    let mut result = Inventory::default();
    for entry in fs::read_dir(dir)? {
        let meta = match entry?.path().symlink_metadata() {
            Ok(m) => m,
            Err(e) if e.kind() == io::ErrorKind::NotFound => continue,
            Err(e) => return Err(e.into()),
        };
        if meta.is_file() {
            result.files += 1;
            result.bytes = result
                .bytes
                .checked_add(meta.len())
                .context("input byte count overflow")?;
        } else {
            result.other += 1;
        }
    }
    Ok(result)
}

// A manifest can run before the first stored job. Honor existing limits
// without creating a database or migrating a home to read its policy.
fn input_limit(home: &Path) -> Result<u64> {
    let path = home.join("jobs.sqlite");
    if !database_exists(&path)? {
        return Ok(DEFAULT_INPUT_BYTES);
    }
    let db = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY)?;
    let version: i64 = db.query_row("PRAGMA user_version", [], |row| row.get(0))?;
    ensure!(version == 3, "expected a version 3 store for input limits");
    Ok(policy(&db)?.0)
}

/// Hold the guard through the scan and any corresponding commits.
pub fn admit(home: &Path, db: Option<&Connection>) -> Result<File> {
    let guard = input_lock(home, false)?;
    let limit = match db {
        Some(db) => policy(db)?.0,
        None => input_limit(home)?,
    };
    let used = inventory(home)?.bytes;
    ensure!(
        used <= limit,
        "input budget exceeded ({used} > {limit} bytes), inspect quota"
    );
    Ok(guard)
}

pub fn usage(home: &Path, db: &Connection) -> Result<Value> {
    let input = inventory(home)?;
    let (input_limit, page_limit) = policy(db)?;
    let pages: u64 = db.query_row("PRAGMA page_count", [], |r| r.get(0))?;
    let page_size: u64 = db.query_row("PRAGMA page_size", [], |r| r.get(0))?;
    let free_pages: u64 = db.query_row("PRAGMA freelist_count", [], |r| r.get(0))?;
    let mut sidecars = 0u64;
    for name in ["jobs.sqlite-journal", "jobs.sqlite-wal", "jobs.sqlite-shm"] {
        match home.join(name).symlink_metadata() {
            Ok(m) if m.is_file() => {
                sidecars = sidecars.checked_add(m.len()).context("sidecar overflow")?
            }
            Ok(_) => bail!("unexpected database sidecar type"),
            Err(e) if e.kind() == io::ErrorKind::NotFound => (),
            Err(e) => return Err(e.into()),
        }
    }
    let db_bytes = pages * page_size;
    let total = input
        .bytes
        .checked_add(db_bytes)
        .and_then(|v| v.checked_add(sidecars))
        .context("storage byte count overflow")?;
    Ok(json!({
        "input_files":input.files, "input_bytes":input.bytes, "input_limit_bytes":input_limit,
        "input_over_budget":input.bytes > input_limit, "other_input_entries":input.other,
        "db_pages":pages, "db_limit_pages":page_limit, "db_page_bytes":page_size, "db_free_pages":free_pages,
        "db_bytes":db_bytes, "db_limit_bytes":page_size*page_limit, "sidecar_bytes":sidecars,
        "tracked_bytes":total
    }))
}

pub fn configure(
    home: &Path,
    db: &mut Connection,
    inputs: Option<u64>,
    pages: Option<u64>,
) -> Result<Value> {
    if inputs.is_none() && pages.is_none() {
        return usage(home, db);
    }
    let _lock = input_lock(home, true)?;
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let old = policy(&tx)?;
    let limit = inputs.unwrap_or(old.0);
    let pages = pages.unwrap_or(old.1);
    ensure!(
        limit <= MAX_INPUT_BYTES,
        "input-bytes must be 0..1099511627776"
    );
    apply_pages(&tx, pages)?;
    tx.execute(
        "UPDATE storage_policy SET input_bytes=?1,db_pages=?2 WHERE id=1",
        params![limit, pages],
    )?;
    tx.commit()?;
    usage(home, db)
}

/// An explicit CLI action. Never delete a job, its reply or a file that
/// cannot be matched to a terminal job. No garbage collector runs on startup.
pub fn prune(home: &Path, db: &Connection, input: &str, apply: Option<&str>) -> Result<Value> {
    let _lock = input_lock(home, true)?;
    let file = stream::open_input(home, input)?;
    let before = file.metadata()?;
    let waiting: bool = db.query_row(
        "SELECT EXISTS(SELECT 1 FROM jobs WHERE input=?1 AND state='waiting')",
        [input],
        |r| r.get(0),
    )?;
    ensure!(!waiting, "input still has waiting jobs");
    let mut hash = Sha256::new();
    let bytes = io::copy(&mut (&file).take(stream::MAX_INPUT + 1), &mut hash)?;
    ensure!(
        bytes == before.len() && bytes <= stream::MAX_INPUT,
        "input changed during inspection"
    );
    let digest = format!("{:x}", hash.finalize());
    let known: bool = db.query_row(
        "SELECT EXISTS(SELECT 1 FROM jobs WHERE input=?1 AND input_digest=?2 AND state!='waiting')",
        params![input, digest],
        |r| r.get(0),
    )?;
    ensure!(known, "no matching terminal job for these input bytes");
    if let Some(expected) = apply {
        ensure!(expected == digest, "preview digest does not match");
        let path = home.join("inputs").join(input);
        let current = path.symlink_metadata()?;
        ensure!(
            current.is_file()
                && current.nlink() == 1
                && current.ino() == before.ino()
                && current.dev() == before.dev()
                && current.len() == bytes,
            "input changed after preview"
        );
        fs::remove_file(path)?;
    }
    Ok(json!({"input":input,"bytes":bytes,"sha256":digest,"removed":apply.is_some()}))
}
