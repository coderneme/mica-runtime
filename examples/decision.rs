//! Local rule change. All sources and rules are fixed and owned by the host.
use anyhow::{ensure, Context, Result};
use mica_runtime::Program;
use serde::{Deserialize, Serialize};
use serde_json::json;
use std::{collections::BTreeMap, hint::black_box, time::Instant};

const BUILD: &[u8] = include_bytes!("files.jsonl");
const GROWN: &[u8] = include_bytes!("files-grown.jsonl");
const DEFAULT: &str = "jsonl.at_least(.bytes, 8192)\njsonl.count_value(.extension, \"js\")";
const LOWER: &str = "jsonl.at_least(.bytes, 2048)\njsonl.count_value(.extension, \"js\")";

#[derive(Serialize, Deserialize)]
struct File<'a> {
    extension: &'a str,
    bytes: i64,
}

fn decode(data: &[u8]) -> impl Iterator<Item = serde_json::Result<File<'_>>> {
    data.split_inclusive(|&c| c == b'\n')
        .map(serde_json::from_slice)
}

fn encode(files: &[File<'_>]) -> Result<Vec<u8>> {
    let mut data = Vec::new();
    for file in files {
        serde_json::to_writer(&mut data, file)?;
        data.push(b'\n');
    }
    Ok(data)
}

fn decide(hits: u64) -> &'static str {
    match hits {
        0 => "clear",
        1 => "review",
        _ => "split",
    }
}

fn from_report(program: &Program, data: &[u8]) -> Result<u64> {
    #[derive(Deserialize)]
    struct Report {
        matched: u64,
    }
    let bytes = program.run(data)?;
    Ok(serde_json::from_slice::<Report>(&bytes)?.matched)
}

type Count = fn(&Program, &[u8]) -> Result<u64>;

// Validate the candidate on this input before installing it. An error is
// returned to the caller. The previous program is still available for reuse.
fn apply(
    active: &mut Option<Program>,
    change: Option<&str>,
    data: &[u8],
    count: Count,
) -> Result<u64> {
    let Some(source) = change else {
        return count(active.as_ref().context("no rule installed")?, data);
    };
    let candidate = Program::compile(source)?;
    let hits = count(&candidate, data)?;
    *active = Some(candidate);
    Ok(hits)
}

fn matched(program: &Program, data: &[u8]) -> Result<u64> {
    program.matched(data)
}

fn main() -> Result<()> {
    let original = decode(BUILD).collect::<serde_json::Result<Vec<_>>>()?;
    let grown = decode(GROWN).collect::<serde_json::Result<Vec<_>>>()?;
    let cases = [
        (BUILD, &original, 8192, Some(DEFAULT), "clear"),
        (GROWN, &grown, 8192, None, "review"),
        (GROWN, &grown, 2048, Some(LOWER), "split"),
    ];
    let mut modes: [(&str, Option<Count>); 3] = [
        ("rust", None),
        ("report", Some(from_report)),
        ("matched", Some(matched)),
    ];
    let mut samples = BTreeMap::new();
    for turn in 0..4 {
        for (name, read) in modes {
            for decoded in [turn % 2 == 0, turn % 2 != 0] {
                let mut active = None;
                let mut times = Vec::new();
                for (raw, records, limit, change, expected) in cases {
                    let (raw, records, limit, change) = black_box((raw, records, limit, change));
                    let start = Instant::now();
                    let large = |f: &File<'_>| f.extension == "js" && f.bytes >= limit;
                    let hits = match (read, decoded) {
                        (None, true) => records.iter().filter(|f| large(f)).count() as u64,
                        (None, false) => {
                            let mut n = 0;
                            for row in decode(raw) {
                                n += u64::from(large(&row?));
                            }
                            n
                        }
                        (Some(count), false) => apply(&mut active, change, raw, count)?,
                        (Some(count), true) => {
                            apply(&mut active, change, &encode(records)?, count)?
                        }
                    };
                    let outcome = black_box(decide(hits));
                    let ns = start.elapsed().as_nanos();
                    ensure!(outcome == expected, "{name} produced {outcome}");
                    times.push(ns);
                }
                let input = if decoded { "records" } else { "bytes" };
                samples
                    .entry(format!("{name}_{input}"))
                    .or_insert_with(Vec::new)
                    .push(times);
            }
        }
        modes.rotate_left(1);
    }
    println!(
        "{}",
        json!({"ns": samples,"stages":["first", "reuse", "change"],
         "decisions":cases.map(|c|c.4), "records_bytes": [encode(&original)?.len(),encode(&grown)?.len()]})
    );
    Ok(())
}

#[test]
fn rejected_change_keeps_previous_rule() -> Result<()> {
    let mut active = None;
    assert_eq!(apply(&mut active, Some(DEFAULT), GROWN, matched)?, 1);
    let wrong = LOWER.replace(".bytes", ".byte");
    let error = apply(&mut active, Some(&wrong), GROWN, matched).unwrap_err();
    assert!(format!("{error:#}").contains(".byte"));
    assert_eq!(apply(&mut active, None, GROWN, matched)?, 1);
    assert_eq!(apply(&mut active, Some(LOWER), GROWN, matched)?, 2);
    assert_eq!(apply(&mut active, None, BUILD, matched)?, 2);
    Ok(())
}
