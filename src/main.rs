mod plan;
mod protocol;
mod slots;
mod storage;
mod store;
mod stream;
use anyhow::{ensure, Context, Result};
use clap::{Parser, Subcommand};
use serde_json::{json, Value};
use std::{
    fs,
    io::{self, Read},
    path::{Path, PathBuf},
};
use store::{Job, Store};

#[derive(Parser)]
#[command(
    name = "mica",
    version,
    about = "Resumable JSONL summaries for agents. No outbound network."
)]
struct Cli {
    /// Trusted private state directory. Inputs must be inside HOME/inputs.
    #[arg(long, global = true, default_value = ".mica")]
    home: PathBuf,
    /// Maximum wait for a scan slot under this home (0..60000 ms).
    #[arg(long, global=true, default_value_t=5000, value_parser=clap::value_parser!(u64).range(0..=60000))]
    slot_wait_ms: u64,
    #[command(subcommand)]
    command: Command,
}
#[derive(Subcommand)]
enum Command {
    /// Create a private store and inputs directory. Does not overwrite existing jobs.
    Init,
    /// Type-check a .mica source file and show its execution plan.
    Check { script: PathBuf },
    /// Stream an input and create or replay a task.
    Submit {
        id: String,
        input: String,
        #[arg(long)]
        script: Option<PathBuf>,
        /// Expire a pending model reply after 1..604800 seconds. Default: no expiry.
        #[arg(long)]
        ttl_seconds: Option<u64>,
    },
    /// Read a JSON array of {id,input} jobs. Each job is atomic and retryable.
    Batch {
        manifest: PathBuf,
        #[arg(long)]
        script: Option<PathBuf>,
        /// Expire a pending model reply after 1..604800 seconds. Default: no expiry.
        #[arg(long)]
        ttl_seconds: Option<u64>,
        #[arg(long, default_value_t = 4)]
        workers: usize,
    },
    /// Inspect recorded evidence and a final answer.
    Show { id: String },
    /// List tasks parked on an external reply.
    Pending {
        #[arg(long, default_value = "")]
        after: String,
        #[arg(long, default_value_t = 100)]
        limit: usize,
        /// Include saved summaries and a next_after cursor, up to 24 KiB of items.
        #[arg(long)]
        details: bool,
    },
    /// Complete a waiting job. Read the answer on stdin when omitted.
    Resolve {
        id: String,
        request: String,
        answer: Option<String>,
    },
    /// Cancel a waiting job.
    Cancel { id: String, request: String },
    /// Print counters and storage usage.
    Status,
    /// Inspect storage or change persistent admission and database limits.
    Quota {
        /// Combined logical size of regular files directly under inputs/.
        #[arg(long)]
        input_bytes: Option<u64>,
        /// SQLite page cap, at least the current page count and at most 8192.
        #[arg(long)]
        db_pages: Option<u64>,
    },
    /// Preview reclaiming an input used by completed jobs. Supply its SHA-256 to remove it.
    PruneInput {
        input: String,
        #[arg(long, value_name = "SHA256")]
        apply: Option<String>,
    },
    /// Start a single MCP session on stdin/stdout.
    Serve,
    /// Serve MCP sessions sequentially on HOME/mica.sock.
    Daemon,
}
fn bounded(reader: impl Read, limit: usize) -> Result<String> {
    let mut s = String::new();
    reader.take(limit as u64 + 1).read_to_string(&mut s)?;
    ensure!(s.len() <= limit, "size limit exceeded");
    Ok(s)
}
fn file(path: &Path, limit: usize) -> Result<String> {
    let f = fs::File::open(path).with_context(|| format!("cannot open {}", path.display()))?;
    ensure!(f.metadata()?.is_file(), "expected a regular file");
    bounded(f, limit)
}
fn source(path: Option<PathBuf>) -> Result<String> {
    match path {
        Some(p) => file(&p, plan::LIMIT),
        None => Ok(plan::DEFAULT.to_owned()),
    }
}
fn run() -> Result<Option<Value>> {
    let cli = Cli::parse();
    if let Command::Check { script } = &cli.command {
        return Ok(Some(json!(plan::compile(&file(script, plan::LIMIT)?)?)));
    }
    let mut db = Store::init(
        &cli.home,
        std::time::Duration::from_millis(cli.slot_wait_ms),
    )?;
    Ok(Some(match cli.command {
        Command::Check { .. } => unreachable!(),
        Command::Init => json!({"home":db.home,"inputs":db.home.join("inputs")}),
        Command::Submit {
            id,
            input,
            script,
            ttl_seconds,
        } => db.submit(Job { id, input }, &source(script)?, ttl_seconds)?,
        Command::Batch {
            manifest,
            script,
            workers,
            ttl_seconds,
        } => {
            let jobs = serde_json::from_str(&file(&manifest, 256 * 1024)?)?;
            db.batch(jobs, &source(script)?, workers, ttl_seconds)?
        }
        Command::Status => db.status()?,
        Command::Quota {
            input_bytes,
            db_pages,
        } => db.quota(input_bytes, db_pages)?,
        Command::PruneInput { input, apply } => db.prune(&input, apply.as_deref())?,
        Command::Pending {
            after,
            limit,
            details,
        } => {
            println!("{}", db.pending_json(&after, limit, details)?);
            return Ok(None);
        }
        Command::Show { id } => db.show(&id)?,
        Command::Cancel { id, request } => db.settle(&id, &request, None)?,
        Command::Resolve {
            id,
            request,
            answer,
        } => {
            let text = match answer {
                Some(s) => s,
                None => bounded(io::stdin().lock(), 4096)?,
            };
            db.settle(&id, &request, Some(&text))?
        }
        Command::Serve => {
            protocol::serve(&mut db, io::stdin().lock(), io::stdout().lock())?;
            return Ok(None);
        }
        Command::Daemon => {
            protocol::daemon(&mut db)?;
            return Ok(None);
        }
    }))
}
fn main() {
    match run() {
        Ok(Some(v)) => {
            println!("{v}");
            if v["errors"].as_u64().unwrap_or(0) > 0 {
                std::process::exit(2)
            }
        }
        Ok(None) => (),
        Err(e) => {
            eprintln!("{}", json!({"error":format!("{e:#}")}));
            std::process::exit(1)
        }
    }
}
