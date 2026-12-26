//! Synchronous, in-process execution on caller-supplied JSONL.
//!
//! Programs are immutable. Every call owns its scanner, budgets and output.
//! Hosts supply finite input and limit concurrent calls. No CLI home or job store.

mod plan;
mod stream;

use anyhow::{ensure, Result};
use std::io::Read;

// The binary is a separate crate. Keep its low-level bridge out of the embedding API.
#[doc(hidden)]
pub mod cli {
    pub mod plan {
        pub use crate::plan::{compile, compile_local, Local, Plan, DEFAULT, LIMIT};
    }
    pub mod stream {
        pub use crate::stream::{
            open_input, read_evidence, scan, select, valid_id, Evidence, MAX_INPUT,
        };
    }
}

/// A compiled, local script. Reuse it with independent inputs.
pub struct Program(plan::Local);

impl Program {
    /// Check the script once. Waiting for a reply requires a stored job.
    pub fn compile(source: &str) -> Result<Self> {
        let local = plan::compile_local(source)?;
        if let plan::Local::Report(report) = &local {
            ensure!(!report.wait, "use submit for scripts with await");
        }
        Ok(Self(local))
    }

    /// Read a complete report and return its native `matched` count before ranking.
    /// All rows, all sums and the encoded report must still pass validation.
    /// Row selections have no report. Use `run` for `jsonl.select`.
    pub fn matched(&self, mut input: impl Read) -> Result<u64> {
        let plan::Local::Report(report) = &self.0 else {
            anyhow::bail!("matched needs a report. Use run for jsonl.select");
        };
        stream::read_counted(&mut input, report).map(|(_, matched)| matched)
    }

