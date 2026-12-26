//! A local selection produces JSONL. No selected rows enter the job store.
use super::{visit, Text, MAX_INPUT};
use crate::plan::{Kind, Selection};
use anyhow::{ensure, Context, Result};
use serde::{
    de::{Error, IgnoredAny, MapAccess, Visitor},
    Deserializer, Serialize, Serializer,
};
use std::{
    borrow::Cow,
    collections::HashMap,
    fmt,
    io::{BufReader, Read},
};

#[derive(Clone, Serialize)]
#[serde(untagged)]
enum Cell<'a> {
    Text(Cow<'a, str>),
    Int(i64),
}

enum ReadAs<'a> {
    Text(Option<&'a str>),
    Int(Option<i64>),
}

// Output fields come first. A filter either tightens an existing slot or
// adds a private one after the output. Each field is decoded exactly once.
struct Layout<'a> {
    index: HashMap<&'a str, usize>,
    fields: Vec<(&'a str, ReadAs<'a>)>,
}

impl<'a> Layout<'a> {
    fn new(plan: &'a Selection) -> Self {
        let mut fields = Vec::new();
        let mut index = HashMap::new();
        let mut add = |name: &'a str, kind: ReadAs<'a>| {
            if let Some(&i) = index.get(name) {
                fields[i] = (name, kind);
            } else {
                index.insert(name, fields.len());
                fields.push((name, kind));
            }
        };
        for col in &plan.select {
            add(
                &col.field,
                match col.kind {
                    Kind::Text => ReadAs::Text(None),
                    Kind::Int => ReadAs::Int(None),
                },
            );
        }
        if let Some(f) = &plan.filters.at_least {
            add(&f.field, ReadAs::Int(Some(f.value)));
        }
        if let Some(f) = &plan.filters.equals {
            add(&f.field, ReadAs::Text(Some(&f.value)));
        }
        Self { index, fields }
    }
}

impl<'de> Visitor<'de> for &Layout<'_> {
    type Value = Option<Vec<Option<Cell<'de>>>>;

    fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
        f.write_str("an object with the fields selected by the script")
    }

    fn visit_map<M: MapAccess<'de>>(self, mut map: M) -> Result<Self::Value, M::Error> {
        let mut cells = vec![None; self.fields.len()];
        let mut keep = true;
        while let Some(Text(name)) = map.next_key()? {
            let Some(&i) = self.index.get(name.as_ref()) else {
                map.next_value::<IgnoredAny>()?;
                continue;
            };
            if cells[i].is_some() {
                return Err(M::Error::custom(format_args!("duplicate field .{name}")));
            }
            cells[i] = Some(match self.fields[i].1 {
                ReadAs::Int(lower) => {
                    let n = map.next_value::<i64>().map_err(|_| {
                        M::Error::custom(format_args!(
                            "field .{name} must be a signed 64-bit integer"
                        ))
                    })?;
                    keep &= lower.is_none_or(|bound| n >= bound);
                    Cell::Int(n)
                }
                ReadAs::Text(target) => {
                    let Text(s) = map.next_value().map_err(|_| {
                        M::Error::custom(format_args!("field .{name} must be text"))
                    })?;
                    keep &= target.is_none_or(|wanted| s == wanted);
                    Cell::Text(s)
                }
            });
        }
        if let Some(i) = cells.iter().position(Option::is_none) {
            let name = self.fields[i].0;
            return Err(M::Error::custom(format_args!("missing field .{name}")));
        }
        Ok(keep.then_some(cells))
    }
}

pub fn select(input: &mut dyn Read, plan: &Selection) -> Result<Vec<u8>> {
    let layout = Layout::new(plan);
    // Stage only encoded output. A bad last row must not publish a valid prefix.
    let mut output = Vec::new();
    visit(BufReader::with_capacity(32768, input), |line, n| {
        let mut de = serde_json::Deserializer::from_slice(line);
        let row = (&mut de)
            .deserialize_map(&layout)
            .with_context(|| format!("invalid record at row {n}"))?;
        de.end().with_context(|| format!("extra data at row {n}"))?;
        if let Some(cells) = row {
            let names = plan.select.iter().map(|col| &col.field);
            serde_json::Serializer::new(&mut output).collect_map(names.zip(cells))?;
            output.push(b'\n');
            ensure!(
                output.len() as u64 <= MAX_INPUT,
                "output budget exceeded on row {n}"
            );
        }
        Ok(())
    })?;
    Ok(output)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::plan::{compile_local, Local};

    fn rows(script: &str, input: &str) -> Result<Vec<u8>> {
        let Local::Rows(plan) = compile_local(script)? else {
            panic!("expected a local selection");
        };
        select(&mut input.as_bytes(), &plan)
    }

    #[test]
    fn ordered_output() {
        let text = format!("{}中文, \"a\"\n", "x".repeat(140));
        let a = serde_json::json!({"name":text, "n":i64::MAX, "extra":[true]});
        let b = serde_json::json!({"name":"", "n":i64::MIN});
        let input = format!("{a}\n{b}\n{a}");
        let out = rows("jsonl.select(.name: text, .n: int)", &input).unwrap();
        let first = format!("{{\"name\":{},\"n\":{}}}\n", a["name"], i64::MAX);
        let second = format!("{{\"name\":\"\",\"n\":{}}}\n", i64::MIN);
        assert_eq!(out, format!("{first}{second}{first}").as_bytes());
    }

    #[test]
    fn check_every_row() {
        let row = "{\"stage\":\"check\",\"n\":1,\"tool\":\"a\"}\n";
        let other = row.replace("check", "other");
        let low = row.replace(":1", ":0");
        for (i, j) in [
            ("jsonl.equals(.stage, \"check\")", "jsonl.at_least(.n, 1)"),
            ("jsonl.at_least(.n, 1)", "jsonl.equals(.stage, \"check\")"),
        ] {
            let script = format!("{i}\n{j}\njsonl.select(.tool: text)");
            assert_eq!(
                rows(&script, &format!("{other}{row}{low}")).unwrap(),
                b"{\"tool\":\"a\"}\n"
            );
            assert!(rows(&script, &low).unwrap().is_empty());
            for bad in [
                r#"{"stage":"other","n":0}"#,
                r#"{"stage":"other","tool":"x"}"#,
                r#"{"stage":"other","n":1.0,"tool":"x"}"#,
                r#"{"stage":"other","n":0,"tool":null}"#,
                r#"{"stage":"other","n":0,"tool":"x","to\u006fl":"y"}"#,
                r#"{"stage":"other","n":0,"n":1,"tool":"x"}"#,
                r#"{"stage":"check","n":1,"tool":"a"} {}"#,
            ] {
                let err = rows(&script, &format!("{row}{bad}")).unwrap_err();
                assert!(err.to_string().contains("row 2"), "{err}");
            }
            assert!(rows(&script, "").is_err());
        }
        let both = "jsonl.equals(.stage, \"check\")\njsonl.at_least(.n, 1)\njsonl.select(.n: int, .stage: text)";
        assert_eq!(
            rows(both, &format!("{row}{other}{low}")).unwrap(),
            b"{\"n\":1,\"stage\":\"check\"}\n"
        );
    }
}
