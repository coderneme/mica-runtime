//! Check a proposal before opening the host's input. No external tools or model.
use anyhow::Result;
use mica_runtime::{FieldError, FieldType, Program};

const RULE: &str = include_str!("paid-check.mica");
const LOG: &[u8] = include_bytes!("usage.jsonl");
const SEPARATE: &[u8] = br#"{"tool":"test","stage":"check","duration_ms":70,"units":0}
{"tool":"test","stage":"check","duration_ms":30,"units":2}"#;
const EDGE: &[u8] = br#"{"tool":"test","stage":"check","duration_ms":50,"units":1}"#;

fn usage(name: &str) -> Option<FieldType> {
    match name {
        "stage" | "tool" => Some(FieldType::Text),
        "units" | "duration_ms" => Some(FieldType::Int),
        _ => None,
    }
}

fn decide<'a>(source: &str, open: impl FnOnce() -> &'a [u8]) -> Result<String> {
    let program = match Program::compile_for(source, usage) {
        Ok(program) => program,
        Err(err) => {
            return Ok(match err.downcast_ref::<FieldError>() {
                Some(field) => field.to_string(),
                None => "check script".into(),
            })
        }
    };
    // Public controls: separate calls do not qualify. The exact boundary does.
    for (sample, expected, hint) in [
        (SEPARATE, 0, "check that both conditions hold on one call"),
        (EDGE, 1, "check the inclusive 50 ms boundary"),
    ] {
        match program.matched(sample) {
            Ok(n) if n == expected => (),
            Ok(_) => return Ok(hint.into()),
            Err(_) => return Ok("check script".into()),
        }
    }
    // Runtime errors stay with the host. Never turn an unreadable row into a pass.
    let hits = program.matched(open())?;
    Ok(if hits == 0 { "clear" } else { "review" }.into())
}

fn main() {
    let typo = RULE.replace(".units", ".unit");
    let off_by_one = RULE.replace("50)", "51)");
    let missing = br#"{"tool":"test","stage":"check","duration_ms":62}"#;
    for (case, source, input) in [
        ("spelling", typo.as_str(), LOG),
        ("boundary", off_by_one.as_str(), LOG),
        ("missing data", RULE, missing.as_slice()),
        ("corrected", RULE, LOG),
        ("paid", RULE, EDGE),
    ] {
        let mut opened = false;
        let decision = decide(source, || {
            opened = true;
            input
        });
        println!(
            "{case} | opened={opened} | {}",
            decision.as_deref().unwrap_or("hold")
        );
    }
}

#[test]
fn check_rules_before_opening_input() -> Result<()> {
    for (source, message) in [
        (
            RULE.replace(".units", ".unit"),
            "line 3, argument 1: unknown field .unit",
        ),
        (RULE.replace(".units", ".stage"), "check script"),
        (
            RULE.replace("50)", "51)"),
            "check the inclusive 50 ms boundary",
        ),
        (
            RULE.replace("jsonl.at_least(.units, 1)", ""),
            "check that both conditions hold on one call",
        ),
        (
            RULE.replace(".duration_ms", ".tool"),
            "line 2, argument 1: .tool is text, used as int",
        ),
    ] {
        let mut opened = false;
        let response = decide(&source, || {
            opened = true;
            LOG
        })?;
        assert!(!opened);
        assert_eq!(response, message);
    }
    let missing = br#"{"tool":"test","stage":"check","duration_ms":62}"#;
    let err = decide(RULE, || missing).unwrap_err();
    assert!(format!("{err:#}").contains("missing integer field .units"));
    assert_eq!(decide(RULE, || LOG)?, "clear");
    assert_eq!(decide(RULE, || EDGE)?, "review");
    Ok(())
}
