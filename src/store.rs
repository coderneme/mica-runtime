//! The row is also the outbox. Only a validated summary survives the scan.
//! No execution lock, input file, or model connection is held during a wait.
use crate::{
    plan, slots, storage,
    stream::{self, scan, Evidence},
};
use anyhow::{bail, ensure, Context, Result};
use rusqlite::{params, Connection, OptionalExtension, TransactionBehavior};
use serde::{Deserialize, Serialize};
use serde_json::{json, value::RawValue, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeMap, HashSet},
    path::{Path, PathBuf},
    time::Duration,
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Job {
    pub id: String,
    pub input: String,
}

// Multiple requests can refer to a single scan. Positions refer to the
// caller's manifest, never the lexical or completion order of the scans.
fn group_inputs(jobs: &[Job], limit: usize) -> Result<Vec<(&str, Vec<usize>)>> {
    ensure!(
        (1..=limit).contains(&jobs.len()),
        "expected 1..{limit} jobs"
    );
    let mut seen = HashSet::new();
    let mut by_input = BTreeMap::<&str, Vec<usize>>::new();
    for (i, job) in jobs.iter().enumerate() {
        ensure!(
            stream::valid_id(&job.id) && seen.insert(&job.id),
            "invalid or duplicate job id in batch"
        );
        by_input.entry(&job.input).or_default().push(i);
    }

    Ok(by_input.into_iter().collect())
}

#[derive(Serialize)]
struct Item<'a> {
    id: &'a str,
    input: &'a str,
    summary: &'a RawValue,
}

#[derive(Serialize)]
struct Report<'a> {
    input_scans: usize,
    items: Vec<Item<'a>>,
}

// Keep one encoded summary per input. Only indices live per manifest entry.
// Publish a single report once every input has succeeded and the slot is free.
pub fn run_manifest(
    home: &Path,
    wait: Duration,
    plan: &plan::Plan,
    jobs: &[Job],
) -> Result<String> {
    let groups = group_inputs(jobs, 100)?;
    let mut summaries = Vec::with_capacity(groups.len());
    let mut positions = vec![0; jobs.len()];
    {
        let _inputs = storage::admit(home, None)?;
        let _grant = slots::acquire(home, 1, wait)?;
        for (name, indices) in groups {
            let data =
                scan(home, name, plan).with_context(|| format!("job {}", jobs[indices[0]].id))?;
            for i in indices {
                positions[i] = summaries.len();
            }
            summaries.push(RawValue::from_string(data.summary)?);
        }
    }
    let items = jobs
        .iter()
        .zip(positions)
        .map(|(job, i)| Item {
            id: &job.id,
            input: &job.input,
            summary: &summaries[i],
        })
        .collect();
    Ok(serde_json::to_string(&Report {
        input_scans: summaries.len(),
        items,
    })?)
}

pub struct Store {
    pub home: PathBuf,
    db: Connection,
    wait: Duration,
}
fn validate_ttl(ttl: Option<u64>) -> Result<()> {
    if let Some(t) = ttl {
        ensure!((1..=604800).contains(&t), "ttl_seconds must be 1..604800");
    }
    Ok(())
}
fn request_key(job: &Job, digest: &str, source: &str, ttl: Option<u64>) -> String {
    let mut h = Sha256::new();
    for s in ["mica/v1", &job.id, &job.input, digest, source] {
        h.update((s.len() as u64).to_be_bytes());
        h.update(s.as_bytes());
    }
    // Preserve v1 keys for all submissions without a deadline.
    if let Some(t) = ttl {
        h.update(b"ttl-v1");
        h.update(t.to_be_bytes());
    }
    format!("{:x}", h.finalize())
}

// Many jobs may be waiting, while few have a deadline due. In all three
// expiry checks, likely() helps SQLite choose the partial deadlines index
// over a walk through every waiting job. It does not change the predicate.
const ANY_DUE: &str = "SELECT EXISTS(
    SELECT 1 FROM jobs WHERE likely(state='waiting') AND expires_ms <=
    CAST(unixepoch('subsec') * 1000 AS INTEGER)
)";

