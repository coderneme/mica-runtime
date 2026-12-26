//! A small single-use pipeline. Each instruction consumes the preceding
//! register. No raw row, file or cursor can be used after the effect.
use anyhow::{bail, ensure, Context, Result};
use serde::{Deserialize, Serialize};
use std::num::NonZeroU32;

pub const DEFAULT: &str = include_str!("../examples/triage.mica");
pub const LIMIT: usize = 4096;
const TEXT_LIMIT: usize = 128;
const MAX_TOP_K: usize = 20;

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
pub struct Condition<T> {
    pub field: String,
    pub value: T,
}

// One slot per type makes the plan independent of filter order.
#[derive(Debug, Default, Serialize, PartialEq, Eq)]
pub struct Predicates {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub at_least: Option<Condition<i64>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub equals: Option<Condition<String>>,
}

#[derive(Debug, Serialize, PartialEq, Eq)]
#[serde(untagged)]
pub enum Aggregate {
    Count {
        count_by: String,
        #[serde(skip_serializing_if = "Option::is_none")]
        only_key: Option<String>,
    },
    Sum {
        sum_by: String,
        value: String,
    },
}

impl Aggregate {
    // The group is always text. Only a sum selects an integer addend.
    pub fn fields(&self) -> (&str, Option<&str>) {
        match self {
            Self::Count { count_by, .. } => (count_by, None),
            Self::Sum { sum_by, value } => (sum_by, Some(value)),
        }
    }
}

