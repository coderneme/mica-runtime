//! A controlled comparison, for generated fixtures only. Both modes read
//! identical JSONL and count failures. One retains all inputs until counted.
//! --leaders saves one batch for a normal restart. No per-job commits.
use anyhow::{ensure, Context, Result};
use serde::Deserialize;
use std::{
    cmp::Reverse,
    env, fs,
    io::{self, BufRead, BufReader, Write},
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
    #[serde(default)]
    id: String,
    input: String,
}
fn count(reader: impl BufRead, job: Option<(&Item, u64)>) -> Result<serde_json::Value> {
    let mut counts = std::collections::BTreeMap::<String, (usize, u64)>::new();
    let mut n = 0;
    let mut lines = 0;
    for ln in reader.lines() {
        lines += 1;
        let ev: Event = serde_json::from_str(&ln?)?;
        if ev.status == "failed" {
            let x = counts.entry(ev.signature).or_default();
            x.0 += 1;
            x.1 += u64::from(ev.duration_ms);
            n += 1;
        }
    }
    if let Some((item, bytes)) = job {
        ensure!(!item.id.is_empty(), "expected an id");
        // BTreeMap visits names in order. min_by_key takes the first tie.
        let frequent = counts.iter().min_by_key(|(_, v)| Reverse(v.0));
        let slow = counts.iter().min_by_key(|(_, v)| Reverse(v.1));
        let mut top: Vec<_> = [frequent, slow]
            .into_iter()
            .flatten()
            .map(|(k, (c, t))| serde_json::json!({"signature":k, "count":c, "duration_ms":t}))
            .collect();
        top.dedup();
        return Ok(
            serde_json::json!({"id":item.id, "input":item.input, "summary":{
                "rows":lines, "input_bytes":bytes, "failed_only":true, "order":"count_and_duration",
                "matched":n, "groups":counts.len(), "top":top
            }}),
        );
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
    let save = args.len() == 4 && args[3] == "--leaders";
    ensure!(
        args.len() == 3 || save,
        "usage: control stream|retain fixture-dir [--leaders] or control read fixture-dir --leaders"
    );
    let root = PathBuf::from(&args[2]);
    let snapshot = root.join("summaries.json");
    if args[1] == "read" && save {
        io::copy(&mut fs::File::open(snapshot)?, &mut io::stdout().lock())?;
        return Ok(());
    }
    let files: Vec<Item> = serde_json::from_slice(&fs::read(root.join("manifest.json"))?)?;
    let mut results = Vec::new();
    match args[1].as_str() {
        "retain" => {
            let bytes = files
                .iter()
                .map(|x| fs::read(root.join("inputs").join(&x.input)))
                .collect::<std::io::Result<Vec<_>>>()?;
            for (item, b) in files.iter().zip(&bytes) {
                results.push(count(b.as_slice(), save.then_some((item, b.len() as u64)))?);
            }
            std::hint::black_box(&bytes);
        }
        "stream" => {
            for x in files {
                let f =
                    fs::File::open(root.join("inputs").join(&x.input)).context("open fixture")?;
                let job = if save {
                    Some((&x, f.metadata()?.len()))
                } else {
                    None
                };
                results.push(count(BufReader::new(f), job)?);
            }
        }
        _ => anyhow::bail!("bad control"),
    }
    if save {
        let mut file = fs::File::create_new(snapshot)?;
        file.write_all(&serde_json::to_vec(&results)?)?;
        file.sync_all()?;
        println!("{}", serde_json::json!({"saved": results.len()}));
    } else {
        println!("{}", serde_json::to_string(&results)?);
    }
    Ok(())
}
