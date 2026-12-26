//! Fixed, in-memory comparison. All timing excludes process startup and the caller.
use anyhow::{ensure, Result};
use mica_runtime::Program;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{collections::BTreeMap, hint::black_box, time::Instant};

#[derive(Deserialize, Serialize)]
struct File {
    path: String,
    bytes: i64,
}

#[derive(Deserialize, Serialize)]
struct Call {
    tool: String,
    duration_ms: i64,
}

// A host that already knows the type and condition can write a direct loop.
fn direct<T>(data: &[u8], keep: impl Fn(&T) -> bool) -> Result<Vec<u8>>
where
    T: serde::de::DeserializeOwned + Serialize,
{
    let mut output = Vec::new();
    for line in data.split_inclusive(|&b| b == b'\n') {
        let item: T = serde_json::from_slice(line)?;
        if keep(&item) {
            serde_json::to_writer(&mut output, &item)?;
            output.push(b'\n');
        }
    }
    Ok(output)
}

fn sample(kind: &str, copies: usize) -> Result<Value> {
    let (code, input) = match kind {
        "files" => (
            include_str!("paths.mica"),
            include_bytes!("files.jsonl").as_slice(),
        ),
        "usage" => (
            include_str!("slow-tools.mica"),
            include_bytes!("usage.jsonl").as_slice(),
        ),
        _ => unreachable!(),
    };
    let data = input.repeat(copies);
    let native = |raw: &[u8]| match kind {
        "files" => direct(raw, |f: &File| f.bytes >= 1024),
        _ => direct(raw, |c: &Call| c.duration_ms >= 50),
    };
    let program = Program::compile(code)?;
    let expected = native(&data)?;
    let mut modes = ["compile_run", "reuse", "direct"];
    let mut ns = BTreeMap::new();
    for _ in 0..4 {
        for mode in modes {
            let input = black_box(data.as_slice());
            let start = Instant::now();
            let output = match mode {
                "compile_run" => Program::compile(black_box(code))?.run(input)?,
                "reuse" => program.run(input)?,
                _ => native(input)?,
            };
            let elapsed = start.elapsed().as_nanos();
            ensure!(output == expected, "{mode} output mismatch");
            ns.entry(mode).or_insert_with(Vec::new).push(elapsed);
        }
        modes.rotate_left(1);
    }
    Ok(json!({"input":kind, "copies":copies, "ns":ns, "output":String::from_utf8(expected)?}))
}

fn main() -> Result<()> {
    for name in ["files", "usage"] {
        for n in [1, 256] {
            println!("{}", sample(name, n)?);
        }
    }
    Ok(())
}
