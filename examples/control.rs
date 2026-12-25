//! A controlled comparison, for generated fixtures only. Both modes read
//! identical JSONL and count failures. One keeps raw bytes until a reply.
use anyhow::{ensure, Context, Result};
use serde::Deserialize;
use std::{
    env, fs,
    io::{BufRead, BufReader},
    path::PathBuf,
};
#[derive(Deserialize)]
struct Event {
    status: String,
    signature: String,
    duration_ms: u32,
}
#[derive(Deserialize)]
struct Item {
    input: String,
}
fn count(reader: impl BufRead) -> Result<serde_json::Value> {
    let mut counts = std::collections::BTreeMap::<String, (usize, u64)>::new();
    let mut n = 0;
    for ln in reader.lines() {
        let ev: Event = serde_json::from_str(&ln?)?;
        if ev.status == "failed" {
            let x = counts.entry(ev.signature).or_default();
            x.0 += 1;
            x.1 += u64::from(ev.duration_ms);
            n += 1;
        }
    }
    let mut rows: Vec<_> = counts.into_iter().collect();
    rows.sort_by(|(ka, (ca, _)), (kb, (cb, _))| cb.cmp(ca).then_with(|| ka.cmp(kb)));
    let top: Vec<_> = rows
        .iter()
        .take(5)
        .map(|(k, (c, t))| serde_json::json!({"signature":k,"count":c,"duration_ms":t}))
        .collect();
    Ok(serde_json::json!({"matched":n,"top":top}))
}
fn main() -> Result<()> {
    let args: Vec<_> = env::args().collect();
    ensure!(args.len() == 3, "usage: control stream|retain fixture-dir");
    let root = PathBuf::from(&args[2]);
    let files: Vec<Item> = serde_json::from_slice(&fs::read(root.join("manifest.json"))?)?;
    let mut results = Vec::new();
    match args[1].as_str() {
        "retain" => {
            let bytes = files
                .iter()
                .map(|x| fs::read(root.join("inputs").join(&x.input)))
                .collect::<std::io::Result<Vec<_>>>()?;
            for b in &bytes {
                results.push(count(b.as_slice())?);
            }
            std::hint::black_box(&bytes);
        }
        "stream" => {
            for x in files {
                let f =
                    fs::File::open(root.join("inputs").join(x.input)).context("open fixture")?;
                results.push(count(BufReader::new(f))?);
            }
        }
        _ => anyhow::bail!("bad control"),
    }
    println!("{}", serde_json::to_string(&results)?);
    Ok(())
}