const CHECK_REPLY: &str = "SELECT request,phase,answer FROM visible_jobs WHERE id=?1";

impl Store {
    pub fn init(home: &Path, wait: Duration) -> Result<Self> {
        storage::prepare_dir(home, "home")?;
        storage::prepare_dir(&home.join("inputs"), "inputs")?;
        let dbname = home.join("jobs.sqlite");
        storage::database_exists(&dbname)?;
        Self::from_connection(home, Connection::open(dbname)?, wait)
    }

    fn from_connection(home: &Path, mut db: Connection, wait: Duration) -> Result<Self> {
        db.busy_timeout(Duration::from_secs(5))?;
        db.execute_batch(
            "PRAGMA cache_size=-1024; PRAGMA synchronous=FULL;
             PRAGMA temp_store=MEMORY; PRAGMA max_page_count=8192;",
        )?;
        let version: i64 = db.query_row("PRAGMA user_version", [], |r| r.get(0))?;
        ensure!((0..=3).contains(&version), "incompatible database version");
        if version < 3 {
            // Serialize migration and re-read inside the lock in case a peer won.
            let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
            let locked: i64 = tx.query_row("PRAGMA user_version", [], |r| r.get(0))?;
            ensure!((0..=3).contains(&locked), "incompatible database version");
            if locked == 0 {
                tx.execute_batch(
                    "CREATE TABLE jobs(
                    id TEXT PRIMARY KEY, input TEXT NOT NULL, request TEXT UNIQUE NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('waiting','done','cancelled')),
                    summary TEXT NOT NULL, answer TEXT,
                    created INTEGER NOT NULL DEFAULT (unixepoch()),
                    modified INTEGER NOT NULL DEFAULT (unixepoch()));
                    CREATE INDEX states ON jobs(state,id);",
                )?;
            }
            if locked < 2 {
                tx.execute_batch("ALTER TABLE jobs ADD COLUMN expires_ms INTEGER;
                    ALTER TABLE jobs ADD COLUMN expired INTEGER NOT NULL DEFAULT 0;
                    CREATE INDEX deadlines ON jobs(expires_ms) WHERE state='waiting' AND expires_ms IS NOT NULL;
                    CREATE VIEW visible_jobs AS SELECT *, CASE WHEN expired=1 THEN 'expired'
                        ELSE state END AS phase FROM jobs;
                    PRAGMA user_version=2;")?;
            }
            if locked < 3 {
                storage::migrate(&tx)?;
            }
            tx.commit()?;
        }
        Ok(Self {
            home: home.to_owned(),
            db,
            wait,
        })
    }

    pub fn peer(&self) -> Result<Self> {
        Self::init(&self.home, self.wait)
    }

    // No timer or process is required during a wait. Persist terminal expiry
    // on the first observation; an expired task cannot revive on clock rollback.
    fn observe_expiry(&self) -> Result<()> {
        let due: bool = self
            .db
            .prepare_cached(ANY_DUE)?
            .query_row([], |r| r.get(0))?;
        if due {
            let tx =
                rusqlite::Transaction::new_unchecked(&self.db, TransactionBehavior::Immediate)?;
            Self::prepare_write(&tx)?;
            tx.commit()?;
        }
        Ok(())
    }
    fn prepare_write(db: &Connection) -> Result<()> {
        storage::enforce(db)?;
        db.execute("UPDATE jobs SET state='cancelled', expired=1, modified=unixepoch()
                WHERE likely(state='waiting') AND expires_ms <= CAST(unixepoch('subsec') * 1000 AS INTEGER)",[])?;
        Ok(())
    }
    fn persist(
        &mut self,
        job: &Job,
        data: &Evidence,
        source: &str,
        ttl: Option<u64>,
    ) -> Result<Value> {
        let key = request_key(job, &data.input_digest, source, ttl);
        // Read the receipt and pending expirations in the same snapshot.
        // A matching request never changes, but a waiting job can expire.
        let replay = |db: &Connection| -> Result<Option<(Value, bool)>> {
            let current: Option<(String, String, bool)> = db
                .prepare_cached(
                    "SELECT request, phase, EXISTS(
                         SELECT 1 FROM jobs WHERE likely(state='waiting') AND expires_ms <=
                             CAST(unixepoch('subsec') * 1000 AS INTEGER)
                     ) FROM visible_jobs WHERE id=?1",
                )?
                .query_row([&job.id], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))
                .optional()?;
            let Some((previous, state, due)) = current else {
                return Ok(None);
            };
            ensure!(
                previous == key,
                "job already exists with different input or program"
            );
            let receipt = json!({"id":job.id,"created":false,"state":state,"request":key});
            Ok(Some((receipt, due)))
        };
        if let Some((receipt, false)) = replay(&self.db)? {
            return Ok(receipt);
        }

        let tx = self
            .db
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        Self::prepare_write(&tx)?;
        // A peer may have inserted this ID, or the expiry sweep changed it.
        if let Some((receipt, _)) = replay(&tx)? {
            tx.commit()?;
            return Ok(receipt);
        }
        let count: i64 = tx.query_row("SELECT count(*) FROM jobs", [], |r| r.get(0))?;
        ensure!(
            count < 10000,
            "job limit reached; archive this home before creating a new one"
        );
        let state = if data.waiting { "waiting" } else { "done" };
        tx.execute(
            "INSERT INTO jobs(id,input,request,state,summary,expires_ms,input_digest)
             VALUES(?1,?2,?3,?4,?5,CAST(unixepoch('subsec') * 1000 AS INTEGER)+?6,?7)",
            params![
                job.id,
                job.input,
                key,
                state,
                data.summary,
                ttl.filter(|_| data.waiting).map(|t| t as i64 * 1000),
                data.input_digest
            ],
        )?;
        tx.commit()?;
        Ok(json!({"id":job.id,"created":true,"state":state,"request":key}))
    }
    pub fn submit(&mut self, job: Job, source: &str, ttl: Option<u64>) -> Result<Value> {
        validate_ttl(ttl)?;
        let p = plan::compile(source)?;
        let _inputs = storage::admit(&self.home, Some(&self.db))?;
        ensure!(stream::valid_id(&job.id), "invalid job id");
        let evidence = {
            let _grant = slots::acquire(&self.home, 1, self.wait)?;
            scan(&self.home, &job.input, &p)?
        };
        let receipt = self.persist(&job, &evidence, source, ttl)?;
        let mut item = self.show(&job.id)?;
        item["created"] = receipt["created"].clone();
        Ok(item)
    }
    pub fn batch(
        &mut self,
        jobs: Vec<Job>,
        source: &str,
        workers: usize,
        ttl: Option<u64>,
    ) -> Result<Value> {
        validate_ttl(ttl)?;
        ensure!((1..=4).contains(&workers), "workers must be 1..4");
        let groups = group_inputs(&jobs, 1000)?;
        let p = plan::compile(source)?;
        let _inputs = storage::admit(&self.home, Some(&self.db))?;
        let mut items = vec![Value::Null; jobs.len()];
        let (mut created, mut errors, mut scans) = (0, 0, 0);
        let mut grants = slots::acquire(&self.home, workers.min(jobs.len()), self.wait)?;
        // Preserve the original grant in worker_limit. Return unused slots
        // before starting workers, even if every job uses the same input.
        let worker_limit = grants.len();
        grants.truncate(groups.len());
        let workers = grants.len();
        let home = self.home.clone();
        let (send, recv) = std::sync::mpsc::sync_channel(workers);
        std::thread::scope(|scope| {
            for (lane, grant) in grants.into_iter().enumerate() {
                let (tx, plan, path, groups) = (send.clone(), &p, home.as_path(), &groups);
                scope.spawn(move || {
                    let _grant = grant;
                    for (name, indices) in groups.iter().skip(lane).step_by(workers) {
                        if tx.send((indices, scan(path, name, plan))).is_err() {
                            break;
                        }
                    }
                });
            }
            drop(send);
            // The writer consumes each bounded summary once, retaining only
            // the per-job receipts in manifest order. No cross-batch cache.
            for (indices, result) in recv {
                scans += 1;
                for &i in indices {
                    let job = &jobs[i];
                    let receipt = match &result {
                        Ok(data) => self
                            .persist(job, data, source, ttl)
                            .map_err(|e| format!("{e:#}")),
                        Err(e) => Err(format!("{e:#}")),
                    };
                    items[i] = match receipt {
                        Ok(r) => {
                            created += usize::from(r["created"] == true);
                            r
                        }
                        Err(error) => {
                            errors += 1;
                            json!({"id":job.id, "error":error})
                        }
                    };
                }
            }
        });
        Ok(json!({"created":created, "errors":errors, "items":items,
            "worker_limit":worker_limit, "scan_workers":workers, "input_scans":scans}))
    }
    fn saved_job(row: &rusqlite::Row<'_>) -> Result<Value> {
        let mut job = json!({
            "id": row.get_ref("id")?.as_str()?,
            "input": row.get_ref("input")?.as_str()?,
            "request": row.get_ref("request")?.as_str()?,
            "state": row.get_ref("phase")?.as_str()?,
            "answer": row.get_ref("answer")?.as_str_or_null()?,
            "expires_at_ms": row.get::<_, Option<i64>>("expires_ms")?,
        });
        // Move the parsed tree into the result. Passing it through json! would
        // visit every field again to turn a Value back into a Value.
        job["summary"] = serde_json::from_str(row.get_ref("summary")?.as_str()?)?;
        Ok(job)
    }

    pub fn show(&self, id: &str) -> Result<Value> {
        self.observe_expiry()?;
        let mut st = self
            .db
            .prepare_cached("SELECT * FROM visible_jobs WHERE id=?1")?;
        let mut rows = st.query([id])?;
        Self::saved_job(rows.next()?.context("job not found")?)
    }

    // Both consumers need compact JSON. The encoded page is also the byte
    // counter, so we only hold one parsed job at a time.
    pub fn pending_json(&self, after: &str, limit: usize, details: bool) -> Result<String> {
        const PAGE_BYTES: usize = 24 * 1024;
        ensure!((1..=100).contains(&limit), "limit must be 1..100");
        self.observe_expiry()?;
        let sql = if details {
            "SELECT * FROM visible_jobs WHERE state='waiting' AND id>?1 ORDER BY id LIMIT ?2"
        } else {
            "SELECT id,request FROM jobs WHERE state='waiting' AND id>?1 ORDER BY id LIMIT ?2"
        };
        let mut st = self.db.prepare(sql)?;
        let mut rows = st.query(params![after, (limit + usize::from(details)) as i64])?;
        let mut page = br#"{"items":["#.to_vec();
        let end = page.len() + PAGE_BYTES - 2; // Both array brackets count.
        let mut cursor = Value::Null;
        for i in 0..=limit {
            let Some(row) = rows.next()? else {
                cursor = Value::Null;
                break;
            };
            if i == limit {
                break; // A lookahead row exists. Keep the last delivered ID.
            }
            let mut item = if details {
                Self::saved_job(row)?
            } else {
                json!({"id":row.get_ref(0)?.as_str()?, "request":row.get_ref(1)?.as_str()?})
            };
            let start = page.len();
            if i > 0 {
                page.push(b',');
            }
            serde_json::to_writer(&mut page, &item)?;
            if details && page.len() > end {
                ensure!(i > 0, "job exceeds pending page budget");
                page.truncate(start); // Remove this item and its comma together.
                break;
            }
            cursor = item["id"].take();
        }
        page.push(b']');
        if details {
            page.extend_from_slice(br#","next_after":"#);
            serde_json::to_writer(&mut page, &cursor)?;
        }
        page.push(b'}');
        Ok(String::from_utf8(page)?)
    }

    // Only waiting rows can change. A terminal reply can be checked with one
    // read, including the distinction between cancellation and an expired job.
    fn is_replay(
        &self,
        id: &str,
        request: &str,
        target: &str,
        answer: Option<&str>,
    ) -> Result<bool> {
        let (key, state, previous): (String, String, Option<String>) = self
            .db
            .prepare_cached(CHECK_REPLY)?
            .query_row([id], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))
            .optional()?
            .context("job not found")?;
        ensure!(key == request, "request does not match this job");
        match state.as_str() {
            "waiting" => Ok(false),
            "expired" => bail!("reply deadline expired"),
            s if s == target && previous.as_deref() == answer => Ok(true),
            _ => bail!("conflicting reply or terminal state"),
        }
    }

    pub fn settle(&mut self, id: &str, request: &str, answer: Option<&str>) -> Result<Value> {
        if let Some(a) = answer {
            ensure!(
                !a.trim().is_empty() && a.len() <= 4096,
                "answer must be 1..4096 bytes"
            )
        }
        let target = if answer.is_some() {
            "done"
        } else {
            "cancelled"
        };
        let mut changed = false;
        if !self.is_replay(id, request, target, answer)? {
            let tx = self
                .db
                .transaction_with_behavior(TransactionBehavior::Immediate)?;
            Self::prepare_write(&tx)?;
            changed = tx.execute(
                "UPDATE jobs SET state=?1,answer=?2,modified=unixepoch()
                 WHERE id=?3 AND state='waiting' AND request=?4",
                params![target, answer, id, request],
            )? == 1;
            tx.commit()?;

            // Expiry or another reply may have won since the read. Persist any
            // expiry first, then classify the immutable result by the same rule.
            if !changed {
                ensure!(
                    self.is_replay(id, request, target, answer)?,
                    "job changed before commit"
                );
            }
        }
        Ok(json!({"id":id,"state":target,"committed":changed}))
    }
    pub fn quota(&mut self, inputs: Option<u64>, pages: Option<u64>) -> Result<Value> {
        storage::configure(&self.home, &mut self.db, inputs, pages)
    }
    pub fn prune(&self, input: &str, apply: Option<&str>) -> Result<Value> {
        self.observe_expiry()?;
        storage::prune(&self.home, &self.db, input, apply)
    }
    pub fn status(&self) -> Result<Value> {
        self.observe_expiry()?;
        // Every job retains its summary. Only a committed reply adds answer bytes.
        // Read all counters in one snapshot, without decoding either text column.
        let mut status = self.db.query_row(
            "SELECT count(*) FILTER (WHERE phase='waiting') AS waiting,
                    count(*) FILTER (WHERE phase='done') AS done,
                    count(*) FILTER (WHERE phase='cancelled') AS cancelled,
                    count(*) FILTER (WHERE phase='expired') AS expired,
                    coalesce(sum(octet_length(summary)) FILTER (WHERE phase='waiting'),0)
                        AS waiting_summary_bytes,
                    coalesce(max(octet_length(summary)) FILTER (WHERE phase='waiting'),0)
                        AS max_waiting_summary_bytes,
                    coalesce(sum(octet_length(summary)),0) AS retained_summary_bytes,
                    coalesce(sum(octet_length(answer)),0) AS retained_answer_bytes
             FROM visible_jobs",
            [],
            |row| {
                let mut counters = json!({});
                for i in 0..row.as_ref().column_count() {
                    counters[row.as_ref().column_name(i)?] = row.get::<_, u64>(i)?.into();
                }
                Ok(counters)
            },
        )?;
        let usage = storage::usage(&self.home, &self.db)?;
        status["scan_capacity"] = slots::CAPACITY.into();
        status["version"] = env!("CARGO_PKG_VERSION").into();
        status["db_bytes"] = usage["db_bytes"].clone();
        status["storage"] = usage;
        Ok(status)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_follow_state_changes() -> Result<()> {
        let mut store =
            Store::from_connection(Path::new(""), Connection::open_in_memory()?, Duration::ZERO)?;
        store.db.execute_batch(
            "INSERT INTO jobs(id,input,request,state,summary,expires_ms) VALUES
             ('a','ci.jsonl','ra','waiting','{}',NULL),
             ('b','ci.jsonl','rb','waiting','{}',NULL),
             ('c','ci.jsonl','rc','waiting','{}',NULL),
             ('d','ci.jsonl','rd','waiting','{}',4102444800000),
             ('e','ci.jsonl','re','waiting','{}',NULL);",
        )?;
        assert_eq!(store.show("a")?["state"], "waiting");
        store.settle("a", "ra", Some("saved"))?;
        store.settle("b", "rb", None)?;
        assert_eq!(store.show("a")?["answer"], "saved");
        assert_eq!(store.show("b")?["state"], "cancelled");

        // A read of an unrelated ID still records every due deadline once.
        store.db.execute(
            "UPDATE jobs SET expires_ms=0 WHERE id IN ('a','b','c','e')",
            [],
        )?;
        let before = store.db.total_changes();
        assert_eq!(store.show("d")?["state"], "waiting");
        assert_eq!(store.db.total_changes(), before + 2);
        for (id, phase) in [
            ("a", "done"),
            ("b", "cancelled"),
            ("c", "expired"),
            ("e", "expired"),
        ] {
            assert_eq!(store.show(id)?["state"], phase);
        }
        assert_eq!(store.show("a")?["answer"], "saved");
        assert_eq!(store.db.total_changes(), before + 2);
        Ok(())
    }

    #[test]
    fn deadline_lookup() -> Result<()> {
        use rusqlite::StatementStatus::VmStep;
        let store =
            Store::from_connection(Path::new(""), Connection::open_in_memory()?, Duration::ZERO)?;
        let db = &store.db;
        let baseline = ANY_DUE.replace("likely(state='waiting')", "state='waiting'");
        // Count VM steps separately from timings. Both queries must agree.
        // The planner and exact step counts can vary across SQLite versions.
        for count in [1, 10, 100] {
            db.execute("DELETE FROM jobs", [])?;
            for id in 0..count {
                db.execute(
                    "INSERT INTO jobs(id,input,request,state,summary) VALUES
                            (?1,'ci.jsonl',?1,'waiting','{}')",
                    [id],
                )?;
            }
            for (shape, deadline) in [
                ("none", None),
                ("future", Some(4102444800000_i64)),
                ("due", Some(0)),
            ] {
                db.execute("UPDATE jobs SET expires_ms=?1", [deadline])?;
                let steps = |sql: &str| -> Result<i32> {
                    let mut stmt = db.prepare(sql)?;
                    let due: bool = stmt.query_row([], |r| r.get(0))?;
                    assert_eq!(due, deadline == Some(0));
                    Ok(stmt.get_status(VmStep))
                };
                let record = json!({"sqlite":rusqlite::version(), "jobs":count, "deadlines":shape,
                                    "plain":steps(&baseline)?, "hint":steps(ANY_DUE)?});
                println!("lookup {record}");
            }
        }
        Ok(())
    }

    #[test]
    fn submission_replay_and_expiry() -> Result<()> {
        use std::cell::Cell;
        thread_local! { static WRITES: Cell<usize> = const { Cell::new(0) }; }

        let mut store =
            Store::from_connection(Path::new(""), Connection::open_in_memory()?, Duration::ZERO)?;
        // Count transaction starts on this test database only, after migration.
        store.db.trace(Some(|sql| {
            if sql.starts_with("BEGIN IMMEDIATE") {
                WRITES.set(WRITES.get() + 1);
            }
        }));
        let data = Evidence {
            summary: "{}".into(),
            input_digest: "same".into(),
            waiting: true,
        };
        let submit = |store: &mut Store, id: &str| {
            let job = Job {
                id: id.into(),
                input: "ci.jsonl".into(),
            };
            store.persist(&job, &data, plan::DEFAULT, Some(600))
        };
        let mut first = submit(&mut store, "a")?;
        assert_eq!(first["created"], true);
        assert_eq!(WRITES.get(), 1);
        first["created"] = false.into();
        assert_eq!(submit(&mut store, "a")?, first);
        assert_eq!(WRITES.get(), 1);

        // An unrelated deadline is still observed on a successful replay.
        submit(&mut store, "b")?;
        store
            .db
            .execute("UPDATE jobs SET expires_ms=0 WHERE id='b'", [])?;
        assert_eq!(submit(&mut store, "a")?, first);
        assert_eq!(WRITES.get(), 3);
        assert_eq!(submit(&mut store, "b")?["state"], "expired");
        assert_eq!(WRITES.get(), 3);

        // The replayed job can itself be due. Never return the pre-sweep state.
        store
            .db
            .execute("UPDATE jobs SET expires_ms=0 WHERE id='a'", [])?;
        first["state"] = "expired".into();
        assert_eq!(submit(&mut store, "a")?, first);
        assert_eq!(submit(&mut store, "a")?, first);
        assert_eq!(WRITES.get(), 4);
        Ok(())
    }

    #[test]
    fn reply_statement_reuse() -> Result<()> {
        use rusqlite::StatementStatus::{MemUsed, RePrepare, Run};
        let mut store =
            Store::from_connection(Path::new(""), Connection::open_in_memory()?, Duration::ZERO)?;
        for i in 0..100 {
            let answer = (i < 37).then_some("saved");
            let state = if answer.is_some() { "done" } else { "waiting" };
            store.db.execute(
                "INSERT INTO jobs(id,input,request,state,summary,answer)
                 VALUES (?1,'ci.jsonl',?1,?2,'{}',?3)",
                params![i.to_string(), state, answer],
            )?;
        }
        for (stage, first, changes, reads) in [("commit", 37, 63, 63), ("replay", 0, 0, 163)] {
            let before = store.db.total_changes();
            for i in first..100 {
                let key = i.to_string();
                let receipt = store.settle(&key, &key, Some("saved"))?;
                assert_eq!(receipt["committed"], stage == "commit");
            }
            assert_eq!(store.db.total_changes() - before, changes);

            // SQLite counts runs on this statement, not on the SQL text.
            let stmt = store.db.prepare_cached(CHECK_REPLY)?;
            assert_eq!(stmt.get_status(Run), reads);
            assert_eq!(stmt.get_status(RePrepare), 0);
            let report = json!({"stage":stage, "runs":stmt.get_status(Run),
                "reprepares":stmt.get_status(RePrepare), "bytes":stmt.get_status(MemUsed),
                "sqlite":rusqlite::version()});
            println!("lookup {report}");
        }
        Ok(())
    }

    #[test]
    fn replay_does_not_touch_other_jobs() -> Result<()> {
        let mut store =
            Store::from_connection(Path::new(""), Connection::open_in_memory()?, Duration::ZERO)?;
        // A deadline already due makes an unnecessary expiry sweep observable.
        // SQLite counts changes even when the transaction is later rolled back.
        store.db.execute_batch(
            "INSERT INTO jobs(id,input,request,state,summary,answer,expires_ms) VALUES
            ('a','ci.jsonl','ra','done','{}','saved',NULL),
            ('b','ci.jsonl','rb','cancelled','{}',NULL,NULL),
            ('c','ci.jsonl','rc','done','{}',NULL,NULL),
            ('d','ci.jsonl','rd','waiting','{}',NULL,0);",
        )?;
        let before = store.db.total_changes();
        let reply = store.settle("a", "ra", Some("saved"))?;
        assert_eq!(reply, json!({"id":"a","state":"done","committed":false}));
        let cancel = store.settle("b", "rb", None)?;
        assert_eq!(
            cancel,
            json!({"id":"b","state":"cancelled","committed":false})
        );
        assert!(store.settle("a", "ra", Some("saved ")).is_err());
        assert!(store.settle("a", "rb", Some("saved")).is_err());
        assert!(store.settle("b", "rb", Some("late")).is_err());
        // A synchronous report has no answer, but it was never cancelled.
        assert!(store.settle("c", "rc", None).is_err());
        assert_eq!(store.db.total_changes(), before);

        let late = store.settle("d", "rd", Some("late")).unwrap_err();
        assert_eq!(late.to_string(), "reply deadline expired");
        // Read directly so observing the row cannot itself record expiry.
        let phase: String =
            store
                .db
                .query_row("SELECT phase FROM visible_jobs WHERE id='d'", [], |row| {
                    row.get(0)
                })?;
        assert_eq!(phase, "expired");
        assert!(store.settle("d", "rd", None).is_err());
        assert_eq!(store.db.total_changes(), before + 1);
        Ok(())
    }
}
