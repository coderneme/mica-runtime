mod protocol;
mod slots;
mod storage;
mod store;
use anyhow::{ensure, Context, Result};
use clap::{Args, Parser, Subcommand};
use mica_runtime::cli::{plan, stream};
use serde_json::{json, Value};
use std::{
    fs,
    io::{self, Read, Write},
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
    /// Private directory for shared scan slots and stored jobs.
    #[arg(long, global = true, default_value = ".mica")]
    home: PathBuf,
    /// Maximum wait for a scan slot under this home (0..60000 ms).
    #[arg(long, global=true, default_value_t=5000, value_parser=clap::value_parser!(u64).range(0..=60000))]
    slot_wait_ms: u64,
    #[command(subcommand)]
    command: Command,
}
#[derive(Args)]
#[group(required = true, multiple = false)]
struct Script {
    /// Path to a Mica script.
    script: Option<PathBuf>,
    /// Pass Mica source as one argument (up to 4096 UTF-8 bytes). Arguments may be visible.
    #[arg(short = 'e', long)]
    code: Option<String>,
}

impl Script {
    fn compile(self) -> Result<plan::Local> {
        let code = match self.script {
            Some(path) => file(&path, plan::LIMIT)?,
            None => self.code.context("missing script")?,
        };
        plan::compile_local(&code)
    }
}

#[derive(Subcommand)]
enum Command {
    /// Type-check a Mica script and show its execution plan.
    Check(Script),
    /// Print a summary or selected rows from stdin. Manifests support summaries only.
    Run {
        #[command(flatten)]
        script: Script,
        /// Read 1-100 {id,input} jobs under HOME/inputs instead of stdin.
        #[arg(long)]
        manifest: Option<PathBuf>,
        /// Print only the top array for stdin. Omits the number of groups and query metadata.
        #[arg(long, conflicts_with = "manifest")]
        top_only: bool,
    },
    #[command(flatten)]
    Stored(Stored),
}

// Only these commands may create or update the job database.
#[derive(Subcommand)]
enum Stored {
    /// Create a private store and inputs directory. Does not overwrite existing jobs.
    Init,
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
fn read_manifest(path: &Path) -> Result<Vec<Job>> {
    Ok(serde_json::from_str(&file(path, 256 * 1024)?)?)
}

fn source(path: Option<PathBuf>) -> Result<String> {
    match path {
        Some(p) => file(&p, plan::LIMIT),
        None => Ok(plan::DEFAULT.to_owned()),
    }
}
fn run() -> Result<Option<Value>> {
    let cli = Cli::parse();
    let wait = std::time::Duration::from_millis(cli.slot_wait_ms);
    let command = match cli.command {
        Command::Stored(command) => command,
        Command::Check(script) => return Ok(Some(json!(script.compile()?))),
        Command::Run {
            script,
            manifest,
            top_only,
        } => {
            let plan = match script.compile()? {
                plan::Local::Report(plan) => plan,
                plan::Local::Rows(rows) => {
                    ensure!(
                        manifest.is_none() && !top_only,
                        "jsonl.select needs stdin without --top-only"
                    );
                    storage::prepare_dir(&cli.home, "home")?;
                    let output = {
                        let _grant = slots::acquire(&cli.home, 1, wait)?;
                        stream::select(&mut io::stdin().lock(), &rows)?
                    };
                    io::stdout().lock().write_all(&output)?;
                    return Ok(None);
                }
            };
            ensure!(
                !plan.wait,
                "run cannot wait for a reply. Use submit for scripts with await"
            );
            storage::prepare_dir(&cli.home, "home")?;
            let output = match manifest {
                Some(path) => store::run_manifest(&cli.home, wait, &plan, &read_manifest(&path)?)?,
                None => {
                    let _grant = slots::acquire(&cli.home, 1, wait)?;
                    stream::read_evidence(&mut io::stdin().lock(), &plan)?.summary
                }
            };
            // Project only after the full summary has passed validation and size limits.
            let output = if top_only {
                #[derive(serde::Deserialize)]
                struct Ranked<'a> {
                    #[serde(borrow)]
                    top: &'a serde_json::value::RawValue,
                }
                serde_json::from_str::<Ranked>(&output)?.top.get()
            } else {
                output.as_str()
            };
            println!("{output}");
            return Ok(None);
        }
    };
    let mut db = Store::init(&cli.home, wait)?;
    Ok(Some(match command {
        Stored::Init => json!({"home":db.home,"inputs":db.home.join("inputs")}),
        Stored::Submit {
            id,
            input,
            script,
            ttl_seconds,
        } => db.submit(Job { id, input }, &source(script)?, ttl_seconds)?,
        Stored::Batch {
            manifest,
            script,
            workers,
            ttl_seconds,
        } => {
            let jobs = read_manifest(&manifest)?;
            db.batch(jobs, &source(script)?, workers, ttl_seconds)?
        }
        Stored::Status => db.status()?,
        Stored::Quota {
            input_bytes,
            db_pages,
        } => db.quota(input_bytes, db_pages)?,
        Stored::PruneInput { input, apply } => db.prune(&input, apply.as_deref())?,
        Stored::Pending {
            after,
            limit,
            details,
        } => {
            println!("{}", db.pending_json(&after, limit, details)?);
            return Ok(None);
        }
        Stored::Show { id } => db.show(&id)?,
        Stored::Cancel { id, request } => db.settle(&id, &request, None)?,
        Stored::Resolve {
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
        Stored::Serve => {
            protocol::serve(&mut db, io::stdin().lock(), io::stdout().lock())?;
            return Ok(None);
        }
        Stored::Daemon => {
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
