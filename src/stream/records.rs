//! Project only the columns named by the script. An unselected value never
//! becomes a JSON tree, and a group key is borrowed whenever possible.
use super::{entry, keep_best, valid_key, visit, Analysis, Groups, GROUP_LIMIT};
use crate::plan::{Columns, Predicate};
use anyhow::{ensure, Context, Result};
use serde::{
    de::{Error, IgnoredAny, MapAccess, Visitor},
    Deserialize, Deserializer, Serialize,
};
use std::{borrow::Cow, fmt, io::BufRead};

#[derive(Deserialize)]
struct Text<'a>(#[serde(borrow)] Cow<'a, str>);

impl<'de> Visitor<'de> for &Columns {
    type Value = (Cow<'de, str>, bool);

    fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
        f.write_str("an object with the fields selected by the script")
    }

    fn visit_map<M: MapAccess<'de>>(self, mut map: M) -> Result<Self::Value, M::Error> {
        let mut key = None;
        let mut keep = None;
        while let Some(Text(name)) = map.next_key()? {
            let group = name == self.count_by;
            let target = match &self.predicate {
                Some(Predicate::AtLeast { field, value }) if *field == name => {
                    if keep.is_some() {
                        return Err(M::Error::custom("duplicate integer field"));
                    }
                    keep = Some(map.next_value::<i64>()? >= *value);
                    continue;
                }
                Some(Predicate::Equals { field, value }) if *field == name => Some(value),
                _ if group => None,
                _ => {
                    map.next_value::<IgnoredAny>()?;
                    continue;
                }
            };
            // A text column can supply both the predicate and the grouping key.
            let Text(text) = map.next_value()?;
            if let Some(value) = target {
                if keep.replace(text == *value).is_some() {
                    return Err(M::Error::custom("duplicate text filter field"));
                }
            }
            if group {
                if key.is_some() {
                    return Err(M::Error::custom("duplicate grouping field"));
                }
                if !valid_key(&text) {
                    return Err(M::Error::custom("invalid group name"));
                }
                key = Some(text);
            }
        }
        let key = key.ok_or_else(|| M::Error::custom("missing grouping field"))?;
        let keep = match (&self.predicate, keep) {
            (_, Some(result)) => result,
            (None, _) => true,
            (Some(Predicate::AtLeast { .. }), _) => {
                return Err(M::Error::custom("missing integer field"))
            }
            (Some(Predicate::Equals { .. }), _) => {
                return Err(M::Error::custom("missing text filter field"))
            }
        };
        Ok((key, keep))
    }
}

#[derive(Serialize)]
pub(super) struct Count {
    key: String,
    count: u32,
}