#[derive(Debug, Serialize, PartialEq, Eq)]
pub struct Columns {
    #[serde(flatten)]
    pub aggregate: Aggregate,
    #[serde(flatten)]
    pub filters: Predicates,
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
pub struct Ranking {
    pub order: Order,
    #[serde(flatten)]
    pub filter: Filter,
}

#[derive(Debug, Serialize, PartialEq, Eq)]
#[serde(untagged)]
pub enum Query {
    Ci(Ranking),
    Records(Columns),
}

#[derive(Debug, Serialize, PartialEq, Eq)]
pub struct Plan {
    #[serde(flatten)]
    pub query: Query,
    pub limit: usize,
    pub wait: bool,
}

fn identifier(name: &str) -> bool {
    !name.is_empty()
        && name.len() <= 40
        && matches!(name.as_bytes()[0], b'a'..=b'z' | b'A'..=b'Z' | b'_')
        && name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
}

fn valid_name(name: &str) -> bool {
    identifier(name) && !matches!(name, "await" | "return" | "run" | "ci" | "llm" | "report")
}

pub fn valid_key(name: &str) -> bool {
    !name.trim().is_empty() && name.len() <= TEXT_LIMIT && !name.chars().any(char::is_control)
}

fn text_literal(literal: &str, line: usize) -> Result<String> {
    let value: String = serde_json::from_str(literal)
        .with_context(|| format!("line {line}: expected a JSON string"))?;
    ensure!(
        value.len() <= TEXT_LIMIT,
        "line {line}: text exceeds {TEXT_LIMIT} bytes"
    );
    Ok(value)
}

fn field<T>(
    text: &str,
    line: usize,
    slot: &str,
    other_type: Option<&Condition<T>>,
) -> Result<String> {
    if let Some(name) = text.strip_prefix('.').filter(|s| identifier(s)) {
        ensure!(
            other_type.is_none_or(|other| other.field != name),
            "line {line}: one field cannot be both text and integer"
        );
        return Ok(name.to_owned());
    }
    // Only suggest inserting a dot if that single edit makes a valid selector.
    if identifier(text) {
        bail!("line {line}, {slot} needs a leading dot");
    }
    bail!(
        "line {line}, {slot} must be .name (1-40 ASCII letters, digits or underscores, no leading digit)"
    )
}

fn call(expr: &str) -> Result<(&str, Vec<&str>)> {
    let (op, args) = expr
        .strip_suffix(')')
        .and_then(|s| s.split_once('('))
        .context("expected a tool call")?;
    // Text literals occupy the third argument and can contain commas.
    let op = op.trim();
    let parts = match op {
        "jsonl.equals" | "jsonl.count_value" => 3,
        // Keep a fifth argument visible so it cannot merge with the limit.
        _ => 5,
    };
    let args: Vec<_> = args.splitn(parts, ',').map(str::trim).collect();
    ensure!(args.iter().all(|s| !s.is_empty()), "empty argument");
    Ok((op, args))
}

// The only live value is the previous binding. Each transition consumes it.
// A summary can cross one wait. A stream cannot.
enum Stage<'a> {
    Start,
    Ci(&'a str, Filter),
    Records(&'a str, Predicates),
    Summary(&'a str, Query, usize, Option<&'a str>),
}

pub fn compile(source: &str) -> Result<Plan> {
    ensure!(source.len() <= LIMIT, "script exceeds 4096 bytes");
    let mut names = Vec::new();
    let mut stage = Stage::Start;
    let mut lines = source.lines().enumerate().filter_map(|(i, raw)| {
        let line = raw.trim();
        (!line.is_empty() && !line.starts_with('#')).then_some((i + 1, line))
    });
    while let Some((n, line)) = lines.next() {
        if let Some(ret) = line.strip_prefix("return ") {
            let Stage::Summary(summary, query, limit, answer) = stage else {
                bail!("line {n}: cannot return a live stream, group rows first");
            };
            let (op, args) = call(ret)?;
            let mut want = vec!["run", summary];
            want.extend(answer);
            ensure!(
                op == "report" && args == want,
                "line {n}: expected report({})",
                want.join(", ")
            );
            if let Some((next, _)) = lines.next() {
                bail!("line {next}: statement after return");
            }
            return Ok(Plan {
                query,
                limit,
                wait: answer.is_some(),
            });
        }
        let (dst, rhs) = line.split_once('=').context("expected name = call(...)")?;
        let dst = dst.trim();
        ensure!(
            valid_name(dst) && !names.contains(&dst),
            "line {n}: invalid or reused variable"
        );
        let (op, args) = call(rhs.trim())?;
        // Every ranking with an explicit limit puts it last. Match the arity first.
        let top_k = |k: &str| {
            k.parse::<usize>()
                .ok()
                .filter(|k| (1..=MAX_TOP_K).contains(k))
                .with_context(|| {
                    format!(
                        "line {n}, argument {} (limit) must be an integer from 1 to {MAX_TOP_K}",
                        args.len()
                    )
                })
        };
        stage = match (stage, op, args.as_slice()) {
            (Stage::Start, "jsonl.read", ["run"]) => Stage::Records(dst, Predicates::default()),
            (Stage::Records(src, mut filters), "jsonl.at_least", [input, col, value])
                if src == *input =>
            {
                ensure!(
                    filters.at_least.is_none(),
                    "line {n}: duplicate jsonl.at_least"
                );
                filters.at_least = Some(Condition {
                    field: field(col, n, "argument 2 (filter field)", filters.equals.as_ref())?,
                    value: value.parse().ok().with_context(|| {
                        format!(
                            "line {n}, argument 3 (lower bound) must be a signed 64-bit integer"
                        )
                    })?,
                });
                Stage::Records(dst, filters)
            }
            (Stage::Records(src, mut filters), "jsonl.equals", [input, col, literal])
                if src == *input =>
            {
                ensure!(filters.equals.is_none(), "line {n}: duplicate jsonl.equals");
                filters.equals = Some(Condition {
                    field: field(
                        col,
                        n,
                        "argument 2 (filter field)",
                        filters.at_least.as_ref(),
                    )?,
                    value: text_literal(literal, n)?,
                });
                Stage::Records(dst, filters)
            }
            (Stage::Records(src, filters), op, [input, col, rest @ ..]) if src == *input => {
                // First recognize the operation and arity, then validate its fields.
                let key = || field(col, n, "argument 2 (group key)", filters.at_least.as_ref());
                let (aggregate, limit) = match (op, rest) {
                    ("jsonl.count_by", [k]) => (
                        Aggregate::Count {
                            count_by: key()?,
                            only_key: None,
                        },
                        top_k(k)?,
                    ),
                    ("jsonl.count_value", [literal]) => {
                        let count_by = key()?;
                        let wanted = text_literal(literal, n)?;
                        ensure!(valid_key(&wanted), "line {n}: invalid group name");
                        (
                            Aggregate::Count {
                                count_by,
                                only_key: Some(wanted),
                            },
                            1,
                        )
                    }
                    ("jsonl.sum_by", [value, k]) => (
                        Aggregate::Sum {
                            sum_by: key()?,
                            value: field(
                                value,
                                n,
                                "argument 3 (value to sum)",
                                filters.equals.as_ref(),
                            )?,
                        },
                        top_k(k)?,
                    ),
                    _ => bail!("line {n}: unknown aggregation or wrong argument count"),
                };
                let (group, value) = aggregate.fields();
                ensure!(
                    Some(group) != value,
                    "line {n}: one field cannot be both text and integer"
                );
                let query = Query::Records(Columns { aggregate, filters });
                Stage::Summary(dst, query, limit, None)
            }
            (Stage::Start, "ci.read", ["run"]) => Stage::Ci(dst, Filter::default()),
            (Stage::Ci(src, mut filter), "ci.failed", [input])
                if src == *input && !filter.failed_only =>
            {
                filter.failed_only = true;
                Stage::Ci(dst, filter)
            }
            (Stage::Ci(src, mut filter), "ci.at_least_ms", [input, ms]) if src == *input => {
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
                Stage::Ci(dst, filter)
            }
            (Stage::Ci(src, filter), op, [input, rest @ ..])
                if src == *input && op.starts_with("ci.") =>
            {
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
                Stage::Summary(dst, Query::Ci(Ranking { filter, order }), limit, None)
            }
            (Stage::Summary(src, query, limit, None), "await llm.analyze", [input])
                if src == *input =>
            {
                Stage::Summary(src, query, limit, Some(dst))
            }
            _ => bail!("line {n}: unregistered operation, wrong type or consumed input"),
        };
        names.push(dst);
    }
    bail!("missing return report(...)")
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn text_literals() {
        let script = include_str!("../examples/skipped.mica");
        let literal = |s: &str| script.replace(r#""skipped""#, s);
        let src = literal(r#""\u8df3\u8fc7, \"(a)\" = #""#);
        let p = compile(&src).unwrap();
        assert_eq!(
            serde_json::to_value(p).unwrap(),
            serde_json::json!({
                "equals":{"field":"status","value":"跳过, \"(a)\" = #"},
                "count_by":"signature","limit":5,"wait":false
            })
        );
        let text = |s: &str| literal(&serde_json::to_string(s).unwrap());
        assert!(compile(&text("")).is_ok());
        assert!(compile(&text(&"文".repeat(42))).is_ok());
        assert!(compile(&text(&"文".repeat(43))).is_err());
        assert!(compile(&text(&"x".repeat(TEXT_LIMIT))).is_ok());
        for bad in [
            "0",
            "null",
            "skipped",
            r#""a", "b""#,
            r#""unterminated"#,
            r#""\q""#,
        ] {
            assert!(compile(&literal(bad)).is_err(), "{bad}");
        }
        for bad in [
            script.replace(".status", ".test.status"),
            script.replace(
                "tests = jsonl.count_by(skipped",
                "r = jsonl.at_least(skipped, .status, 1)\ntests = jsonl.count_by(r",
            ),
            script.replace(
                "tests = jsonl.count_by(skipped",
                "r = jsonl.equals(skipped, .status, \"a\")\ntests = jsonl.count_by(r",
            ),
            script.replace("5)", "5, 1)"),
            script.replace("report(run, tests)", "report(run, tests, tests, tests)"),
        ] {
            assert!(compile(&bad).is_err(), "{bad}");
        }
    }

    #[test]
    fn combined_filters() {
        let src = include_str!("../examples/slow-checks.mica");
        let reverse = src.replace(
            "checks = jsonl.equals(rows, .stage, \"check\")\nslow = jsonl.at_least(checks, .duration_ms, 50)",
            "long = jsonl.at_least(rows, .duration_ms, 50)\nslow = jsonl.equals(long, .stage, \"check\")",
        );
        let plan = compile(src).unwrap();
        assert_ne!(src, reverse);
        assert_eq!(compile(&reverse).unwrap(), plan);
        assert_eq!(
            serde_json::to_value(&plan).unwrap(),
            serde_json::json!({
                "count_by":"tool","limit":5,"wait":false,
                "at_least":{"field":"duration_ms","value":50},
                "equals":{"field":"stage","value":"check"}
            })
        );

        for conflict in [
            src.replace(".stage", ".duration_ms"),
            reverse.replace(".duration_ms", ".stage"),
            src.replace(".tool", ".duration_ms"),
            src.replace("count_by(slow, .tool", "sum_by(slow, .tool, .stage"),
        ] {
            let err = compile(&conflict).unwrap_err();
            assert!(err.to_string().contains("both text and integer"), "{err}");
        }
        for (op, args) in [("equals", ".tool, \"test\""), ("at_least", ".units, 1")] {
            let third = src.replace(
                "tools = jsonl.count_by(slow",
                &format!("more = jsonl.{op}(slow, {args})\ntools = jsonl.count_by(more"),
            );
            assert_eq!(
                compile(&third).unwrap_err().to_string(),
                format!("line 4: duplicate jsonl.{op}")
            );
        }
        assert!(compile(&src.replace("count_by(slow", "count_by(checks")).is_err());
    }

    #[test]
    fn count_value_is_one_group() {
        let src = include_str!("../examples/publish.mica");
        let plan = compile(src).unwrap();
        assert_eq!(
            serde_json::to_value(plan).unwrap(),
            serde_json::json!({
                "count_by":"signature","equals":{"field":"status","value":"skipped"},
                "only_key":"publish","limit":1,"wait":false
            })
        );
        let literal = |s: &str| src.replace(r#""publish""#, s);
        assert!(compile(&literal(r#""a, \"b\"""#)).is_ok());
        for bad in [
            "7",
            "null",
            "publish",
            r#""""#,
            r#"" ""#,
            r#""a\nb""#,
            r#""a", "b""#,
        ] {
            assert!(compile(&literal(bad)).is_err(), "{bad}");
        }
        assert!(compile(&literal(&format!("\"{}\"", "x".repeat(TEXT_LIMIT + 1)))).is_err());
        assert!(compile(&src.replace("count_value(skipped", "count_value(rows")).is_err());
        let mixed = src.replace(
            r#"jsonl.equals(rows, .status, "skipped")"#,
            "jsonl.at_least(rows, .signature, 1)",
        );
        assert!(compile(&mixed).is_err());
    }

    #[test]
    fn field_locations() {
        let script = include_str!("../examples/size.mica");
        let original = compile(script).unwrap();
        for (args, slot) in [
            ("extension, .bytes", "argument 2 (group key)"),
            (".extension, bytes", "argument 3 (value to sum)"),
            ("extension, bytes", "argument 2 (group key)"),
        ] {
            let typo = script.replace(".extension, .bytes", args);
            assert_eq!(
                compile(&typo).unwrap_err().to_string(),
                format!("line 3, {slot} needs a leading dot")
            );
            let repaired = typo.replace(args, ".extension, .bytes");
            assert_eq!(compile(&repaired).unwrap(), original);
        }

        // Count physical lines, including comments and blanks.
        let pipeline = |op| format!("# report\r\n\r\nr = jsonl.read(run)\r\n  x = jsonl.{op}");
        for (op, role) in [
            ("at_least(r, units, 1)", "filter field"),
            (r#"equals(r, tool, "format, lint")"#, "filter field"),
            ("count_by(r, tool, 3)", "group key"),
            (r#"count_value(r, tool, "format, lint")"#, "group key"),
        ] {
            assert_eq!(
                compile(&pipeline(op)).unwrap_err().to_string(),
                format!("line 4, argument 2 ({role}) needs a leading dot")
            );
        }
        for op in [
            "total_by(r, category, 1)",
            "sum_by(r, category, .units)",
            "sum_by(r, category, .units, 2, 3)",
        ] {
            assert_eq!(
                compile(&pipeline(op)).unwrap_err().to_string(),
                "line 4: unknown aggregation or wrong argument count"
            );
        }
    }

    #[test]
    fn numeric_arguments() {
        for (script, original, line, arg) in [
            (DEFAULT, ", 5)", 4, 2),
            (include_str!("../examples/files.mica"), ", 3)", 3, 3),
            (include_str!("../examples/size.mica"), ", 3)", 3, 4),
        ] {
            let limit = |value: &str| compile(&script.replace(original, &format!(", {value})")));
            assert_eq!(limit("1").unwrap().limit, 1);
            assert_eq!(limit("20").unwrap().limit, 20);
            for bad in ["-2", "0", "21", "1.5"] {
                assert_eq!(
                    limit(bad).unwrap_err().to_string(),
                    format!("line {line}, argument {arg} (limit) must be an integer from 1 to 20")
                );
            }
        }

        let script = include_str!("../examples/size.mica");
        let bound = |value: &str| compile(&script.replace("1024", value));
        for valid in ["-2", &i64::MIN.to_string(), &i64::MAX.to_string()] {
            assert!(bound(valid).is_ok());
        }
        for bad in ["1.5", "9223372036854775808"] {
            assert_eq!(
                bound(bad).unwrap_err().to_string(),
                "line 2, argument 3 (lower bound) must be a signed 64-bit integer"
            );
        }
    }

    #[test]
    fn field_spelling() {
        let shape = |name: &str| {
            format!(
                "r = jsonl.read(run)\ns = jsonl.sum_by(r, .kind, {name}, 1)\nreturn report(run, s)"
            )
        };
        let max = "_".repeat(40);
        assert!(compile(&shape(&format!(".{max}"))).is_ok());
        for bad in [
            ".",
            ".1st",
            ".data.units",
            "data.units",
            ".用量",
            &format!(".{max}x"),
        ] {
            assert_eq!(
                compile(&shape(bad)).unwrap_err().to_string(),
                "line 2, argument 3 (value to sum) must be .name (1-40 ASCII letters, digits or underscores, no leading digit)"
            );
        }
    }

    #[test]
    fn sum_columns_have_types() {
        let script = include_str!("../examples/size.mica");
        let plan = compile(script).unwrap();
        assert_eq!(
            serde_json::to_value(plan).unwrap(),
            serde_json::json!({
                "sum_by":"extension", "value":"bytes", "at_least":{"field":"bytes","value":1024},
                "limit":3, "wait":false
            })
        );
        let change = |args: &str| script.replace(".extension, .bytes, 3", args);
        for bad in [
            change(".extension, .extension, 3"),
            change(".bytes, .other, 3"),
            change(".extension, .bytes"),
            change(".extension, .bytes, 1, 2"),
            change(".extension, bytes, 1"),
            script.replace(
                "at_least(rows, .bytes, 1024)",
                r#"equals(rows, .bytes, "a")"#,
            ),
        ] {
            assert!(compile(&bad).is_err(), "{bad}");
        }
        assert!(compile(&script.replace(
            "at_least(rows, .bytes, 1024)",
            r#"equals(rows, .extension, "js")"#
        ))
        .is_ok());
    }

    #[test]
    fn columns_have_types() {
        let src = include_str!("../examples/files.mica");
        let plan = compile(src).unwrap();
        assert_eq!(
            serde_json::to_value(plan).unwrap(),
            serde_json::json!({
                "count_by":"extension","at_least":{"field":"bytes","value":1024},
                "limit":3,"wait":false
            })
        );
        for bad in [
            src.replace(".bytes", ".extension"),
            src.replace(".bytes", ".info.bytes"),
            src.replace(".bytes", "bytes"),
            src.replace("large, .extension", "rows, .extension"),
            src.replace("jsonl.read", "ci.read"),
            src.replace("jsonl.count_by(large, .extension, 3)", "ci.top(large, 3)"),
            src.replace(
                "counts =",
                "more = jsonl.at_least(large, .bytes, 1)\ncounts =",
            ),
            src.replace(
                "return report",
                "answer = await llm.analyze(large)\nreturn report",
            ),
        ] {
            assert!(compile(&bad).is_err(), "{bad}");
        }
    }
    #[test]
    fn pipelines() {
        assert!(compile(DEFAULT).unwrap().wait);
        let p = compile(include_str!("../examples/summary.mica")).unwrap();
        assert!(
            !p.wait
                && matches!(p.query, Query::Ci(Ranking{filter,order:Order::Duration}) if filter.failed_only)
        );
        let rates = include_str!("../examples/rate.mica");
        let p = compile(rates).unwrap();
        assert!(!p.wait);
        assert_eq!(
            p.query,
            Query::Ci(Ranking {
                filter: Filter::default(),
                order: Order::FailureRate
            })
        );
        assert!(compile(&rates.replace("rows, 2", "rows, 21")).is_err());
        let err = compile(&DEFAULT.replace("ci.top", "ci.by_failure_rate")).unwrap_err();
        assert!(err.to_string().contains("ci.read"));
    }
    #[test]
    fn leaders_consume_one_stream() {
        let src = include_str!("../examples/leaders.mica");
        let plan = compile(src).unwrap();
        assert!(
            matches!(plan.query, Query::Ci(Ranking{filter,order:Order::CountAndDuration}) if filter.failed_only)
        );
        assert_eq!(plan.limit, 2);
        assert!(plan.wait);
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
        assert_eq!(
            plan.query,
            Query::Ci(Ranking {
                filter: Filter::default(),
                order: Order::FailureStreak
            })
        );
        assert_eq!((plan.limit, plan.wait), (5, true));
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
