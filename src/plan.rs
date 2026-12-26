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

// Store conditions by field name, regardless of the order of the calls.
// Preserve the original wire format for every previously accepted script.
fn conditions<T: Serialize, S: serde::Serializer>(
    items: &[Condition<T>],
    serializer: S,
) -> Result<S::Ok, S::Error> {
    match items {
        [one] => one.serialize(serializer),
        many => many.serialize(serializer),
    }
}

#[derive(Debug, Default, Serialize, PartialEq, Eq)]
pub struct Predicates {
    #[serde(skip_serializing_if = "Vec::is_empty", serialize_with = "conditions")]
    pub at_least: Vec<Condition<i64>>,
    #[serde(skip_serializing_if = "Vec::is_empty", serialize_with = "conditions")]
    pub equals: Vec<Condition<String>>,
}

fn add<T>(items: &mut Vec<Condition<T>>, test: Condition<T>, op: &str, n: usize) -> Result<()> {
    match items.binary_search_by(|c| c.field.cmp(&test.field)) {
        Ok(_) => bail!("line {n}: duplicate {op} on .{}", test.field),
        Err(index) => items.insert(index, test),
    }
    Ok(())
}

#[derive(Debug, Serialize, PartialEq, Eq)]
#[serde(untagged)]
pub enum Aggregate {
    Count { count_by: String },
    Sum { sum_by: String, value: String },
}

impl Aggregate {
    // The group is always text. Only a sum selects an integer addend.
    pub fn fields(&self) -> (&str, Option<&str>) {
        match self {
            Self::Count { count_by } => (count_by, None),
            Self::Sum { sum_by, value } => (sum_by, Some(value)),
        }
    }
}

#[derive(Debug, Serialize, PartialEq, Eq)]
pub struct Columns {
    #[serde(flatten)]
    pub aggregate: Aggregate,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub only_key: Option<String>,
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

// Only reports can enter storage or wait for a reply.
#[derive(Debug, Serialize)]
#[serde(untagged)]
pub enum Local {
    Report(Plan),
    Rows(Selection),
}

/// The two kinds of top-level JSONL fields a script can use.
#[derive(Debug, Serialize, Clone, Copy, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum Kind {
    Text,
    Int,
}

#[derive(Debug, Serialize)]
pub struct Selected {
    pub field: String,
    pub kind: Kind,
}

#[derive(Debug, Serialize)]
pub struct Selection {
    pub select: Vec<Selected>,
    #[serde(flatten)]
    pub filters: Predicates,
}

impl Selection {
    fn parse(args: &[&str], filters: Predicates, n: usize, lookup: Lookup<'_>) -> Result<Self> {
        let fields = Fields {
            filters: &filters,
            line: n,
            lookup,
        };
        let mut select: Vec<Selected> = Vec::new();
        for (i, arg) in args.iter().enumerate() {
            let position = i + 1;
            let (name, kind) = arg.split_once(':').unwrap_or((arg, ""));
            let name = name.trim();
            let kind = match kind.trim() {
                "text" => Kind::Text,
                "int" => Kind::Int,
                _ => bail!("line {n}, argument {position}: expected .name: text or .name: int"),
            };
            let field = fields.get(name, position, "selected field", kind)?;
            ensure!(
                !select.iter().any(|item| item.field == field),
                "line {n}: duplicate selected field .{field}"
            );
            select.push(Selected { field, kind });
        }
        Ok(Self { select, filters })
    }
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

/// A script selector that disagrees with the host's declared fields.
/// Positions start at one. The name excludes the leading dot.
#[derive(Debug, PartialEq, Eq)]
pub struct FieldError {
    pub line: usize,
    pub argument: usize,
    pub name: String,
    pub requested: Kind,
    pub declared: Option<Kind>,
}

impl std::fmt::Display for FieldError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        let kind = |k| match k {
            Kind::Int => "int",
            Kind::Text => "text",
        };
        write!(f, "line {}, argument {}: ", self.line, self.argument)?;
        match self.declared {
            None => write!(f, "unknown field .{}", self.name),
            Some(actual) => write!(
                f,
                ".{} is {}, used as {}",
                self.name,
                kind(actual),
                kind(self.requested)
            ),
        }
    }
}

