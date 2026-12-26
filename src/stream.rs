//! Only the operator supplies the data directory. Scripts get a logical run.
use crate::plan::{valid_key, Order, Plan, Query, Ranking};
mod records;
mod select;
use anyhow::{ensure, Context, Result};
use hashbrown::HashMap;
pub use select::select;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{
    borrow::Cow,
    cmp::Ordering,
    fs::{self, OpenOptions},
    io::{BufRead, BufReader, Read},
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::Path,
    time::{Duration, Instant},
};

pub const MAX_INPUT: u64 = 32 * 1024 * 1024;
const ROW_LIMIT: usize = 16384;
const GROUP_LIMIT: usize = 2048;
const MAX_ROWS: u32 = 500_000;

#[derive(Deserialize)]
struct Text<'a>(#[serde(borrow)] Cow<'a, str>);

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
enum Status {
    Passed,
    Failed,
    Skipped,
}
#[derive(Deserialize)]
struct Event<'a> {
    status: Status,
    #[serde(borrow)]
    signature: Cow<'a, str>,
    duration_ms: u32,
}

// One count per input row at most. Only the sum can exceed u32.
#[derive(Default)]
struct Totals {
    count: u32,
    duration_ms: u64,
    // Only peak time and failure rate need another statistic,
    // respectively the maximum or the denominator.
    detail: u32,
}

impl Totals {
    fn record(&mut self, order: Order, status: Status, ms: u32) {
        match order {
            Order::FailureRate => {
                // Skips never enter this table. A pass affects only the denominator.
                self.detail += 1;
                if matches!(status, Status::Passed) {
                    return;
                }
            }
            Order::MaxDuration => self.detail = self.detail.max(ms),
            Order::Count | Order::CountAndDuration | Order::Duration | Order::FailureStreak => {}
        }
        self.count += 1;
        self.duration_ms += u64::from(ms);
    }

    fn compare(&self, other: &Self, order: Order) -> Ordering {
        match order {
            Order::Count | Order::CountAndDuration | Order::FailureStreak => {
                self.count.cmp(&other.count)
            }
            Order::Duration => self.duration_ms.cmp(&other.duration_ms),
            Order::MaxDuration => self.detail.cmp(&other.detail),
            Order::FailureRate => {
                // Compare exact fractions. Both factors are bounded by MAX_ROWS.
                let left = u64::from(self.count) * u64::from(other.detail);
                let right = u64::from(other.count) * u64::from(self.detail);
                left.cmp(&right)
            }
        }
    }
}

type Group = (String, Totals);

// Break ties by name even if only one of the tied groups can be kept.
fn rank_by(order: Order) -> impl Fn(&Group, &Group) -> Ordering + Copy {
    move |(name_a, a), (name_b, b)| b.compare(a, order).then_with(|| name_a.cmp(name_b))
}

#[derive(Debug, Serialize, Deserialize, PartialEq)]
pub struct Bucket {
    pub signature: String,
    pub count: u32,
    pub duration_ms: u64,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub max_duration_ms: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub attempts: Option<u32>,
}
#[derive(Debug, Serialize, Deserialize, PartialEq)]
struct Summary<T = Bucket, Q = Ranking> {
    pub rows: u64,
    pub matched: u64,
    pub groups: usize,
    pub top: Vec<T>,
    #[serde(flatten)]
    criteria: Q,
    pub input_bytes: u64,
}
struct Analysis<T = Bucket, Q = Ranking> {
    summary: Summary<T, Q>,
    digest: String,
}

// Every job sharing this scan still gets its own request key and answer.
pub struct Evidence {
    pub summary: String,
    pub input_digest: String,
    pub waiting: bool,
}

