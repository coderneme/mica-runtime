//! Only the operator supplies the data directory. Scripts get a logical run.
use crate::plan::{Order, Plan};
use anyhow::{ensure, Context, Result};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::time::{Duration, Instant};
use std::{
    collections::BTreeMap,
    fs::{self, OpenOptions},
    io::{BufRead, BufReader, Read},
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::Path,
};

pub const MAX_INPUT: u64 = 32 * 1024 * 1024;
const ROW_LIMIT: usize = 16384;
const GROUP_LIMIT: usize = 2048;

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
enum Status {
    Passed,
    Failed,
    Skipped,
}
#[derive(Deserialize)]
struct Event {
    status: Status,
    signature: String,
    duration_ms: u32,
}
#[derive(Debug, Serialize, Deserialize, PartialEq)]
pub struct Bucket {
    pub signature: String,
    pub count: u64,
    pub duration_ms: u64,
}
#[derive(Debug, Serialize, Deserialize, PartialEq)]
pub struct Summary {
    pub rows: u64,
    pub matched: u64,
    pub groups: usize,
    pub top: Vec<Bucket>,
    pub order: Order,
    pub failed_only: bool,
    pub input_bytes: u64,
}
pub struct Analysis {
    pub summary: Summary,
    pub digest: String,
}

pub fn valid_id(s: &str) -> bool {
    !s.is_empty()
        && s.len() <= 80
        && s.as_bytes()[0].is_ascii_alphanumeric()
        && s.bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"-_.".contains(&b))
}
pub fn open_input(home: &Path, name: &str) -> Result<fs::File> {
    ensure!(
        valid_id(name) && name.ends_with(".jsonl"),
        "only a flat .jsonl name in inputs is allowed"
    );
    let dir = home.join("inputs");
    ensure!(
        fs::symlink_metadata(&dir)?.is_dir(),
        "inputs must be a real directory"
    );
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(dir.join(name))
        .context("cannot open input")?;
    let meta = file.metadata()?;
    ensure!(
        meta.is_file() && meta.nlink() == 1 && meta.len() <= MAX_INPUT,
        "expected a single-link regular file <= 32 MiB"
    );
    Ok(file)
}
pub fn analyze(home: &Path, name: &str, plan: &Plan) -> Result<Analysis> {
    fold(
        BufReader::with_capacity(32768, open_input(home, name)?),
        plan,
    )
}
fn fold(mut reader: impl BufRead, plan: &Plan) -> Result<Analysis> {
    let start = Instant::now();
    let mut counts: BTreeMap<String, (u64, u64)> = BTreeMap::new();
    let (mut rows, mut matched, mut bytes) = (0u64, 0u64, 0u64);
    let mut hasher = Sha256::new();
    let mut line = Vec::new();
    loop {
        line.clear();
        let n = reader
            .by_ref()
            .take((ROW_LIMIT + 1) as u64)
            .read_until(b'\n', &mut line)?;
        if n == 0 {
            break;
        }
        bytes += n as u64;
        rows += 1;
        ensure!(
            n <= ROW_LIMIT && bytes <= MAX_INPUT && rows <= 500_000,
            "input budget exceeded on row {rows}"
        );
        ensure!(
            start.elapsed() < Duration::from_secs(30),
            "scan deadline exceeded"
        );
        hasher.update(&line);
        let row: Event = serde_json::from_slice(&line)
            .with_context(|| format!("invalid CI JSON at row {rows}"))?;
        ensure!(
            !row.signature.trim().is_empty()
                && row.signature.len() <= 128
                && !row.signature.chars().any(char::is_control),
            "invalid signature on row {rows}"
        );
        if plan.failed_only && !matches!(row.status, Status::Failed) {
            continue;
        }
        matched += 1;
        let entry = counts.entry(row.signature).or_default();
        entry.0 += 1;
        entry.1 += u64::from(row.duration_ms);
        ensure!(
            counts.len() <= GROUP_LIMIT,
            "too many distinct signatures (max 2048)"
        );
    }
    ensure!(rows > 0, "empty input");
    let groups = counts.len();
    let mut top: Vec<_> = counts
        .into_iter()
        .map(|(signature, (count, duration_ms))| Bucket {
            signature,
            count,
            duration_ms,
        })
        .collect();
    top.sort_unstable_by(|a, b| {
        let primary = match plan.order {
            Order::Count => b.count.cmp(&a.count),
            Order::Duration => b.duration_ms.cmp(&a.duration_ms),
        };
        primary.then_with(|| a.signature.cmp(&b.signature))
    });
    top.truncate(plan.limit);
    Ok(Analysis {
        digest: format!("{:x}", hasher.finalize()),
        summary: Summary {
            rows,
            matched,
            groups,
            top,
            order: plan.order,
            failed_only: plan.failed_only,
            input_bytes: bytes,
        },
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::plan;
    #[test]
    fn ranks_and_filters() {
        let data = include_bytes!("../examples/ci.jsonl");
        let a = fold(&data[..], &plan::compile(plan::DEFAULT).unwrap()).unwrap();
        assert_eq!(
            (a.summary.rows, a.summary.matched, a.summary.groups),
            (6, 4, 3)
        );
        assert_eq!(a.summary.top[0].duration_ms, 1560);
        let b = fold(
            &data[..],
            &plan::compile(include_str!("../examples/summary.mica")).unwrap(),
        )
        .unwrap();
        assert_eq!(b.summary.top[0].signature, "db-unavailable");
        assert_eq!(a.digest, b.digest);
    }
    #[test]
    fn bounds() {
        let p = plan::compile(plan::DEFAULT).unwrap();
        for data in [
            "".to_string(),
            "x".repeat(ROW_LIMIT + 1),
            "{}".into(),
            (0..=GROUP_LIMIT)
                .map(|i| {
                    format!("{{\"signature\":\"e{i}\",\"status\":\"failed\",\"duration_ms\":1}}\n")
                })
                .collect(),
        ] {
            assert!(fold(data.as_bytes(), &p).is_err());
        }
        for name in ["/tmp/a", "..", "no/name", "é", "", "bad\n"] {
            assert!(!valid_id(name))
        }
    }
}