impl std::error::Error for FieldError {}

// A host lookup is used only while parsing. It never becomes part of a plan.
pub(super) type Lookup<'a> = Option<&'a dyn Fn(&str) -> Option<Kind>>;

struct Fields<'a> {
    line: usize,
    filters: &'a Predicates,
    lookup: Lookup<'a>,
}

impl Fields<'_> {
    fn get(&self, text: &str, position: usize, role: &str, kind: Kind) -> Result<String> {
        let line = self.line;
        if let Some(name) = text.strip_prefix('.').filter(|s| identifier(s)) {
            let conflict = match kind {
                Kind::Text => self.filters.at_least.iter().any(|c| c.field == name),
                Kind::Int => self.filters.equals.iter().any(|c| c.field == name),
            };
            ensure!(
                !conflict,
                "line {line}: one field cannot be both text and integer"
            );
            if let Some(lookup) = self.lookup {
                let declared = lookup(name);
                if declared != Some(kind) {
                    return Err(FieldError {
                        line,
                        argument: position,
                        name: name.to_owned(),
                        requested: kind,
                        declared,
                    }
                    .into());
                }
            }
            return Ok(name.to_owned());
        }
        // Only suggest inserting a dot if that single edit makes a valid selector.
        if identifier(text) {
            bail!("line {line}, argument {position} ({role}) needs a leading dot");
        }
        bail!(
            "line {line}, argument {position} ({role}) must be .name (1-40 ASCII letters, digits or underscores, no leading digit)"
        )
    }
}

fn call(expr: &str, first_field: usize) -> Result<(&str, Vec<&str>)> {
    let (op, args) = expr
        .strip_suffix(')')
        .and_then(|s| s.split_once('('))
        .context("expected a tool call")?;
    // Keep the final JSON string intact, including any commas.
    let op = op.trim();
    let parts = match op {
        "jsonl.equals" | "jsonl.count_value" => first_field + 1,
        "jsonl.sum_value" => first_field + 2,
        "jsonl.select" => usize::MAX,
        // Keep a fifth argument visible so it cannot merge with the limit.
        _ => 5,
    };
    let args: Vec<_> = args.splitn(parts, ',').map(str::trim).collect();
    ensure!(args.iter().all(|s| !s.is_empty()), "empty argument");
    Ok((op, args))
}

fn top_k(k: &str, n: usize, position: usize) -> Result<usize> {
    k.parse::<usize>()
        .ok()
        .filter(|k| (1..=MAX_TOP_K).contains(k))
        .with_context(|| {
            format!(
                "line {n}, argument {position} (limit) must be an integer from 1 to {MAX_TOP_K}"
            )
        })
}

impl Predicates {
    // Both forms supply just the operands after the stream. Count positions in the source.
    fn step(
        &mut self,
        op: &str,
        args: &[&str],
        n: usize,
        first: usize,
        lookup: Lookup<'_>,
    ) -> Result<Option<(Columns, usize)>> {
        let fields = Fields {
            filters: self,
            line: n,
            lookup,
        };
        let second = first + 1;
        let key = |col| fields.get(col, first, "group key", Kind::Text);
        let (aggregate, last, position) = match (op, args) {
            ("jsonl.at_least", [col, value]) => {
                let field = fields.get(col, first, "filter field", Kind::Int)?;
                let value = value.parse().ok().with_context(|| {
                    format!(
                        "line {n}, argument {second} (lower bound) must be a signed 64-bit integer"
                    )
                })?;
                add(&mut self.at_least, Condition { field, value }, op, n)?;
                return Ok(None);
            }
            ("jsonl.equals", [col, literal]) => {
                let field = fields.get(col, first, "filter field", Kind::Text)?;
                let value = text_literal(literal, n)?;
                add(&mut self.equals, Condition { field, value }, op, n)?;
                return Ok(None);
            }
            ("jsonl.count_by" | "jsonl.count_value", [col, last]) => (
                Aggregate::Count {
                    count_by: key(col)?,
                },
                *last,
                second,
            ),
            ("jsonl.sum_by" | "jsonl.sum_value", [col, value, last]) => (
                Aggregate::Sum {
                    sum_by: key(col)?,
                    value: fields.get(value, second, "value to sum", Kind::Int)?,
                },
                *last,
                second + 1,
            ),
            _ => bail!("line {n}: unknown aggregation or wrong argument count"),
        };
        let (only_key, limit) = match op {
            "jsonl.count_value" | "jsonl.sum_value" => {
                let wanted = text_literal(last, n)?;
                ensure!(valid_key(&wanted), "line {n}: invalid group name");
                (Some(wanted), 1)
            }
            _ => (None, top_k(last, n, position)?),
        };
        let (group, value) = aggregate.fields();
        ensure!(
            Some(group) != value,
            "line {n}: one field cannot be both text and integer"
        );
        let columns = Columns {
            aggregate,
            only_key,
            filters: std::mem::take(self),
        };
        Ok(Some((columns, limit)))
    }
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
    match compile_local(source)? {
        Local::Report(plan) => Ok(plan),
        Local::Rows(_) => bail!("jsonl.select needs run with stdin"),
    }
}

