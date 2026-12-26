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
