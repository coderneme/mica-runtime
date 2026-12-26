//! Project only the columns named by the script. An unselected value never
//! becomes a JSON tree, and a group key is borrowed whenever possible.
use super::{entry, keep_best, valid_key, visit, Analysis, Groups, GROUP_LIMIT};
use crate::plan::Columns;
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
            if name == self.count_by {
                if key.is_some() {
                    return Err(M::Error::custom("duplicate grouping field"));
                }
                let Text(text) = map.next_value()?;
                if !valid_key(&text) {
                    return Err(M::Error::custom("invalid group name"));
                }
                key = Some(text);
            } else if let Some(min) = self.at_least.as_ref().filter(|m| m.field == name) {
                if keep.is_some() {
                    return Err(M::Error::custom("duplicate integer field"));
                }
                keep = Some(map.next_value::<i64>()? >= min.value);
            } else {
                map.next_value::<IgnoredAny>()?;
            }
        }
        let key = key.ok_or_else(|| M::Error::custom("missing grouping field"))?;
        if self.at_least.is_some() && keep.is_none() {
            return Err(M::Error::custom("missing integer field"));
        }
        Ok((key, keep.unwrap_or(true)))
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
        if keep {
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