pub fn compile_local(source: &str) -> Result<Local> {
    parse(source, None)
}

pub(super) fn parse(source: &str, lookup: Lookup<'_>) -> Result<Local> {
    ensure!(source.len() <= LIMIT, "script exceeds 4096 bytes");
    let mut lines = source
        .lines()
        .enumerate()
        .filter_map(|(i, raw)| {
            let line = raw.trim();
            (!line.is_empty() && !line.starts_with('#')).then_some((i + 1, line))
        })
        .peekable();
    // No valid binding starts with "jsonl.". A bare query consumes the input
    // directly and ends at a single aggregation or projection.
    if lines
        .peek()
        .is_some_and(|(_, line)| line.starts_with("jsonl."))
    {
        let first = 1;
        let mut filters = Predicates::default();
        while let Some((n, line)) = lines.next() {
            let (op, args) = call(line, first).with_context(|| format!("line {n}"))?;
            if op == "jsonl.select" {
                let rows = Selection::parse(&args, filters, n, lookup)?;
                if let Some((next, _)) = lines.next() {
                    bail!("line {next}: statement after jsonl.select");
                }
                return Ok(Local::Rows(rows));
            }
            if let Some((columns, limit)) = filters.step(op, &args, n, first, lookup)? {
                if let Some((next, _)) = lines.next() {
                    bail!("line {next}: statement after aggregation");
                }
                return Ok(Local::Report(Plan {
                    query: Query::Records(columns),
                    limit,
                    wait: false,
                }));
            }
        }
        bail!("missing jsonl.count_by, jsonl.count_value, jsonl.sum_by, jsonl.sum_value or jsonl.select");
    }
    let first = 2; // Argument 1 is the named stream.
    let mut names = Vec::new();
    let mut stage = Stage::Start;
    while let Some((n, line)) = lines.next() {
        if let Some(ret) = line.strip_prefix("return ") {
            let Stage::Summary(summary, query, limit, answer) = stage else {
                bail!("line {n}: cannot return a live stream, group rows first");
            };
            let (op, args) = call(ret, first)?;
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
            return Ok(Local::Report(Plan {
                query,
                limit,
                wait: answer.is_some(),
            }));
        }
        let (dst, rhs) = line.split_once('=').context("expected name = call(...)")?;
        let dst = dst.trim();
        ensure!(
            valid_name(dst) && !names.contains(&dst),
            "line {n}: invalid or reused variable"
        );
        let (op, args) = call(rhs.trim(), first)?;
        stage = match (stage, op, args.as_slice()) {
            (Stage::Start, "jsonl.read", ["run"]) => Stage::Records(dst, Predicates::default()),
            (Stage::Records(src, mut filters), op, [input, operands @ ..])
                if src == *input && !operands.is_empty() =>
            {
                match filters.step(op, operands, n, first, lookup)? {
                    None => Stage::Records(dst, filters),
                    Some((columns, limit)) => {
                        Stage::Summary(dst, Query::Records(columns), limit, None)
                    }
                }
            }
            (Stage::Start, "ci.read", ["run"]) => {
                ensure!(lookup.is_none(), "declared fields require jsonl input");
                Stage::Ci(dst, Filter::default())
            }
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
                let top_k = |k: &str| top_k(k, n, args.len());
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
    fn local_selection() {
        let script = include_str!("../examples/paths.mica");
        assert!(matches!(compile_local(script), Ok(Local::Rows(_))));
        assert!(compile(script).unwrap_err().to_string().contains("stdin"));
        for src in [
            "jsonl.select()",
            "jsonl.select(.path)",
            "jsonl.select(.bytes: number)",
            "jsonl.select(.x: int, .x: text)",
            "jsonl.select(.x: text, .x: text)",
            "jsonl.equals(.path, \"x\")\njsonl.select(.path: int)",
            "jsonl.at_least(.bytes, 1)\njsonl.select(.bytes: text)",
            "jsonl.select(.x: int)\njsonl.count_by(.path, 2)",
            "rows = jsonl.read(run)\nout = jsonl.select(rows, .x: int)\nreturn report(run, out)",
        ] {
            assert!(compile_local(src).is_err(), "{src}");
        }
        let err = compile_local("jsonl.select(.path: text, bytes: int)").unwrap_err();
        assert!(err
            .to_string()
            .contains("argument 2 (selected field) needs a leading dot"));
    }

    #[test]
    fn short_queries() {
        let named = include_str!("../examples/slow-checks.mica");
        let short = r#"# one stream
jsonl.at_least(.duration_ms, 50)

jsonl.equals(.stage, "check")
jsonl.count_by(.tool, 5)
# end"#;
        assert_eq!(compile(short).unwrap(), compile(named).unwrap());
        let label = r#""a, \"(b)\" | c = #""#;
        let code = format!("jsonl.equals(.stage, {label})\njsonl.count_value(.tool, {label})");
        let full = format!("jsonl = jsonl.read(run)\ns = jsonl.equals(jsonl, .stage, {label})\nt = jsonl.count_value(s, .tool, {label})\nreturn report(run, t)");
        assert_eq!(compile(&code).unwrap(), compile(&full).unwrap());

        for (code, expected) in [
            (
                "jsonl.count_by(tool, 3)",
                "line 1, argument 1 (group key) needs a leading dot",
            ),
            (
                "jsonl.at_least(.ms, 1.5)",
                "line 1, argument 2 (lower bound) must be a signed 64-bit integer",
            ),
            (
                "# size\n\njsonl.sum_by(.ext, bytes, 3)",
                "line 3, argument 2 (value to sum) needs a leading dot",
            ),
            (
                "jsonl.sum_by(.ext, .bytes, 0)",
                "line 1, argument 3 (limit) must be an integer from 1 to 20",
            ),
            (
                "jsonl.count_by(.tool, 21)",
                "line 1, argument 2 (limit) must be an integer from 1 to 20",
            ),
            (
                "jsonl.count_by(.tool, 1)\n# done\njsonl.count_by(.tool, 1)",
                "line 3: statement after aggregation",
            ),
        ] {
            assert_eq!(compile(code).unwrap_err().to_string(), expected);
        }
        for bad in [
            "jsonl.read(run)\njsonl.count_by(.tool, 1)",
            "jsonl.at_least(.n, 1)",
            "jsonl.at_least(.n, 1)\njsonl.at_least(.n, 2)\njsonl.count_by(.tool, 1)",
            "jsonl.at_least(.n, 1)\njsonl.count_by(.n, 2)",
            "jsonl.equals(.n, \"a\")\njsonl.sum_by(.tool, .n, 1)",
            "jsonl.count_value(.name, \"x\", \"y\")",
            "jsonl.count_by(rows, .tool, 1)",
            "jsonl.at_least(.n, 1)\nout = jsonl.count_by(.tool, 1)",
            "r = jsonl.read(run)\njsonl.count_by(.tool, 2)",
            "jsonl.count_by(.tool, 2)\nreturn report(run, out)",
            "jsonl.count_by(.tool, 2)\nx = await llm.analyze(out)",
            "ci.top(2)",
        ] {
            assert!(compile(bad).is_err(), "{bad}");
        }
    }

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
    fn conditions_belong_to_fields() -> Result<()> {
        let rules = [
            r#"jsonl.equals(.tool, "test")"#,
            "jsonl.at_least(.units, 1)",
            r#"jsonl.equals(.stage, "check")"#,
            "jsonl.at_least(.duration_ms, 50)",
        ];
        let src = rules.join("\n");
        let reverse = rules.into_iter().rev().collect::<Vec<_>>().join("\n");
        let end = "jsonl.sum_by(.tool, .units, 1)";
        let a = compile(&format!("{src}\n{end}"))?;
        assert_eq!(a, compile(&format!("{reverse}\n{end}"))?);
        let full = r#"rows = jsonl.read(run)
tests = jsonl.equals(rows, .tool, "test")
paid = jsonl.at_least(tests, .units, 1)
checks = jsonl.equals(paid, .stage, "check")
slow = jsonl.at_least(checks, .duration_ms, 50)
cost = jsonl.sum_by(slow, .tool, .units, 1)
return report(run, cost)"#;
        assert_eq!(a, compile(full)?);
        let wire = serde_json::to_value(&a)?;
        assert_eq!(
            wire["at_least"],
            serde_json::json!([
                {"field":"duration_ms","value":50},{"field":"units","value":1}
            ])
        );
        assert_eq!(
            wire["equals"],
            serde_json::json!([
                {"field":"stage","value":"check"},{"field":"tool","value":"test"}
            ])
        );
        for conflict in [
            r#"jsonl.equals(.units, "one")"#,
            "jsonl.at_least(.stage, 1)",
            "jsonl.sum_by(.duration_ms, .units, 1)",
            "jsonl.sum_by(.stage, .tool, 1)",
            "jsonl.select(.tool: int)",
            "jsonl.select(.units: text)",
        ] {
            let err = compile_local(&format!("{src}\n{conflict}")).unwrap_err();
            assert!(err.to_string().contains("both text and integer"), "{err}");
        }
        Ok(())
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
        for (op, field, value) in [
            ("equals", "stage", "\"test\""),
            ("at_least", "duration_ms", "1"),
        ] {
            let third = src.replace(
                "tools = jsonl.count_by(slow",
                &format!("more = jsonl.{op}(slow, .{field}, {value})\ntools = jsonl.count_by(more"),
            );
            assert_eq!(
                compile(&third).unwrap_err().to_string(),
                format!("line 4: duplicate jsonl.{op} on .{field}")
            );
        }
        assert!(compile(&src.replace("count_by(slow", "count_by(checks")).is_err());
    }

    #[test]
    fn sum_value_is_one_group() {
        let full = include_str!("../examples/test-units.mica");
        let short = "jsonl.equals(.stage, \"check\")\njsonl.sum_value(.tool, .units, \"test\")";
        let plan = compile(short).unwrap();
        assert_eq!(plan, compile(full).unwrap());
        assert_eq!(
            serde_json::to_value(plan).unwrap(),
            serde_json::json!({
                "sum_by":"tool","value":"units","only_key":"test",
                "equals":{"field":"stage","value":"check"},"limit":1,"wait":false
            })
        );
        let quoted = r#""a, \"b\"""#;
        let replace = |src: &str| compile(&src.replace(r#""test""#, quoted)).unwrap();
        assert_eq!(replace(short), replace(full));
        for literal in ["42", "null", "test", r#"" ""#, r#""a\nb""#, r#""a","b""#] {
            assert!(
                compile(&short.replace(r#""test""#, literal)).is_err(),
                "{literal}"
            );
        }
        for bad in [
            short.replace(".units", ".stage"),
            short.replace(".units", ".tool"),
            short.replace(".units, ", ""),
            format!("jsonl.at_least(.tool, 0)\n{short}"),
            full.replace("sum_value(checks", "sum_value(rows"),
        ] {
            assert!(compile(&bad).is_err(), "{bad}");
        }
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