    /// Return the same bytes as a successful `mica run` on stdin.
    /// A rejected input yields an error without returning a partial result.
    pub fn run(&self, mut input: impl Read) -> Result<Vec<u8>> {
        match &self.0 {
            plan::Local::Rows(rows) => stream::select(&mut input, rows),
            plan::Local::Report(report) => {
                let mut bytes = stream::read_evidence(&mut input, report)?
                    .summary
                    .into_bytes();
                bytes.push(b'\n');
                Ok(bytes)
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reuse_on_independent_inputs() {
        let program = Program::compile(include_str!("../examples/paths.mica")).unwrap();
        let good = &b"{\"path\":\"a\",\"bytes\":1024}\n"[..];
        assert_eq!(program.run(good).unwrap(), good);
        let bad = [good, b"{\"bytes\":1}\n"].concat();
        let err = program.run(&bad[..]).unwrap_err();
        assert!(format!("{err:#}").contains("row 2"));
        assert!(program
            .run(&b"{\"bytes\":1,\"path\":\"b\"}"[..])
            .unwrap()
            .is_empty());
        assert_eq!(program.run(good).unwrap(), good);
    }

    #[test]
    fn matched_is_the_validated_report_count() -> Result<()> {
        let files = include_bytes!("../examples/files.jsonl");
        let query = Program::compile(
            "jsonl.at_least(.bytes, 2048)\njsonl.count_value(.extension, \"js\")",
        )?;
        assert_eq!(query.matched(files.as_slice())?, 2);
        let one = Program::compile("jsonl.count_by(.extension, 1)")?;
        assert_eq!(one.matched(files.as_slice())?, 6);
        let sum = Program::compile("jsonl.sum_by(.k, .v, 1)")?;
        let balanced = b"{\"k\":\"x\",\"v\":2}\n{\"k\":\"x\",\"v\":-2}\n";
        assert_eq!(sum.matched(balanced.as_slice())?, 2);
        let overflow = b"{\"k\":\"x\",\"v\":9223372036854775807}\n{\"k\":\"x\",\"v\":1}\n";
        let incomplete = b"{\"k\":\"x\",\"v\":2}\n{\"k\":\"x\"}\n";
        for data in [overflow.as_slice(), incomplete.as_slice(), b""] {
            let err = sum.matched(data).unwrap_err();
            assert_eq!(
                format!("{err:#}"),
                format!("{:#}", sum.run(data).unwrap_err())
            );
        }
        let selection = Program::compile(include_str!("../examples/paths.mica"))?;
        let mut input = files.as_slice();
        assert!(selection
            .matched(&mut input)
            .unwrap_err()
            .to_string()
            .contains("jsonl.select"));
        assert_eq!(input, files.as_slice());
        Ok(())
    }

    #[test]
    fn charge_and_duration_must_match_on_one_row() -> Result<()> {
        let usage = include_str!("../examples/usage.jsonl");
        let rule = Program::compile(include_str!("../examples/paid-check.mica"))?;
        assert_eq!(rule.matched(usage.as_bytes())?, 0);
        let row = r#"{"stage":"check","tool":"test","duration_ms":50,"units":1}"#;
        let paid = format!("{usage}{row}\n");
        assert_eq!(rule.matched(paid.as_bytes())?, 1);
        let report: serde_json::Value = serde_json::from_slice(&rule.run(paid.as_bytes())?)?;
        assert_eq!(report["matched"], 1);
        // Even a non-check row following a hit must validate every field.
        for tail in [
            r#"{"stage":"other","tool":"test","duration_ms":3}"#,
            r#"{"stage":"other","tool":"test","duration_ms":3,"units":null}"#,
            r#"{"stage":"other","tool":"test","duration_ms":3,"units":1,"un\u0069ts":1}"#,
        ] {
            let bad = format!("{paid}{tail}");
            let err = rule.matched(bad.as_bytes()).unwrap_err();
            assert!(err.to_string().contains("row 10"));
            assert_eq!(
                format!("{err:#}"),
                format!("{:#}", rule.run(bad.as_bytes()).unwrap_err())
            );
        }
        assert_eq!(rule.matched(usage.as_bytes())?, 0);
        Ok(())
    }

    #[test]
    fn trace_billed_calls_in_one_stage() -> Result<()> {
        let usage = include_bytes!("../examples/usage.jsonl");
        let filters = r#"jsonl.equals(.tool, "test")
jsonl.equals(.stage, "check")
jsonl.at_least(.units, 1)
jsonl.at_least(.duration_ms, 40)"#;
        let trace = Program::compile(&format!(
            "{filters}\njsonl.select(.tool: text, .duration_ms: int)"
        ))?;
        assert_eq!(
            trace.run(usage.as_slice())?,
            b"{\"tool\":\"test\",\"duration_ms\":40}\n"
        );
        let bill = Program::compile(&format!("{filters}\njsonl.sum_by(.tool, .units, 1)"))?;
        let report: serde_json::Value = serde_json::from_slice(&bill.run(usage.as_slice())?)?;
        assert_eq!(report["top"], serde_json::json!([{"key":"test","sum":5}]));
        let bad = br#"{"stage":"other","duration_ms":1,"units":0}"#;
        assert!(bill.run(bad.as_slice()).is_err());
        assert!(trace.run(bad.as_slice()).is_err());
        Ok(())
    }

    #[test]
    fn a_later_pass_changes_the_decision() -> Result<()> {
        let program = Program::compile(
            "rows = ci.read(run)\nopen = ci.failure_streaks(rows, 1)\nreturn report(run, open)",
        )?;
        let mut data = include_bytes!("../examples/auth-passed.jsonl").to_vec();
        // A skip leaves the two cart failures open. Recheck the complete log.
        assert_eq!(program.matched(data.as_slice())?, 2);
        data.extend_from_slice(
            b"{\"signature\":\"cart\",\"status\":\"passed\",\"duration_ms\":1}\n",
        );
        assert_eq!(program.matched(data.as_slice())?, 0);
        assert_eq!(
            Program::compile(include_str!("../examples/summary.mica"))?.matched(data.as_slice())?,
            4
        );
        Ok(())
    }

    #[test]
    fn reports_and_waits() {
        assert!(Program::compile(plan::DEFAULT).is_err());
        assert!(Program::compile("jsonl.count_by(.key, 0)").is_err());
        let script = include_str!("../examples/size-short.mica");
        let program = Program::compile(script).unwrap();
        for (input, key) in [
            (include_bytes!("../examples/files.jsonl").as_slice(), "map"),
            (
                include_bytes!("../examples/files-grown.jsonl").as_slice(),
                "js",
            ),
        ] {
            let raw = program.run(input).unwrap();
            assert!(raw.ends_with(b"\n"));
            let summary: serde_json::Value = serde_json::from_slice(&raw).unwrap();
            assert_eq!(summary["top"][0]["key"], key);
        }
    }
}
