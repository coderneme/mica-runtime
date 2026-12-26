//! Project only the columns named by the script. An unselected value never
//! becomes a JSON tree, and a group key is borrowed whenever possible.
use super::{entry, keep_best, valid_key, visit, Analysis, Groups, Text, GROUP_LIMIT};
use crate::plan::{Aggregate, Columns, Condition};
use anyhow::{ensure, Context, Result};
use serde::{
    de::{Error, IgnoredAny, MapAccess, Visitor},
    Deserializer, Serialize,
};
use std::{borrow::Cow, fmt, io::BufRead};

// The script is immutable. Reuse these per-scan slots across rows so even
// a failed predicate cannot hide a missing or duplicate field.
struct Checks<'a, T> {
    role: &'static str,
    slots: Vec<(&'a Condition<T>, bool)>,
}

impl<'a, T> Checks<'a, T> {
    fn new(role: &'static str, items: &'a [Condition<T>]) -> Self {
        Self {
            role,
            slots: items.iter().map(|c| (c, false)).collect(),
        }
    }

    fn read<E: Error>(&mut self, name: &str) -> Result<Option<&'a T>, E> {
        let Ok(i) = self
            .slots
            .binary_search_by(|(c, _)| c.field.as_str().cmp(name))
        else {
            return Ok(None);
        };
        let (condition, seen) = &mut self.slots[i];
        if *seen {
            return Err(E::custom(format_args!(
                "duplicate {} field .{name}",
                self.role
            )));
        }
        *seen = true;
        Ok(Some(&condition.value))
    }

    fn finish<E: Error>(&mut self) -> Result<(), E> {
        for (condition, seen) in &mut self.slots {
            if !*seen {
                return Err(E::custom(format_args!(
                    "missing {} field .{}",
                    self.role, condition.field
                )));
            }
            *seen = false;
        }
        Ok(())
    }
}

struct Fields<'a> {
    group: &'a str,
    value: Option<&'a str>,
    minimums: Checks<'a, i64>,
    targets: Checks<'a, String>,
}

impl<'de> Visitor<'de> for &mut Fields<'_> {
    type Value = (Cow<'de, str>, bool, i64);

    fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
        f.write_str("an object with the fields selected by the script")
    }

    fn visit_map<M: MapAccess<'de>>(self, mut map: M) -> Result<Self::Value, M::Error> {
        let mut key = None;
        let mut amount = None;
        let mut keep = true;
        while let Some(Text(name)) = map.next_key()? {
            let addend = self.value == Some(name.as_ref());
            let minimum = self.minimums.read::<M::Error>(&name)?;
            if minimum.is_some() || addend {
                let n = map.next_value::<i64>()?;
                if let Some(min) = minimum {
                    keep &= n >= *min;
                }
                if addend && amount.replace(n).is_some() {
                    return Err(M::Error::custom("duplicate sum field"));
                }
                continue;
            }
            let group = name == self.group;
            let target = self.targets.read::<M::Error>(&name)?;
            if target.is_none() && !group {
                map.next_value::<IgnoredAny>()?;
                continue;
            }
            let Text(text) = map.next_value()?;
            if let Some(wanted) = target {
                keep &= text == wanted.as_str();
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
        // A false comparison is a value. Check all required fields before filtering.
        let missing = |role: &str, field: &str| {
            M::Error::custom(format_args!("missing {role} field .{field}"))
        };
        let key = key.ok_or_else(|| missing("grouping", self.group))?;
        self.minimums.finish::<M::Error>()?;
        self.targets.finish::<M::Error>()?;
        let amount = match self.value {
            Some(field) => amount.ok_or_else(|| missing("sum", field))?,
            None => 1,
        };
        Ok((key, keep, amount))
    }
}

// A scan populates exactly one kind of total. Keep the old count wire format.
#[derive(Serialize, PartialEq, Eq, PartialOrd, Ord)]
#[serde(rename_all = "snake_case")]
enum Total {
    Count(u32),
    Sum(i64),
}

#[derive(Serialize)]
pub(super) struct Item {
    key: String,
    #[serde(flatten)]
    total: Total,
}

pub(super) fn fold(
    reader: impl BufRead,
    cols: &Columns,
    limit: usize,
) -> Result<Analysis<Item, &Columns>> {
    match &cols.aggregate {
        Aggregate::Count { .. } => reduce(
            reader,
            cols,
            limit,
            |count: &mut u32, _| *count += 1,
            |n| Ok(Total::Count(n)),
        ),
        // MAX_ROWS signed 64-bit values always fit in i128. Range-check
        // every final group before ranking, including groups outside top K.
        Aggregate::Sum { .. } => reduce(
            reader,
            cols,
            limit,
            |sum: &mut i128, value| *sum += i128::from(value),
            |n| {
                Ok(Total::Sum(
                    i64::try_from(n).context("group sum outside signed 64-bit range")?,
                ))
            },
        ),
    }
}