struct Input {
    rows: u64,
    bytes: u64,
    digest: String,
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
pub fn scan(home: &Path, name: &str, plan: &Plan) -> Result<Evidence> {
    read_evidence(&mut open_input(home, name)?, plan)
}

// Keep one scanner for managed files and caller-supplied standard input.
// The reader abstraction sits below the buffer, outside the per-row loop.
pub fn read_evidence(input: &mut dyn Read, plan: &Plan) -> Result<Evidence> {
    read_counted(input, plan).map(|(evidence, _)| evidence)
}

// Keep the native count alongside the encoded report until the caller chooses
// what it needs. The full validation path is identical for both consumers.
pub(super) fn read_counted(input: &mut dyn Read, plan: &Plan) -> Result<(Evidence, u64)> {
    let reader = BufReader::with_capacity(32768, input);
    match &plan.query {
        Query::Ci(ranking) => fold_ci(reader, *ranking, plan.limit)?.encode(plan.wait),
        Query::Records(cols) => records::fold(reader, cols, plan.limit)?.encode(plan.wait),
    }
}

impl<T: Serialize, Q: Serialize> Analysis<T, Q> {
    fn encode(self, wait: bool) -> Result<(Evidence, u64)> {
        let summary = serde_json::to_string(&self.summary)?;
        ensure!(summary.len() <= 8192, "summary over 8 KiB");
        let matched = self.summary.matched;
        let evidence = Evidence {
            summary,
            input_digest: self.digest,
            waiting: wait && matched > 0,
        };
        Ok((evidence, matched))
    }
}

impl Input {
    fn finish<T, Q>(self, matched: u64, groups: usize, top: Vec<T>, criteria: Q) -> Analysis<T, Q> {
        Analysis {
            digest: self.digest,
            summary: Summary {
                rows: self.rows,
                matched,
                groups,
                top,
                criteria,
                input_bytes: self.bytes,
            },
        }
    }
}

type Groups<T> = HashMap<String, T, std::hash::RandomState>;

fn entry<'a, T: Default>(groups: &'a mut Groups<T>, key: Cow<'_, str>) -> &'a mut T {
    match key {
        Cow::Borrowed(s) => groups.entry_ref(s).or_default(),
        Cow::Owned(s) => groups.entry(s).or_default(),
    }
}

fn keep_best<T>(items: &mut Vec<T>, limit: usize, cmp: impl Fn(&T, &T) -> Ordering + Copy) {
    if items.len() > limit {
        items.select_nth_unstable_by(limit, cmp);
        items.truncate(limit);
    }
    items.sort_unstable_by(cmp);
}

// All sources share the same input accounting and byte-for-byte digest.
fn visit(mut reader: impl BufRead, mut row: impl FnMut(&[u8], u64) -> Result<()>) -> Result<Input> {
    let start = Instant::now();
    let (mut rows, mut bytes) = (0u64, 0u64);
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
            n <= ROW_LIMIT && bytes <= MAX_INPUT && rows <= u64::from(MAX_ROWS),
            "input budget exceeded on row {rows}"
        );
        ensure!(
            start.elapsed() < Duration::from_secs(30),
            "scan deadline exceeded"
        );
        hasher.update(&line);
        row(&line, rows)?;
    }
    ensure!(rows > 0, "empty input");
    Ok(Input {
        rows,
        bytes,
        digest: format!("{:x}", hasher.finalize()),
    })
}

fn fold_ci(reader: impl BufRead, ranking: Ranking, limit: usize) -> Result<Analysis> {
    let Ranking { order, filter } = ranking;
    let mut counts = Groups::<Totals>::default();
    let minimum = filter.min_duration_ms.map_or(0, |ms| ms.get());
    let input = visit(reader, |line, rows| {
        let row: Event<'_> = serde_json::from_slice(line)
            .with_context(|| format!("invalid CI JSON at row {rows}"))?;
        ensure!(valid_key(&row.signature), "invalid signature on row {rows}");
        if row.duration_ms < minimum
            || (filter.failed_only && !matches!(row.status, Status::Failed))
            || (order.needs_all_attempts() && matches!(row.status, Status::Skipped))
        {
            return Ok(());
        }
        // For a streak, membership means the last executed attempt failed.
        // A pass drops both the count and the duration, even across other tests.
        if order == Order::FailureStreak && matches!(row.status, Status::Passed) {
            counts.remove(row.signature.as_ref());
            return Ok(());
        }
        entry(&mut counts, row.signature).record(order, row.status, row.duration_ms);
        ensure!(
            counts.len() <= GROUP_LIMIT,
            "too many distinct signatures (max 2048)"
        );
        Ok(())
    })?;
    // Passing attempts may precede the first failure. Keep them during
    // the scan, then omit groups with no failures from a rate report.
    let mut ranked: Vec<_> = counts.into_iter().filter(|(_, t)| t.count != 0).collect();
    let groups = ranked.len();
    let matched = ranked.iter().map(|(_, t)| u64::from(t.count)).sum();
    let rank = rank_by(order);
    if order == Order::CountAndDuration && groups > 1 {
        // Put the count winner first. Keep the best remaining group only
        // if it beats that winner on total time, including the name tie-break.
        let (_, first, rest) = ranked.select_nth_unstable_by(0, rank);
        let by_time = rank_by(Order::Duration);
        let (_, second, _) = rest.select_nth_unstable_by(0, by_time);
        let distinct = by_time(second, first).is_lt();
        ranked.truncate(1 + usize::from(distinct));
    } else {
        keep_best(&mut ranked, limit, rank);
    }
    let top = ranked
        .into_iter()
        .map(|(signature, totals)| Bucket {
            signature,
            count: totals.count,
            duration_ms: totals.duration_ms,
            max_duration_ms: (order == Order::MaxDuration).then_some(totals.detail),
            attempts: (order == Order::FailureRate).then_some(totals.detail),
        })
        .collect();
    Ok(input.finish(matched, groups, top, ranking))
}