pub(super) fn fold(
    reader: impl BufRead,
    cols: &Columns,
    limit: usize,
) -> Result<Analysis<Count, &Columns>> {
    let mut counts = Groups::<u32>::default();
    let mut matched = 0;
    let input = visit(reader, |line, n| {
        let mut de = serde_json::Deserializer::from_slice(line);
        let (key, keep) = (&mut de)
            .deserialize_map(cols)
            .with_context(|| format!("invalid record at row {n}"))?;
        de.end().with_context(|| format!("extra data at row {n}"))?;
        // Select before grouping so a rare key can never lose a top-K tie.
        if keep && cols.only_key.as_ref().is_none_or(|wanted| key == *wanted) {
            *entry(&mut counts, key) += 1;
            matched += 1;
            ensure!(
                counts.len() <= GROUP_LIMIT,
                "too many distinct groups (max {GROUP_LIMIT})"
            );
        }
        Ok(())
    })?;
    let groups = counts.len();
    let mut top = counts
        .into_iter()
        .map(|(key, count)| Count { key, count })
        .collect();
    keep_best(&mut top, limit, |a, b| {
        b.count.cmp(&a.count).then_with(|| a.key.cmp(&b.key))
    });
    Ok(input.finish(matched, groups, top, cols))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::plan::{compile, Query};
    const SCRIPT: &str = include_str!("../../examples/files.mica");

    fn run(source: &str, data: &str) -> Result<serde_json::Value> {
        let p = compile(source)?;
        let Query::Records(cols) = p.query else {
            panic!("expected a records query")
        };
        let report = fold(data.as_bytes(), &cols, p.limit)?;
        Ok(serde_json::to_value(report.summary)?)
    }

    #[test]
    fn counts_before_limit() {
        let data = include_str!("../../examples/files.jsonl");
        let two = run(&SCRIPT.replace("3)", "2)"), data).unwrap();
        assert_eq!(
            two,
            serde_json::json!({"rows":6,"matched":4,"groups":3,
            "top":[{"key":"js","count":2},{"key":"css","count":1}],
            "count_by":"extension","at_least":{"field":"bytes","value":1024},
            "input_bytes":data.len()})
        );
        let empty = run(&SCRIPT.replace("1024", "8193"), data).unwrap();
        assert_eq!(empty["groups"], 0);
        assert_eq!(empty["matched"], 0);
        let src = "r = jsonl.read(run)\ns = jsonl.count_by(r, .status, 1)\nreturn report(run, s)";
        let all = run(src, include_str!("../../examples/ci.jsonl")).unwrap();
        assert_eq!(all["matched"], 6);
        assert_eq!(all["top"], serde_json::json!([{"key":"failed","count":4}]));
        assert!(all.get("at_least").is_none());
    }

    #[test]
    fn text_matches() {
        let src = include_str!("../../examples/skipped.mica");
        let data = r#"{"status":"skipped","signature":"b","extra":{"status":"passed"}}
{"signature":"a","status":"sk\u0069pped"}
{"status":"Skipped","signature":"c"}
{"status":" skipped","signature":"d"}
{"status":"","signature":"e"}"#;
        let s = run(&src.replace("5)", "1)"), data).unwrap();
        assert_eq!(
            s,
            serde_json::json!({"rows":5, "matched":2, "groups":2, "input_bytes":data.len(),
            "top":[{"key":"a","count":1}],"count_by":"signature","equals":{"field":"status","value":"skipped"}})
        );
        let blank = run(&src.replace("\"skipped\"", "\"\""), data).unwrap();
        assert_eq!(blank["top"], serde_json::json!([{"key":"e","count":1}]));
        let same = src.replace(".signature", ".status");
        let v = run(&same, include_str!("../../examples/ci.jsonl")).unwrap();
        assert_eq!(v["top"], serde_json::json!([{"key":"skipped","count":1}]));
        assert!(run(&same, data).is_err()); // Blank grouping key even on a nonmatch.
        for bad in [
            r#"{"signature":"test"}"#,
            r#"{"status":"passed"}"#,
            r#"{"status":null,"signature":"x"}"#,
            r#"{"status":0,"signature":"x"}"#,
            r#"{"status":"passed","signature":0}"#,
            r#"{"status":"passed","st\u0061tus":"skipped","signature":"x"}"#,
        ] {
            let err = run(src, &format!("{data}\n{bad}")).unwrap_err();
            assert!(err.to_string().contains("row 6"), "{bad}");
        }
    }

    #[test]
    fn count_value_before_ranking() {
        let src = include_str!("../../examples/publish.mica");
        let data = include_str!("../../examples/six.jsonl");
        let plain = include_str!("../../examples/skipped.mica");
        let other = data.replace("publish", "preview");
        assert_eq!(run(plain, data).unwrap(), run(plain, &other).unwrap());
        let both = format!("{data}{data}");
        let s = run(src, &both).unwrap();
        assert_eq!(
            s,
            serde_json::json!({"rows":12, "matched":2, "groups":1,
            "input_bytes":both.len(), "top":[{"key":"publish","count":2}],
            "count_by":"signature","only_key":"publish","equals":{"field":"status","value":"skipped"}})
        );
        let none = run(src, &other).unwrap();
        assert_eq!(none["only_key"], "publish");
        assert_eq!(none["matched"], 0);
        assert_eq!(none["groups"], 0);
        assert_eq!(none["top"], serde_json::json!([]));

        let css = SCRIPT.replace(
            "count_by(large, .extension, 3)",
            r#"count_value(large, .extension, "css")"#,
        );
        assert_eq!(
            run(&css, include_str!("../../examples/files.jsonl")).unwrap()["matched"],
            1
        );
        let same = src.replace(r#".signature, "publish""#, r#".status, "skipped""#);
        assert_eq!(run(&same, data).unwrap()["matched"], 6);
        let unfiltered =
            "r = jsonl.read(run)\nx = jsonl.count_value(r, .k, \"a, 跳\")\nreturn report(run, x)";
        assert_eq!(
            run(unfiltered, r#"{"k":"a, \u8df3"}"#).unwrap()["matched"],
            1
        );
        for invalid in [
            r#"{"status":"passed","signature":false}"#,
            r#"{"status":"passed","signature":" "}"#,
            r#"{"status":"passed"}"#,
            r#"{"signature":"other","status":0}"#,
            r#"{"signature":"other","signature":"publish","status":"skipped"}"#,
        ] {
            assert!(run(src, invalid).is_err(), "{invalid}");
        }
    }

    #[test]
    fn selected_columns_only() {
        let data = r#"{"note":[true,{"bytes":0}],"extension":"构建","bytes":-1}
{"bytes":0,"\u0065xtension":"\u6784\u5efa"}
{"bytes":-2,"extension":"ignore"}"#;
        let v = run(&SCRIPT.replace("1024", "-1"), data).unwrap();
        assert_eq!(v["top"], serde_json::json!([{"key":"构建","count":2}]));
        // Both selected fields are required even for a filtered row.
        for bad in [
            r#"{"bytes":0}"#,
            r#"{"extension":"js"}"#,
            r#"{"extension":"js","bytes":"1024"}"#,
            r#"{"bytes":0,"extension":false}"#,
            r#"{"extension":"js","bytes":1,"bytes":2}"#,
            r#"{"extension":"js","bytes":0,"extension":"css"}"#,
            r#"{"extension":" ","bytes":0}"#,
            r#"{"extension":"js","bytes":0} {}"#,
        ] {
            let input = format!("{data}\n{bad}");
            assert!(
                run(SCRIPT, &input)
                    .unwrap_err()
                    .to_string()
                    .contains("row 4"),
                "{bad}"
            );
        }
    }
}
