//! A small single-use pipeline. Each instruction consumes the preceding
//! register. No raw row, file or cursor can be used after the effect.
use anyhow::{bail, ensure, Context, Result};
use serde::{Deserialize, Serialize};
use std::num::NonZeroU32;

pub const DEFAULT: &str = include_str!("../examples/triage.mica");
pub const LIMIT: usize = 4096;

#[derive(Debug, Serialize, Deserialize, PartialEq, Eq, Clone, Copy)]
#[serde(rename_all = "snake_case")]
pub enum Order {
    Count,
    CountAndDuration,
    Duration,
    MaxDuration,
    FailureRate,
    FailureStreak,
}

impl Order {
    pub fn needs_all_attempts(self) -> bool {
        matches!(self, Self::FailureRate | Self::FailureStreak)
    }
}

// A stream's filters travel with its summary, including after a restart.
#[derive(Debug, Default, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
pub struct Filter {
    pub failed_only: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub min_duration_ms: Option<NonZeroU32>,
}

#[derive(Debug, Serialize, PartialEq, Eq)]
pub struct Plan {
    #[serde(flatten)]
    pub filter: Filter,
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

fn top_k(k: &str) -> Result<usize> {
    let limit = k.parse().context("top K must be an integer")?;
    ensure!((1..=20).contains(&limit), "top K must be 1..20");
    Ok(limit)
}

pub fn compile(source: &str) -> Result<Plan> {
    ensure!(source.len() <= LIMIT, "script exceeds 4096 bytes");
    let mut names = Vec::new();
    let mut stream = None;
    let mut stats = None;
    let mut answer = None;
    let mut plan = None;
    let mut filter = Filter::default();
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
        match (op, args.as_slice()) {
            ("ci.read", ["run"]) if names.is_empty() => stream = Some(dst),
            ("ci.failed", [input]) if !filter.failed_only && stream == Some(*input) => {
                filter.failed_only = true;
                stream = Some(dst);
            }
            ("ci.at_least_ms", [input, ms]) if stream == Some(*input) => {
                ensure!(
                    filter.min_duration_ms.is_none(),
                    "line {n}: duplicate ci.at_least_ms"
                );
                filter.min_duration_ms = Some(ms.parse().with_context(|| {
                    format!(
                        "line {n}: ci.at_least_ms needs an integer from 1 to {}",
                        u32::MAX
                    )
                })?);
                stream = Some(dst);
            }
            (op, [input, rest @ ..]) if stream == Some(*input) && op.starts_with("ci.") => {
                let (order, limit) = match (op, rest) {
                    ("ci.leaders", []) => (Order::CountAndDuration, 2),
                    ("ci.leaders", _) => bail!("line {n}: expected ci.leaders(stream)"),
                    ("ci.top", [k]) => (Order::Count, top_k(k)?),
                    ("ci.by_time", [k]) => (Order::Duration, top_k(k)?),
                    ("ci.by_max_time", [k]) => (Order::MaxDuration, top_k(k)?),
                    ("ci.by_failure_rate", [k]) => (Order::FailureRate, top_k(k)?),
                    ("ci.failure_streaks", [k]) => (Order::FailureStreak, top_k(k)?),
                    _ => bail!("line {n}: unknown aggregation or wrong argument count"),
                };
                ensure!(
                    !order.needs_all_attempts() || filter == Filter::default(),
                    "line {n}: {op} needs all attempts, use the stream from ci.read"
                );
                plan = Some(Plan {
                    filter,
                    order,
                    limit,
                    wait: false,
                });
                stream = None;
                stats = Some(dst);
            }
            ("await llm.analyze", [input]) => {
                ensure!(
                    answer.is_none() && stats == Some(*input),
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
        assert!(p.filter.failed_only && !p.wait && p.order == Order::Duration);
        let rates = include_str!("../examples/rate.mica");
        let p = compile(rates).unwrap();
        assert_eq!(p.filter, Filter::default());
        assert!(!p.wait && p.order == Order::FailureRate);
        assert!(compile(&rates.replace("rows, 2", "rows, 21")).is_err());
        let err = compile(&DEFAULT.replace("ci.top", "ci.by_failure_rate")).unwrap_err();
        assert!(err.to_string().contains("ci.read"));
    }
    #[test]
    fn leaders_consume_one_stream() {
        let src = include_str!("../examples/leaders.mica");
        let plan = compile(src).unwrap();
        assert_eq!(plan.order, Order::CountAndDuration);
        assert_eq!(plan.limit, 2);
        assert!(plan.wait && plan.filter.failed_only);
        for expr in ["ci.leaders(rows)", "ci.leaders(failed, 2)", "ci.leaders()"] {
            assert!(compile(&src.replace("ci.leaders(failed)", expr)).is_err());
        }
        let repeated = src.replace("decision =", "other = ci.leaders(failed)\ndecision =");
        assert!(compile(&repeated).is_err());
        assert!(compile(&src.replace("analyze(evidence)", "analyze(failed)")).is_err());
    }

    #[test]
    fn streaks_need_all_attempts() {
        let src = include_str!("../examples/streaks.mica");
        let plan = compile(src).unwrap();
        assert_eq!(plan.filter, Filter::default());
        assert_eq!(
            (plan.order, plan.limit, plan.wait),
            (Order::FailureStreak, 5, true)
        );
        for filter in ["ci.failed(rows)", "ci.at_least_ms(rows, 1)"] {
            let filtered = src.replace(
                "open_failures = ci.failure_streaks(rows, 5)",
                &format!("subset = {filter}\nopen_failures = ci.failure_streaks(subset, 5)"),
            );
            assert!(compile(&filtered)
                .unwrap_err()
                .to_string()
                .contains("ci.read"));
        }
        for args in ["rows", "rows, 0", "rows, 21"] {
            assert!(compile(&src.replace("rows, 5", args)).is_err());
        }
    }

    #[test]
    fn duration_filter() {
        let script = include_str!("../examples/latency.mica");
        let expected = compile(script).unwrap();
        let mut baseline = serde_json::to_value(compile(DEFAULT).unwrap()).unwrap();
        assert!(baseline.get("min_duration_ms").is_none());
        baseline["min_duration_ms"] = 80.into();
        assert_eq!(serde_json::to_value(&expected).unwrap(), baseline);
        let reversed = script.replace(
            "failed = ci.failed(rows)\nslow = ci.at_least_ms(failed, 80)",
            "long = ci.at_least_ms(rows, 80)\nslow = ci.failed(long)",
        );
        assert_eq!(compile(&reversed).unwrap(), expected);
        for value in ["0", "-1", "1.5", "4294967296", "rows"] {
            assert!(compile(&script.replace("80", value)).is_err());
        }
        let twice = script.replace("ci.failed(rows)", "ci.at_least_ms(rows, 50)");
        assert!(compile(&twice).is_err());
        let rates = script
            .replace("failed = ci.failed(rows)\n", "")
            .replace("(failed, 80)", "(rows, 80)")
            .replace("ci.top", "ci.by_failure_rate");
        assert!(compile(&rates).unwrap_err().to_string().contains("ci.read"));
    }
    #[test]
    fn rejects_unsafe_or_malformed_plans() {
        for src in [
            DEFAULT.replace("analyze(evidence)", "analyze(rows)"),
            DEFAULT.replace("ci.read", "os.system"),
            DEFAULT.replace("5)", "99)"),
            DEFAULT.replace("top(failed", "top(rows"),
            DEFAULT.replace("ci.top(failed, 5)", "ci.by_max_time(failed, 0)"),
            DEFAULT.replace("ci.top(failed, 5)", "ci.by_max_time(rows, 5)"),
            DEFAULT.replace("ci.top(failed, 5)", "ci.unknown(failed, 5)"),
            DEFAULT.replace("decision =", "rows ="),
            DEFAULT.replace("decision)", "rows)"),
            format!("{DEFAULT}extra = ci.read(run)"),
            "x".repeat(LIMIT + 1),
        ] {
            assert!(compile(&src).is_err(), "{src}");
        }
    }
}