#[cfg(test)]
fn fold(reader: impl BufRead, plan: &Plan) -> Result<Analysis> {
    let Query::Ci(ranking) = plan.query else {
        panic!("expected CI fixture")
    };
    fold_ci(reader, ranking, plan.limit)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::plan;
    #[test]
    fn signature_storage() {
        let plain = r#"{"signature":"构建","status":"failed","duration_ms":3}"#;
        let escaped = r#"{"signature":"\u6784\u5efa","status":"failed","duration_ms":3}"#;
        let first: Event<'_> = serde_json::from_str(plain).unwrap();
        let second: Event<'_> = serde_json::from_str(escaped).unwrap();
        assert!(matches!(first.signature, Cow::Borrowed("构建")));
        assert!(matches!(second.signature, Cow::Owned(_)));
        assert_eq!(first.signature, second.signature);

        let plan = plan::compile(&plan::DEFAULT.replace("failed, 5", "failed, 2")).unwrap();
        let scan = |data: &str| fold(data.as_bytes(), &plan);
        let input = format!("{plain}\n{escaped}\n{plain}\n");
        let all_plain = scan(&format!("{plain}\n").repeat(3)).unwrap();
        // The byte digest covers the original spelling before decoding.
        assert_ne!(all_plain.digest, scan(&input).unwrap().digest);
        let mut rows = input;
        for name in ["z", "x", "a", "b"] {
            rows.push_str(&plain.replace("构建", name));
            rows.push('\n');
        }
        let s = scan(&rows).unwrap().summary;
        assert_eq!((s.groups, s.matched, s.top.len()), (5, 7, 2));
        assert_eq!(s.top[0].signature, "构建");
        assert_eq!((s.top[0].count, s.top[0].duration_ms), (3, 9));
        assert_eq!(s.top[1].signature, "a");

        // A filtered row is still validated.
        let invalid = r#"{"signature":" ","status":"passed","duration_ms":3}"#;
        assert!(matches!(scan(invalid), Err(e) if e.to_string() == "invalid signature on row 1"));
    }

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
    fn leaders_match_independent_rankings() {
        let leaders = include_str!("../examples/leaders.mica");
        let rare = include_str!("../examples/rare-failure.jsonl");
        let ties = r#"{"status":"failed","signature":"z","duration_ms":4294967295}
{"status":"failed","signature":"z","duration_ms":1}
{"status":"failed","signature":"z","duration_ms":0}
{"status":"failed","signature":"a","duration_ms":2147483648}
{"status":"failed","signature":"a","duration_ms":2147483648}
{"status":"passed","signature":"a","duration_ms":4294967295}
{"status":"skipped","signature":"a","duration_ms":4294967295}
"#;
        let compare = |src: &str, input: &str| {
            let scan =
                |script: &str| fold(input.as_bytes(), &plan::compile(script).unwrap()).unwrap();
            let mut count = scan(&src.replace("ci.leaders(failed)", "ci.top(failed, 1)"));
            let time = scan(&src.replace("ci.leaders(failed)", "ci.by_time(failed, 1)"));
            let both = scan(src);
            assert_eq!(count.digest, both.digest);
            assert_eq!(time.digest, both.digest);
            if time.summary.top != count.summary.top {
                count.summary.top.extend(time.summary.top);
            }
            count.summary.criteria.order = Order::CountAndDuration;
            assert_eq!(both.summary, count.summary);
            both.summary.top
        };
        let winners = compare(leaders, ties);
        assert_eq!(winners[0].signature, "z");
        assert_eq!(winners[1].signature, "a");
        assert_eq!(winners[1].duration_ms, 1_u64 << 32);
        let reversed = ties.lines().rev().collect::<Vec<_>>().join("\n");
        assert_eq!(compare(leaders, &reversed), winners);
        assert_eq!(compare(leaders, &ties.replace("\"z\"", "\"A\"")).len(), 1);
        assert_eq!(compare(leaders, rare)[1].signature, "schema-migration");
        for (ms, length) in [(8000, 1), (8001, 0)] {
            let source = leaders.replace(
                "failed = ci.failed(rows)",
                &format!("f = ci.failed(rows)\nfailed = ci.at_least_ms(f, {ms})"),
            );
            assert_eq!(compare(&source, rare).len(), length);
        }
    }

    #[test]
    fn streaks_end_on_pass() {
        let src = include_str!("../examples/streaks.mica");
        let data = br#"{"signature":"a","status":"failed","duration_ms":10}
{"signature":"b","status":"failed","duration_ms":4294967295}
{"signature":"\u0061","status":"passed","duration_ms":0}
{"signature":"c","status":"failed","duration_ms":14}
{"signature":"b","status":"skipped","duration_ms":19}
{"signature":"b","status":"failed","duration_ms":1}
{"signature":"a","status":"failed","duration_ms":0}
{"signature":"c","status":"passed","duration_ms":0}
{"signature":"d","status":"failed","duration_ms":70}
{"signature":"a","status":"skipped","duration_ms":4}
"#;
        let scan = |script: &str| fold(&data[..], &plan::compile(script).unwrap()).unwrap();
        let full = scan(src);
        let limited = scan(&src.replace("rows, 5", "rows, 2"));
        assert_eq!(full.digest, limited.digest);
        assert_eq!(full.digest, scan(plan::DEFAULT).digest);
        let s = limited.summary;
        assert_eq!((s.rows, s.matched, s.groups), (10, 4, 3));
        assert_eq!(s.top, full.summary.top[..2]);
        assert_eq!(
            serde_json::to_value(s.top).unwrap(),
            serde_json::json!([
                {"signature":"b", "count":2, "duration_ms":4294967296_u64},
                {"signature":"a", "count":1, "duration_ms":0}
            ])
        );
    }

    #[test]
    fn longest_run_is_not_the_total() {
        let a = include_bytes!("../examples/steady.jsonl");
        let b = include_bytes!("../examples/burst.jsonl");
        for source in [plan::DEFAULT, include_str!("../examples/summary.mica")] {
            let plan = plan::compile(source).unwrap();
            let first = fold(&a[..], &plan).unwrap();
            let second = fold(&b[..], &plan).unwrap();
            assert_eq!(first.summary, second.summary);
            assert_ne!(first.digest, second.digest);
            assert_eq!(first.summary.top.len(), 2);
            assert_eq!(first.summary.top[0].signature, "compile");
        }
        let plan = plan::compile(include_str!("../examples/peak.mica")).unwrap();
        let report =
            |input: &[u8]| serde_json::to_value(fold(input, &plan).unwrap().summary).unwrap();
        assert_eq!(
            report(a)["top"],
            serde_json::json!([
                {"signature":"publish","count":1,"duration_ms":80,"max_duration_ms":80}
            ])
        );
        assert_eq!(
            report(b)["top"],
            serde_json::json!([
                {"signature":"compile","count":2,"duration_ms":120,"max_duration_ms":99}
            ])
        );
    }

    #[test]
    fn peak_ties_and_limits() {
        let plan = plan::compile(&plan::DEFAULT.replace("ci.top", "ci.by_max_time")).unwrap();
        let data = br#"{"status":"failed","signature":"z","duration_ms":4294967295}
{"status":"failed","signature":"z","duration_ms":1}
{"status":"failed","signature":"a","duration_ms":4294967295}
{"status":"failed","signature":"zero","duration_ms":0}
{"status":"passed","signature":"ignored","duration_ms":4294967295}
{"status":"skipped","signature":"ignored","duration_ms":4294967295}
"#;
        let summary = fold(&data[..], &plan).unwrap().summary;
        assert_eq!((summary.rows, summary.matched, summary.groups), (6, 4, 3));
        assert_eq!(summary.top[0].signature, "a");
        assert_eq!(summary.top[1].duration_ms, 1u64 << 32);
        assert_eq!(summary.top[1].max_duration_ms, Some(u32::MAX));
        assert_eq!(summary.top[2].max_duration_ms, Some(0));
        assert_eq!(size_of::<Totals>(), size_of::<(u64, u64)>());
    }

    #[test]
    fn duration_filter_precedes_grouping() {
        let data = br#"{"status":"failed","signature":"fast","duration_ms":79}
{"status":"passed","signature":"fast","duration_ms":200}
{"status":"skipped","signature":"skipped","duration_ms":90}
{"status":"failed","signature":"auth","duration_ms":79}
{"status":"failed","signature":"auth","duration_ms":80}
{"status":"failed","signature":"auth","duration_ms":81}
{"status":"failed","signature":"cart","duration_ms":4294967295}
"#;
        let script = include_str!("../examples/latency.mica");
        let scan = |src: &str| fold(&data[..], &plan::compile(src).unwrap()).unwrap();
        let filtered = scan(script);
        let original = scan(plan::DEFAULT);
        assert_eq!(filtered.digest, original.digest);
        assert_eq!(filtered.summary.input_bytes, data.len() as u64);
        let old = serde_json::to_value(original.summary).unwrap();
        assert!(old.get("min_duration_ms").is_none());
        let _: Summary = serde_json::from_value(old).unwrap();
        let summary = filtered.summary;
        assert_eq!((summary.rows, summary.matched, summary.groups), (7, 3, 2));
        assert_eq!(summary.top[0].signature, "auth");
        assert_eq!((summary.top[0].count, summary.top[0].duration_ms), (2, 161));
        for rank in ["ci.by_time", "ci.by_max_time"] {
            let src = script.replace("ci.top", rank).replace("slow, 5", "slow, 1");
            let s = scan(&src).summary;
            assert_eq!((s.matched, s.groups, s.top.len()), (3, 2, 1));
            assert_eq!(s.top[0].signature, "cart");
        }
        let all = script
            .replace("failed = ci.failed(rows)\n", "")
            .replace("(failed, 80)", "(rows, 80)");
        assert_eq!(scan(&all).summary.matched, 5);
        assert_eq!(scan(&script.replace("80", "4294967295")).summary.matched, 1);
    }

    #[test]
    fn failure_rates() {
        let source = include_str!("../examples/rate.mica");
        let plan = plan::compile(source).unwrap();
        let rows = br#"{"status":"passed","signature":"ok","duration_ms":3}
{"status":"skipped","signature":"skip","duration_ms":0}
{"status":"passed","signature":"z","duration_ms":500}
{"status":"failed","signature":"z","duration_ms":10}
{"status":"skipped","signature":"a","duration_ms":0}
{"status":"failed","signature":"a","duration_ms":15}
{"status":"failed","signature":"a","duration_ms":25}
{"status":"passed","signature":"a","duration_ms":501}
{"status":"passed","signature":"a","duration_ms":502}
"#;
        let report = fold(&rows[..], &plan).unwrap().summary;
        assert_eq!((report.rows, report.matched, report.groups), (9, 3, 2));
        assert_eq!(
            serde_json::to_value(report.top).unwrap(),
            serde_json::json!([
                {"signature":"a","count":2,"attempts":4,"duration_ms":40},
                {"signature":"z","count":1,"attempts":2,"duration_ms":10}
            ])
        );
        let one = plan::compile(&source.replace("rows, 2", "rows, 1")).unwrap();
        let report = fold(&rows[..], &one).unwrap().summary;
        assert_eq!((report.matched, report.groups, report.top.len()), (3, 2, 1));
        let only_skip = br#"{"status":"skipped","signature":"x","duration_ms":0}"#;
        let empty = fold(&only_skip[..], &plan).unwrap().summary;
        assert_eq!((empty.matched, empty.groups, empty.top.len()), (0, 0, 0));
    }

    #[test]
    fn close_rates() {
        // Cross products differ by one and exceed u32. No large input needed.
        let ratio = |count, attempts| Totals {
            count,
            detail: attempts,
            duration_ms: 0,
        };
        let a = ratio(100_000, 100_001);
        let b = ratio(99_999, 100_000);
        assert_eq!(a.compare(&b, Order::FailureRate), Ordering::Greater);
        assert_eq!(b.compare(&a, Order::FailureRate), Ordering::Less);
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

#[cfg(test)]
mod scan_cost;
