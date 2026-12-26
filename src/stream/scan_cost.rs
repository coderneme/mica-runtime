//! In-memory comparison. This module also builds against the v0.7.1 scanner.
use super::{fold, Event};
use crate::plan;
use std::{borrow::Cow, fmt::Write, hint::black_box, time::Instant};

fn owned<'a>(signature: impl Into<Cow<'a, str>>) -> bool {
    matches!(signature.into(), Cow::Owned(_))
}

#[test]
fn signatures() {
    let plan = plan::compile(plan::DEFAULT).unwrap();
    for (shape, matched, groups) in [
        ("repeated", 512, 1),
        ("filtered", 0, 0),
        ("distinct", 512, 512),
        ("escaped", 512, 1),
        ("mixed", 64, 4),
    ] {
        let mut input = String::new();
        for i in 0..512 {
            let status = if shape == "filtered" || (shape == "mixed" && i % 8 != 0) {
                "passed"
            } else {
                "failed"
            };
            let name = match shape {
                "distinct" => format!("case-{i:03}"),
                "escaped" => r"case-00\u0030".to_string(),
                "mixed" => format!("case-{:03}", i % 32),
                _ => "case-000".to_string(),
            };
            writeln!(
                input,
                r#"{{"status":"{status}","signature":"{name}","duration_ms":1}}"#
            )
            .unwrap();
        }

        // Inspect ownership separately, outside the timed region.
        let decoded = input
            .lines()
            .filter(|line| {
                let row: Event = serde_json::from_slice(line.as_bytes()).unwrap();
                owned(row.signature)
            })
            .count();
        let data = input.as_bytes();
        let check = fold(data, &plan).unwrap();
        let s = &check.summary;
        assert_eq!((s.rows, s.matched, s.groups), (512, matched, groups));
        assert_eq!(s.top.len(), groups.min(plan.limit));
        assert!(s.top.windows(2).all(|w| w[0].signature < w[1].signature));

        // Each fixture is either all borrowed or all owned at parse time.
        // For this plan every new key survives as one group, even outside top K.
        assert!(matches!(decoded, 0 | 512));
        let key_copies = if decoded == 0 { groups } else { 0 };
        let mut ns = Vec::new();
        for _ in 0..4 {
            let start = Instant::now();
            for _ in 0..4 {
                black_box(fold(black_box(data), black_box(&plan)).unwrap());
            }
            ns.push(start.elapsed().as_nanos() / 4);
        }
        let result = serde_json::json!({
            "version": env!("CARGO_PKG_VERSION"), "shape": shape,
            "digest": check.digest, "summary": s,
            "owned_at_parse": decoded, "inferred_key_copies": key_copies,
            "ns_per_scan": ns,
        });
        println!("scan {result}");
    }
}
