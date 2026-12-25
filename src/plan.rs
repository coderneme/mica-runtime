//! A small single-use pipeline. Each instruction consumes the preceding
//! register. No raw row, file or cursor can be used after the effect.
use anyhow::{bail, ensure, Context, Result};
use serde::{Deserialize, Serialize};

pub const DEFAULT: &str = include_str!("../examples/triage.mica");
pub const LIMIT: usize = 4096;

#[derive(Debug, Serialize, Deserialize, PartialEq, Eq, Clone, Copy)]
#[serde(rename_all = "snake_case")]
pub enum Order {
    Count,
    Duration,
}

#[derive(Debug, Serialize, PartialEq, Eq)]
pub struct Plan {
    pub failed_only: bool,
    pub order: Order,
    pub limit: usize,
    pub wait: bool,
}

fn valid_name(name: &str) -> bool {
    !name.is_empty()
        && name.len() <= 40
        && matches!(name.as_bytes()[0], b'a'..=b'z' | b'A'..=b'Z' | b'_')
        && name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
        && !matches!(name, "await" | "return" | "run" | "ci" | "llm" | "report")
}

fn call(expr: &str) -> Result<(&str, Vec<&str>)> {
    let (op, args) = expr
        .strip_suffix(')')
        .and_then(|s| s.split_once('('))
        .context("expected a tool call")?;
    let args: Vec<_> = args.split(',').map(str::trim).collect();
    ensure!(args.iter().all(|s| !s.is_empty()), "empty argument");
    Ok((op.trim(), args))
}

pub fn compile(source: &str) -> Result<Plan> {
    ensure!(source.len() <= LIMIT, "script exceeds 4096 bytes");
    let mut names = Vec::new();
    let mut stream = None;
    let mut stats = None;
    let mut answer = None;
    let mut plan = None;
    let mut failed_only = false;
    let mut returned = false;
    for (idx, raw) in source.lines().enumerate() {
        let line = raw.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        let n = idx + 1;
        ensure!(!returned, "line {n}: statement after return");
        if let Some(ret) = line.strip_prefix("return ") {
            let (op, args) = call(ret)?;
            let mut want = vec![
                "run",
                stats.context("cannot return a live Stream, group rows first")?,
            ];
            if let Some(label) = answer {
                want.push(label)
            }
            ensure!(
                op == "report" && args == want,
                "line {n}: expected report({})",
                want.join(", ")
            );
            returned = true;
            continue;
        }
        let (dst, rhs) = line.split_once('=').context("expected name = call(...)")?;
        let dst = dst.trim();
        ensure!(
            valid_name(dst) && !names.contains(&dst),
            "line {n}: invalid or reused variable"
        );
        let (op, args) = call(rhs.trim())?;
        match op {
            "ci.read" if names.is_empty() && args == ["run"] => stream = Some(dst),
            "ci.failed" if !failed_only && args.len() == 1 && stream == Some(args[0]) => {
                failed_only = true;
                stream = Some(dst);
            }
            "ci.top" | "ci.by_time" if args.len() == 2 && stream == Some(args[0]) => {
                let limit: usize = args[1].parse().context("top K must be an integer")?;
                ensure!((1..=20).contains(&limit), "top K must be 1..20");
                plan = Some(Plan {
                    failed_only,
                    order: if op == "ci.top" {
                        Order::Count
                    } else {
                        Order::Duration
                    },
                    limit,
                    wait: false,
                });
                stream = None;
                stats = Some(dst);
            }
            "await llm.analyze" => {
                ensure!(
                    answer.is_none() && args.len() == 1 && stats == Some(args[0]),
                    "line {n}: await expects Summary, not a live Stream or repeated call"
                );
                plan.as_mut().context("missing summary")?.wait = true;
                answer = Some(dst);
            }
            _ => bail!("line {n}: unregistered operation, wrong type or consumed input"),
        }
        names.push(dst);
    }
    ensure!(returned, "missing return report(...)");
    plan.context("expected a bounded summary")
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn pipelines() {
        assert!(compile(DEFAULT).unwrap().wait);
        let p = compile(include_str!("../examples/summary.mica")).unwrap();
        assert!(p.failed_only && !p.wait && p.order == Order::Duration);
    }
    #[test]
    fn rejects_unsafe_or_malformed_plans() {
        for src in [
            DEFAULT.replace("analyze(evidence)", "analyze(rows)"),
            DEFAULT.replace("ci.read", "os.system"),
            DEFAULT.replace("5)", "99)"),
            DEFAULT.replace("top(failed", "top(rows"),
            DEFAULT.replace("decision =", "rows ="),
            DEFAULT.replace("decision)", "rows)"),
            format!("{DEFAULT}extra = ci.read(run)"),
            "x".repeat(LIMIT + 1),
        ] {
            assert!(compile(&src).is_err(), "{src}");
        }
    }
}