fn reduce<T: Default>(
    reader: impl BufRead,
    cols: &Columns,
    limit: usize,
    add: impl Fn(&mut T, i64),
    finish: impl Fn(T) -> Result<Total>,
) -> Result<Analysis<Item, &Columns>> {
    let mut totals = Groups::<T>::default();
    let mut matched = 0;
    let (group, value) = cols.aggregate.fields();
    let only_key = cols.only_key.as_deref();
    let mut fields = Fields {
        group,
        value,
        minimums: Checks::new("integer", &cols.filters.at_least),
        targets: Checks::new("text filter", &cols.filters.equals),
    };
    let input = visit(reader, |line, n| {
        let mut de = serde_json::Deserializer::from_slice(line);
        let (key, keep, amount) = (&mut de)
            .deserialize_map(&mut fields)
            .with_context(|| format!("invalid record at row {n}"))?;
        de.end().with_context(|| format!("extra data at row {n}"))?;
        if keep && only_key.is_none_or(|wanted| key == wanted) {
            add(entry(&mut totals, key), amount);
            matched += 1;
            ensure!(
                totals.len() <= GROUP_LIMIT,
                "too many distinct groups (max {GROUP_LIMIT})"
            );
        }
        Ok(())
    })?;
    let groups = totals.len();
    let mut top = totals
        .into_iter()
        .map(|(key, n)| {
            Ok(Item {
                key,
                total: finish(n)?,
            })
        })
        .collect::<Result<Vec<_>>>()?;
    keep_best(&mut top, limit, |a, b| {
        b.total.cmp(&a.total).then_with(|| a.key.cmp(&b.key))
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
    fn missing_fields() {
        let src = r#"jsonl.at_least(.ms, 50)
jsonl.equals(.stage, "check")
jsonl.sum_by(.tool, .units, 3)"#;
        let shared = src.replace(".ms", ".units").replace(".stage", ".tool");
        let first = r#"{"ms":60,"stage":"check","tool":"check","units":55}"#;
        // Missing fields are checked in a fixed order even on a nonmatching row.
        for (script, row, reason) in [
            (src, r#"{"extra":"unused"}"#, "grouping field .tool"),
            (src, r#"{"tool":"a"}"#, "integer field .ms"),
            (src, r#"{"tool":"a","ms":0}"#, "text filter field .stage"),
            (
                src,
                r#"{"tool":"a","ms":0,"stage":"other"}"#,
                "sum field .units",
            ),
            (&shared, r#"{"units":0}"#, "grouping field .tool"),
            (&shared, r#"{"tool":"a"}"#, "integer field .units"),
        ] {
            let error = run(script, &format!("{first}\n{row}")).unwrap_err();
            assert_eq!(
                format!("{error:#}"),
                format!(
                    "invalid record at row 2: missing {reason} at line 1 column {}",
                    row.len()
                )
            );
        }
        let none = run(&shared, r#"{"tool":"a","units":0}"#).unwrap();
        assert_eq!(none["matched"], 0);
    }

    #[test]
    fn combined_filters() {
        let src = include_str!("../../examples/slow-checks.mica");
        let data = r#"{"stage":"check","duration_ms":50,"tool":"a","units":2}
{"units":-2,"tool":"a","duration_ms":51,"stage":"ch\u0065ck"}
{"stage":"check","duration_ms":49,"tool":"a","units":100}
{"stage":"compile","duration_ms":50,"tool":"b","units":100}"#;
        let sum = src.replace("count_by(slow, .tool", "sum_by(slow, .tool, .units");
        let result = run(&sum, data).unwrap();
        assert_eq!(result["matched"], 2);
        assert_eq!(result["top"], serde_json::json!([{"key":"a","sum":0}]));
        let shared = sum.replace(".tool, .units", ".stage, .duration_ms");
        assert_eq!(
            run(&shared, data).unwrap()["top"],
            serde_json::json!([{"key":"check","sum":101}])
        );
        let named = src.replace(
            "count_by(slow, .tool, 5)",
            r#"count_value(slow, .tool, "a")"#,
        );
        assert_eq!(
            run(&named, data).unwrap()["top"],
            serde_json::json!([{"key":"a","count":2}])
        );
        assert_eq!(
            run(&named.replace("\"a\"", "\"b\""), data).unwrap()["matched"],
            0
        );

        // A failed comparison must not hide a missing, repeated or mistyped column.
        for bad in [
            r#"{"stage":"other","tool":"x","units":0}"#,
            r#"{"duration_ms":0,"tool":"x","units":0}"#,
            r#"{"stage":"other","duration_ms":null,"tool":"x","units":0}"#,
            r#"{"duration_ms":0,"stage":0,"tool":"x","units":0}"#,
            r#"{"duration_ms":0,"stage":"a","st\u0061ge":"b","tool":"x","units":0}"#,
            r#"{"stage":"other","duration_ms":0,"duration_ms":1,"tool":"x","units":0}"#,
            r#"{"stage":"other","duration_ms":0,"units":0}"#,
            r#"{"stage":"other","duration_ms":0,"tool":"x"}"#,
        ] {
            let err = run(&sum, &format!("{data}\n{bad}")).unwrap_err();
            assert!(err.to_string().contains("row 5"), "{err}");
        }
    }

    #[test]
    fn sum_value_before_ranking() {
        let src = r#"jsonl.at_least(.n, -3)
jsonl.equals(.phase, "check")
jsonl.sum_value(.name, .n, "a, b")"#;
        let data = r#"{"name":"a, b","phase":"check","n":3}
{"name":"a, \u0062","phase":"check","n":-3}
{"name":"a, b","phase":"check","n":-4}
{"name":"a, b","phase":"other","n":7}
{"name":"other","phase":"check","n":9}"#;
        let hit = run(src, data).unwrap();
        assert_eq!(hit["matched"], 2);
        assert_eq!(hit["groups"], 1);
        assert_eq!(hit["top"], serde_json::json!([{"key":"a, b","sum":0}]));
        let miss = run(&src.replace("a, b", "absent"), data).unwrap();
        assert_eq!(miss["only_key"], "absent");
        assert_eq!(miss["matched"], 0);
        assert_eq!(miss["groups"], 0);
        assert_eq!(miss["top"], serde_json::json!([]));

        // Only selected amounts accumulate, but each row must still be well typed.
        let large = r#"{"name":"other","phase":"check","n":9223372036854775807}"#;
        let more = format!("{data}\n{large}");
        assert_eq!(run(src, &more).unwrap()["top"], hit["top"]);
        assert!(run(&src.replace("a, b", "other"), &more).is_err());
        for bad in [
            r#"{"name":"other","phase":"check"}"#,
            r#"{"name":"other","phase":"check","n":"3"}"#,
            r#"{"name":"other","phase":"check","n":0,"n":1}"#,
        ] {
            assert!(run(src, bad).is_err(), "{bad}");
        }
    }

    #[test]
    fn sum_by_size() {
        let data = include_str!("../../examples/files.jsonl");
        let script = include_str!("../../examples/size.mica");
        let a = run(script, data).unwrap();
        assert_eq!(
            a,
            serde_json::json!({
                "rows":6, "matched":4, "groups":3, "input_bytes":data.len(),
                "sum_by":"extension", "value":"bytes", "at_least":{"field":"bytes","value":1024},
                "top":[{"key":"map","sum":8192},{"key":"js","sum":6144},{"key":"css","sum":1024}]
            })
        );
        let other = data.replace("4096", "8192");
        assert_eq!(run(SCRIPT, data).unwrap(), run(SCRIPT, &other).unwrap());
        let b = run(script, &other).unwrap();
        assert_eq!(b["top"][0], serde_json::json!({"key":"js","sum":10240}));
        let empty = run(&script.replace("1024", "8193"), data).unwrap();
        assert_eq!(empty["top"], serde_json::json!([]));
        assert_eq!(empty["matched"], 0);
        let same_key = script.replace(
            "at_least(rows, .bytes, 1024)",
            r#"equals(rows, .extension, "css")"#,
        );
        assert_eq!(run(&same_key, data).unwrap()["top"][0]["sum"], 1984);
        let gate = script.replace(".bytes, 1024", ".n, 1");
        let row = r#"{"n":1,"bytes":-3,"extension":"js"}"#;
        assert_eq!(run(&gate, row).unwrap()["top"][0]["sum"], -3);
        for bad in [
            r#"{"n":0,"extension":"js"}"#,
            r#"{"n":0,"extension":"js","bytes":0.5}"#,
            r#"{"n":0,"extension":"js","bytes":null}"#,
            r#"{"n":0,"extension":"js","bytes":1,"b\u0079tes":2}"#,
            r#"{"n":0,"extension":"js","bytes":9223372036854775808}"#,
            r#"{"n":1,"extension":0,"bytes":4}"#,
        ] {
            assert!(run(&gate, &format!("{row}\n{bad}"))
                .unwrap_err()
                .to_string()
                .contains("row 2"));
        }
        assert!(run(script, r#"{"bytes":2,"bytes":3,"extension":"js"}"#).is_err());
    }

    #[test]
    fn sum_range_and_ties() {
        let script = "r = jsonl.read(run)\ns = jsonl.sum_by(r, .k, .v, 1)\nreturn report(run, s)";
        let row = |k: &str, v: i64| format!("{{\"k\":\"{k}\",\"v\":{v}}}\n");
        let zeros = row("b", 1) + &row("b", -1) + &row("a", 0) + &row("c", -2);
        let report = run(script, &zeros).unwrap();
        assert_eq!(report["matched"], 4);
        assert_eq!(report["groups"], 3);
        assert_eq!(report["top"], serde_json::json!([{"key":"a","sum":0}]));
        let max = row("x", i64::MAX) + &row("x", 1);
        assert!(run(script, &max).is_err());
        let restored = max + &row("x", -1);
        assert_eq!(run(script, &restored).unwrap()["top"][0]["sum"], i64::MAX);
        let min = row("x", i64::MIN);
        assert_eq!(run(script, &min).unwrap()["top"][0]["sum"], i64::MIN);
        let hidden = row("b", 1) + &min + &row("x", -1);
        assert!(run(script, &hidden)
            .unwrap_err()
            .to_string()
            .contains("group sum"));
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
