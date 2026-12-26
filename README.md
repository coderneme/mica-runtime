**English** · [简体中文](README.zh-CN.md)　 / 　[Quickstart](#quickstart) · [How it works](#how-it-works) · [MCP](#connect-an-agent) · [Benchmarks](#benchmarks) · [Storage](#storage-budgets) · [Roadmap](#roadmap)

# Mica

Mica is a small scripting language for agents. Give it a stream of JSON objects and a few lines of typed code. It checks the script, reads the input once and prints a compact answer. A job that needs a later decision can save its progress and release its worker.

**v0.23.0** · Experimental · [Rust library](#run-inside-a-rust-process) · Local CLI and MCP over stdio · No API key required

**Which file type takes up the most space?** JavaScript has the most files in this [build inventory](examples/files.jsonl). These [two lines](examples/size-short.mica) keep files of at least 1 KiB, add the bytes by extension and return the top three.

```text
jsonl.at_least(.bytes, 1024)
jsonl.sum_by(.extension, .bytes, 3)
```

| Input | Most files | Most bytes |
| --- | --- | --- |
| [Original build](examples/files.jsonl) | js × 2 | **map · 8,192** |
| [One JS file grows by 4 KiB](examples/files-grown.jsonl) | js × 2 | **js · 10,240** |

Both inputs give the same 196-byte [count report](examples/files.mica). The size report catches the change. Swap the fields to total [tool usage](examples/usage.jsonl) or [test time](examples/ci.jsonl) with the same two lines.

## Quickstart

Clone with `git clone https://github.com/coderneme/mica.git` and open the `mica` directory. Use a Unix shell, Rust 1.89+ with Cargo and a C compiler for bundled SQLite. Cargo needs a populated cache or access to its dependencies. The CLI runs independently. The replay examples use Python 3.10+ and its standard library.

```sh
cargo build --release --locked --bin mica
FILES_HOME=$(mktemp -d)
./target/release/mica --home "$FILES_HOME" run examples/size-short.mica < examples/files.jsonl
./target/release/mica --home "$FILES_HOME" run examples/size-short.mica < examples/files-grown.jsonl
./target/release/mica --home "$FILES_HOME" run examples/files.mica < examples/files.jsonl
```

The first two commands report the leading extension by bytes in `top[0]`. The last counts files on the original input with the following [script](examples/files.mica).

```text
rows = jsonl.read(run)
large = jsonl.at_least(rows, .bytes, 1024)
counts = jsonl.count_by(large, .extension, 3)
return report(run, counts)
```

Four files qualify. The counts are **js × 2, css × 1, map × 1**. Each command prints one JSON object with `rows: 6`, `matched: 4` and three entries in `top`. Use **`mica run SCRIPT < input.jsonl`** for a local answer. Errors go to stderr. A bad row yields no partial summary.

**Passing the ranking to another step?** Add `--top-only` to print the `top` array directly. The size query above goes from 213 to 76 bytes including the newline.

```sh
./target/release/mica --home "$FILES_HOME" run --top-only examples/size-short.mica < examples/files.jsonl
```

```json
[{"key":"map","sum":8192},{"key":"js","sum":6144},{"key":"css","sum":1024}]
```

Across [91 comparisons](tests/readme.py), output fell from **16,311** to **4,677** bytes with identical arrays. In **30 cases**, the ranking omitted at least one key. For example, four tools in the [tool log](examples/usage.jsonl) have positive usage. The top three leave out `format, lint`. To check coverage, keep the default report and compare `groups` with the length of `top`.

Use this option with `run` reading data from stdin, with a script file or `-e`. An empty result is `[]`. Mica validates the full summary and checks its size before printing the array. A manifest needs job IDs, so `--manifest` and `--top-only` are mutually exclusive.

The caller supplies a finite stream. Input limits match a stored scan. Reports also share its group and summary limits. The home (default `.mica`) coordinates four scan slots. A new home gets four empty lock files. When reading stdin, `run` leaves no input copy, job or database and never opens a pre-existing job store. A producer that stalls can hold a slot because the deadline is checked between reads. Finish the input before calling when the producer might wait.

**One stream, one final answer.** Write one `jsonl.` call per line. Use any number of `at_least` and `equals` filters in any order, one per field. For a ranking, finish with `count_by` or `sum_by`. For one known key, use `count_value` or `sum_value`. A single call counts the tool whose name includes a comma.

```sh
./target/release/mica --home "$FILES_HOME" run -e 'jsonl.count_value(.tool, "format, lint")' < examples/usage.jsonl
```

There is one match in the [log](examples/usage.jsonl). The comma inside quotes is part of the name. Short queries read the supplied input implicitly. For individual rows, finish with [`select`](#when-the-next-step-needs-individual-rows). Use the full form for `await` or `ci.*`. Keep one form per script. Compare the two-line sum with this [full script](examples/size.mica) using `mica check`. The plans match.

```text
rows = jsonl.read(run)
large = jsonl.at_least(rows, .bytes, 1024)
sizes = jsonl.sum_by(large, .extension, .bytes, 3)
return report(run, sizes)
```

**Want to keep the result?** Continue in the same shell. `submit` gives the job an ID and saves its summary in SQLite. Use it for any script with `await`. The CLI rejects `await` in `run` before reading stdin, even if the filter would match nothing.

```sh
mica_files() { ./target/release/mica --home "$FILES_HOME" "$@"; }
mica_files init
cp examples/files.jsonl "$FILES_HOME/inputs/"
mica_files check examples/files.mica
mica_files submit sizes files.jsonl --script examples/files.mica
```

Look for `"state":"done"` and `summary.top`. The [reader](src/stream/records.rs) skips unselected values. A group owns one string and either a 32-bit count or a 128-bit accumulator for signed sums. The summary reports the chosen fields, the filter, and the number of matching rows and distinct groups **before** the top K cut.

* `jsonl.read(run)` reads one object per line from the input supplied by the host. A selector is a dot followed by an ASCII identifier of up to 40 characters, starting with a letter or underscore.
* Use either filter, both or neither. `jsonl.at_least` compares a signed 64-bit integer to an inclusive lower bound. `jsonl.equals` compares text. Repeat either operation on different fields. A row must satisfy every condition. For each operation, the plan and report omit unused filters, keep one condition as an object and list multiple conditions in field-name order. The original 30 exercises still use the smaller subset.
* `jsonl.count_by` groups by a nonblank text field (up to 128 UTF-8 bytes, no control characters). Pick 1–20 groups. Ties go to the lexically smaller key.
* `jsonl.sum_by(stream, .key, .value, k)` adds a signed 64-bit integer per matching row. Rank by descending sum, then ascending key, with the same key and K limits as `count_by`. The output records `sum_by` and `value`. Each entry in `top` has a key and a sum. All final group sums must fit a signed 64-bit integer, including groups outside the ranking. A large intermediate sum may cancel out.
* A filter can read the same integer that you sum. A row contributes to `matched` even if the addend is zero. With `await`, matching rows whose values cancel still cause a wait. An empty selection finishes locally.
* The [checker](src/plan.rs) rejects incompatible field uses before scanning. Each selected field must occur exactly once with the right type on **every** row, including filtered rows. The scanner reports the first invalid row.
* For a second example, use `.duration_ms`, `7` and `.status` on [ci.jsonl](examples/ci.jsonl). The [same three operations](tests/acceptance.py) count four failures and one pass.

### Which tools took at least 50 ms during checks?

In the [tool log](examples/usage.jsonl), four rows belong to the check stage and five lasted at least 50 ms. Only **three** meet both conditions. This [five-line script](examples/slow-checks.mica) reads the eight rows once.

**Skip the script file for a one-off query.** Pass the entire Mica program as one argument with `-e` or `--code`. Keep the line breaks. Standard input carries the JSONL data.

```sh
query='rows = jsonl.read(run)
checks = jsonl.equals(rows, .stage, "check")
slow = jsonl.at_least(checks, .duration_ms, 50)
tools = jsonl.count_by(slow, .tool, 5)
return report(run, tools)'
./target/release/mica check --code "$query"
./target/release/mica --home "$FILES_HOME" run -e "$query" < examples/usage.jsonl
```

Already have the file? `./target/release/mica --home "$FILES_HOME" run examples/slow-checks.mica < examples/usage.jsonl` prints the same JSON. Choose one source. Both forms use the same checker and the same 4,096-byte UTF-8 limit. Arguments may appear in shell history or process listings. Use a file for private scripts. The `--script` option on `submit` and `batch` still takes a path.

`format, lint`, `lint` and `test` appear once each. Change the count to `jsonl.sum_by(slow, .tool, .units, 5)` to add units. Both conditions also work with `count_value` and `sum_value`.

The [reader](src/stream/records.rs) checks every selected column, even when the first condition fails. It can use one text value for both a comparison and a group key, or one integer for both a lower bound and a sum. Reversing the filters gives the same plan and summary. A [stored retry](tests/acceptance.py) still requires the original script text.

| Rows matched | Text alone | Minimum alone | Both |
| --- | ---: | ---: | ---: |
| js files of at least 4,096 bytes | 2 | 2 | 1 |
| Check stage events of at least 50 ms | 4 | 5 | 3 |
| Failed tests of at least 100 ms | 4 | 4 | 3 |

Run `python3 examples/filters.py` to [compare both orders with Python](examples/filters.py). The test input adds one passing 9,000 ms attempt to [ci.jsonl](examples/ci.jsonl). The [three comparisons](evidence/filters.json) are separate from the 30 practice questions. Four variants on each input now pass the source directly, removing 12 writes to one temporary script file.

**Already inside Python?** Keep the [function](examples/count_filtered.py) in that process for these inputs. If each query starts a command, [compare the two launch costs](#one-command-or-a-function-call).

**Already using jq?** Its ranking takes 85 bytes on this input. [See what 19 more bytes tell you](#when-five-names-hide-a-sixth).

### Did the slow call cost anything?

A host wants to review a `test` call only if it happened during `check`, lasted at least 50 ms **and** cost at least one unit. The [log](examples/usage.jsonl) has a slow call and a paid call. Are they the same one?

```text
jsonl.equals(.stage, "check")
jsonl.at_least(.duration_ms, 50)
jsonl.at_least(.units, 1)
jsonl.count_value(.tool, "test")
```

| Charge assignment | 62 ms call | 40 ms call | Slow calls | Paid calls | Same call | Host decision |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| Original | 0 | 5 | 1 | 1 | 0 | Clear |
| Move the five units | 5 | 0 | 1 | 1 | 1 | Review |

The [existing helper](examples/count_filtered.py) produces identical separate reports for these two logs. Neither report preserves which call had both properties. The [script](examples/paid-check.mica) checks one row at a time. The host requests review when `Program::matched` returns a positive count. An error leaves the decision open, even if an earlier row matched.

```sh
./target/release/mica --home "$FILES_HOME" run examples/paid-check.mica < examples/usage.jsonl
python3 examples/paid_check.py
```

The [replay](examples/paid_check.py) checks both decisions against a direct Python function and two consecutive Mica scripts. A single script skips the 86 bytes of intermediate JSONL on each log. A ninth row missing `units` stops it without output.

**What would the agent need to send?** In this [handwritten example](evidence/paid-check.json) the host keeps all 490 input bytes. For the original log, count the 195-byte question, tool instructions, answer and six-byte host reply in UTF-8. Python needs 439 bytes on first use and Mica 546. With instructions already available, the totals are 356 and 323. The Python function expects valid parsed rows. Keep it when the rule is fixed. These are byte counts for two particular answers. No model ran.

### When the next step needs individual rows

A build tool needs just the path and size of every file of at least 1,024 bytes. Send it the matching rows from the [build inventory](examples/files.jsonl).

```text
jsonl.at_least(.bytes, 1024)
jsonl.select(.path: text, .bytes: int)
```

```sh
./target/release/mica --home "$FILES_HOME" run examples/paths.mica < examples/files.jsonl
./target/release/mica --home "$FILES_HOME" run examples/slow-tools.mica < examples/usage.jsonl
```

The [first script](examples/paths.mica) prints four rows. Reverse the input and the first path becomes `app.js.map`. Append the original first row again and the receiver gets five rows. A sum by path still has four groups and gives byte-identical summaries in both directions.

```jsonl
{"path":"app.js","bytes":4096}
{"path":"app.css","bytes":1024}
{"path":"vendor.js","bytes":2048}
{"path":"app.js.map","bytes":8192}
```

The [second script](examples/slow-tools.mica) keeps tool calls lasting at least 50 ms. The receiver gets two separate `build` events at 130 and 70 ms. Both scripts emit one JSON object per match in input order, keeping only the fields listed.

**When can the next step use the result?** End a short query with `jsonl.select` and at least one distinct column. Each projected or filtered field must occur exactly once on every row, even on rows that will be skipped. Use `text` for strings and `int` for signed 64-bit integers. Paths can exceed the 128-byte grouping key limit within the 16 KiB input line limit. Empty input fails. A valid input with no matches succeeds with zero bytes.

The [reader](src/stream/select.rs) makes one pass and stages encoded output in memory, delivering at most 32 MiB. Even the first row waits for validation to finish. A bad row leaves stdout empty. A write can still fail, so check the exit status before consuming the result. Use `check` or `run` with stdin. Selections are unavailable with `--top-only`, manifests, stored jobs or MCP.

**Which tool fits?** For trusted input the short jq command suffices. In an existing Python process, call the [function](examples/project_rows.py) directly. For a new process that needs field checks, compare Mica with a jq expression that collects the selected rows first.

```sh
jq -c 'select(.bytes >= 1024) | {path,bytes}' < examples/files.jsonl
python3 -S -B examples/project_rows.py files < examples/files.jsonl
python3 examples/handoff.py --jq
python3 examples/select_rows.py
python3 examples/select_rows.py --compare
```

The last three commands use local jq. In the [original comparison](evidence/handoff.json), streaming Python and field-checking jq both wrote a line before detecting the error on row two. The [local receiver](examples/handoff.py) discarded it. Collecting matches in jq with `[inputs | …][]` before emitting any gives the same result as Mica on [all 18 fixtures](evidence/select-rows.json). Both delivered all 10 valid cases correctly and wrote zero bytes on the 8 invalid cases. The comparison uses small integers. Numeric range, type checks and handling of duplicate fields can differ.

**How long until the receiver has checked the output?** Median milliseconds over four rounds, including opening prepared files, running the script, buffering and checking every row. The first four methods start fresh processes. The last calls the same Python function in a running process.

| Input rows | Mica | jq | Staged jq | Fresh Python | Warm Python |
| --- | ---: | ---: | ---: | ---: | ---: |
| Files · 6 | 6.274 | 6.413 | 5.971 | 23.956 | 0.425 |
| Files · 1,536 | 8.386 | 11.094 | 12.370 | 29.794 | 5.477 |
| Events · 8 | 6.668 | 6.244 | 6.214 | 25.107 | 0.417 |
| Events · 2,048 | 9.398 | 13.784 | 15.605 | 34.484 | 7.370 |

The [driver](examples/select_rows.py) and [individual measurements](evidence/select-cost.json) use macOS arm64, Mica 0.22.0, jq 1.7.1 and Python 3.14.4. Larger inputs repeat each file 256 times. The largest output is just 45,056 bytes. A warm Python function won all four comparisons. On the original tiny files staged jq was also slightly faster than Mica. Four rounds cannot establish agent authoring time, correction costs, model savings or real tool performance. Peak RSS covers only the child.

### Run inside a Rust process

A long-running Rust application can [compile a script once](src/lib.rs) and reuse it. Name the dependency `mica` in the host's Cargo.toml and point it at your checkout.

```toml
[dependencies]
mica = { package = "mica-runtime", path = "../mica" }
```

The package name remains `mica-runtime`. Existing projects can keep their dependency and `use mica_runtime::Program;`.

```rust
use mica::Program;

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let program = Program::compile(
        "jsonl.at_least(.bytes, 1024)\njsonl.select(.path: text, .bytes: int)"
    )?;
    let input = br#"{"bytes":4096,"path":"app.js","extension":"js"}"#;
    let rows = program.run(&input[..])?;
    assert_eq!(rows, b"{\"path\":\"app.js\",\"bytes\":4096}\n");
    Ok(())
}
```

Each call has its own input reader, counters and output. A failed call returns an error and leaves the program reusable. A report includes its trailing newline. A selection returns JSONL, including zero bytes for no matches. Supply finite input and bound concurrency in the host. The library keeps the scanner limits and uses no CLI home, shared scan slots or job database. Scripts with `await` need a stored job. The current interface is for Rust. It has no Python binding.

**How much time goes into the work itself?** Start with JSONL bytes in memory. Stop when the encoded rows are ready. The [Rust host](examples/embedded.rs) and [Python host](examples/embedded.py) each time calls inside their own process. Median microseconds over four rounds on macOS arm64, with Python 3.14.4 and a release build.

| Rows | Compile + run | Reuse Mica | Python | Direct Rust |
| --- | ---: | ---: | ---: | ---: |
| Files · 6 | 4.94 | 4.73 | 19.75 | 1.98 |
| Files · 1,536 | 769.48 | 732.19 | 4,104.33 | 366.96 |
| Events · 8 | 6.23 | 6.42 | 20.52 | 2.40 |
| Events · 2,048 | 1,025.19 | 1,025.65 | 5,064.90 | 450.37 |

The [raw times](evidence/embedded.json) include a 120 µs first compile and run on six files. Reusing a program did not consistently win over compiling on each call. For a fixed task a typed Rust loop was quickest. Embedding lets the host change the script without rebuilding that loop. Mica also validates the stream and computes its digest. The direct functions implement only the fixture task. All methods produced the same bytes as the CLI and the expected rows on these valid inputs.

```sh
cargo build --release --locked --bin mica
cargo build --release --locked --example embedded
python3 examples/embedded.py
```

These intervals exclude process startup, file I/O, calls across languages, the caller's checks and writing the script. The larger inputs repeat the originals 256 times. For a different measurement that starts a new command and includes the receiver, see [ordered delivery](#when-the-next-step-needs-individual-rows).

### Should an agent write a new rule?

If a function already takes the size limit, pass it a number. If the host accepts scripts, it can change the whole rule without a rebuild. For example, count JavaScript files of at least 8 KiB. Clear the build when none qualify, request review for one and suggest a split for two or more.

```rust
let rule = Program::compile(
    "jsonl.at_least(.bytes, 8192)\njsonl.count_value(.extension, \"js\")"
)?;
let decision = match rule.matched(&input[..])? {
    0 => "clear",
    1 => "review",
    _ => "split",
};
```

The [Rust host](examples/decision.rs) clears the [original build](examples/files.jsonl), reuses the rule on a [larger app.js](examples/files-grown.jsonl) and requests review. Lower the limit to 2 KiB on that same build and vendor.js qualifies too. The host suggests a split. It installs a new rule only after a successful run. A bad field returns an error and leaves the last rule available.

`Program::matched` gives the host the report's count before ranking. It saves the host a JSON decode. Mica still validates and encodes the complete report. A top-one report may match many rows. For `jsonl.select` use `run` to get the rows.

| Starting input | Rust function | Python function | Mica + decode report | Mica matched |
| --- | ---: | ---: | ---: | ---: |
| JSONL bytes | 3.63 | 31.71 | 17.25 | 19.65 |
| Parsed records | 0.13 | 2.81 | 18.67 | 16.50 |

Median **µs for all three decisions** over four rounds on macOS arm64. Each process starts with six rows in memory and ends with the host's decisions. The functions take a number. Mica compiles twice and reuses once. On parsed records the host converts the two needed fields back to 194 bytes of JSONL on every call. The original files are 303 bytes each. The smallest Rust times approach clock resolution. The [samples](evidence/decision.json) show no consistent speedup from the count interface. No startup, agent writing time or external actions are included. [Python](examples/decision.py) runs in its own process.

```sh
cargo build --release --locked --bin mica
cargo build --release --locked --example decision
python3 examples/decision.py
```

### Does a shorter script mean less text overall?

**For the file question, Mica needs 65 bytes of code and 1,091 bytes for the full exchange.** The jq answer takes 131 bytes and the full exchange takes 835. We assume the writer knows jq and Python and needs a Mica syntax guide. Try the [shorter handout](examples/brief.py) without an answer key.

```sh
python3 examples/brief.py file-size
python3 examples/brief.py --follow-up tool-units
python3 examples/brief.py --tool jq file-size
python3 examples/brief.py --tool python file-size
```

The first command prints the instructions, result format and original inventory. The second assumes the instructions are still available and sends only the new question and tool log. Drop `--follow-up` for a fresh conversation. The new guide keeps all five calls in 330 bytes, down from 620. The [original exercises](examples/question.py) and [their hashes](evidence/answer-limits.json) stay unchanged.

Both questions ask for the three largest sums, breaking ties by ascending key. Each header includes the same output contract. Add 94 bytes for the file question and framing, 303 for the inventory and 76 for the compact verified array sent back by the host. The tool question adds 84, 490 and 73 bytes respectively.

| Method | Header | File answer | Tool answer | Files alone | Two fresh | Two shared |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Mica | 553 | 65 | 57 | 1,091 | 2,348 | 1,795 |
| jq | 231 | 131 | 118 | 835 | 1,831 | 1,600 |
| Python | 266 | 240 | 232 | 979 | 2,124 | 1,858 |
| Existing function | 349 | 27 | 19 | 849 | 1,864 | 1,515 |

The [breakdown](evidence/brief-cost.json) counts UTF-8 bytes. For an existing [Python function](examples/sum_three.py), the file answer can be just `["extension","bytes",1024]` and a newline. The host must already provide that function. Reusing instructions across the two questions puts Mica 63 bytes below writing two Python scripts and 195 above jq. Only newly transmitted text counts here. A model provider may process history again or price it differently.

**One error can change the comparison.** Type `.byte` instead of `.bytes` on line two. Mica rejects the row with empty stdout. The hand-written mistake takes 64 bytes. Following the scoring rule, the host sends just the category `invalid` and a newline, another 8 bytes. The table already includes the corrected 65 bytes. The first exchange grows from 1,091 to 1,163 bytes. The host keeps the 81-byte diagnostic locally. If the next answer succeeds immediately, the shared total becomes 1,867 bytes.

Run `python3 examples/brief_cost.py` with local jq to [reproduce the comparison](examples/brief_cost.py). All four fixed hand-written methods matched the [independent answers](examples/tasks.py) on six inventory inputs and four tool inputs, including ties and empty results. Only the original inputs count toward exchange sizes. The jq `-s` option loads each small fixture in memory. These cases use valid records with small integers. No model calls, first-try accuracy, generation tokens, elapsed time or cost measurements.

### Check your own answer

**Try a question before looking at the answer.** This [exercise](examples/question.py) prints the syntax needed for the 30 exercises, one question and its original JSONL. It needs only Python 3.10+ and loads neither the answer key nor a Mica binary.

```sh
python3 examples/question.py tool-units
```

Save your script as `answer.mica`. After building Mica, check it on the original and additional inputs. Replace `tool-units` in both commands with any [question ID](examples/tasks.json).

```sh
python3 examples/check_answer.py --vary tool-units < answer.mica
```

You can also run the [offline checker](examples/check_answer.py) on the first reference script with the default samples.

```sh
python3 examples/check_answer.py file-size < examples/size.mica
```

The checker runs the script on two or three small inputs and compares `top` with an independent [Python answer](examples/tasks.py). Exit **0** means the ranked entries and values matched on those inputs. Exit **1** means a mismatch. Look for `first_top_difference` and append `added_rows` to the named input to reproduce it. Exit **2** means the check could not run. The JSON reports differences in statistics such as `matched` separately. Neither variable names nor query metadata decide the result.

**Read the statistics even on exit 0.** In `file-all`, dropping the small SVG changes `matched` and `groups`. The two most common extensions still have the same counts.

### When the wrong name passes

How often was `cart` skipped? In the [original log](examples/cart-passed.jsonl) it passed or failed every time. All three default inputs return an empty list for both `cart` and the typo `card`. Try this script with the optional **`--vary`** check. It exits with code 1.

```sh
python3 examples/check_answer.py --vary test-missing <<'MICA'
rows = jsonl.read(run)
selected = jsonl.equals(rows, .status, "skipped")
out = jsonl.count_value(selected, .signature, "card")
return report(run, out)
MICA
```

The checker appends one skipped `cart` row from [six.jsonl](examples/six.jsonl) to the original input. It expects `[{"key":"cart","count":1}]` and gets `[]`. Replace `card` with `cart` to pass.

**11 of 30 questions** had the same expected list on every default input. Only for those questions, `--vary` tries existing rows from the same family in question order and keeps the first one that changes the Python answer. The submitted script has no say in the choice. Each question now has at least two distinct expected lists. A script can still pass by accident. In `file-exact`, even the added `vendor.js` row has the js extension, so dropping the extension check still works.

### Can a top-four script pass a top-three question?

Yes. In the original file inventory, only three extensions reach 1,024 bytes. Changing 3 to 4 still passes the historical `--vary` check. With `--verify`, one extra 8,193-byte file named `demo.wasm` exposes the fourth entry. The following example exits with code 1.

```sh
python3 examples/check_answer.py --verify file-size <<'MICA'
jsonl.at_least(.bytes, 1024)
jsonl.sum_by(.extension, .bytes, 4)
MICA
```

Change 4 back to 3 to pass. Equivalent scripts earn the same result. Only keys, values and their order decide the grade. The original 30 questions and 91 inputs under `--vary` stay fixed. The seven extra cases bring `--verify` to 98 inputs. Each question still earns one score.

We raised the limit by one on each of the 20 questions that request a ranking. The original input distinguished 9 changes, extensions caught 2 more, and the new inputs caught 7. For `test-time` and `test-count`, top three and top four are equivalent given the three allowed statuses. Other JSONL datasets can have more statuses.

```sh
python3 examples/answer_limits.py
python3 examples/jq_tasks.py --verify
python3 examples/attempts.py
```

The first command [checks the limits](examples/answer_limits.py) and records [handout and input hashes, added rows and differences](evidence/answer-limits.json). The second needs local jq. Fixed queries using jq 1.7.1 and the Mica reference scripts matched the Python answers on all 98 inputs. The third command demonstrates [accounting with synthetic records](examples/attempts.py). It makes zero model calls.

**How to read a score.** Only the original input appears in the handout. The other fixtures are public checks. An independent holdout needs separately written questions excluded from development and reported separately. Practice results cannot establish performance on unseen work.

- Start a fresh session per question. Fix model version, sampling, system instructions, tool access, question and original input. Record any language-specific guidance and examples as part of the input cost.
- The first script must pass every input for that question. No answer, invalid scripts and wrong results all count as first-attempt failures. Allow at most one correction, sharing only the first error category. Keep the initial score. Suspend scoring on a checker failure.
- Measure from receiving the question through checking the answer. Sum input and output tokens, elapsed time and cost across both attempts. Failed attempts are already in the total. Divide all costs by the final number of correct answers. Missing telemetry or a zero denominator leaves the corresponding metric `null`.

### Compare the same 30 questions with jq

Try the [opening size question](examples/size.mica) in jq. Both scripts put `map` first at 8,192 bytes.

```sh
jq -nc 'reduce (inputs | select(.bytes >= 1024)) as $r ({}; .[$r.extension] += $r.bytes)
| to_entries
| sort_by(-.value, .key)[:3]
| map({key, sum: .value})' < examples/files.jsonl
```

The [fixed jq programs](examples/jq_tasks.py) and Mica reference scripts matched the [Python answers](examples/tasks.py) on **91 task and input pairs**. The original 80 remain unchanged. The [recorded results](evidence/jq-tasks.json) include the 11 extra rows, each standalone jq query and every ordered list. With jq 1.7.1 on PATH, run `python3 examples/jq_tasks.py` to reproduce the jq results. The daily Mica checks need no jq.

The comparison covers the keys, order and values in `top` on small, valid inputs. It includes negative totals, ties, a name containing a comma and a group whose sum is zero. The 22 ranked jq queries specify both sort directions. Mica supplies that ordering. The eight named counts need no sorting in either language. These examples do not measure validation on other inputs, model accuracy or token cost.

### Find a field typo before reading data

Run `mica check SCRIPT` to check the program without an input file. Suppose line 3 of the [size script](examples/size.mica) reads `sizes = jsonl.sum_by(large, .extension, bytes, 3)`. The CLI exits with code 1 and writes this object to stderr.

```json
{"error":"line 3, argument 3 (value to sum) needs a leading dot"}
```

Change `bytes` to `.bytes`. The stream counts as argument 1 and the group key as argument 2. Blank lines and comments count toward the line number. The same message appears in the [MCP tool error](tests/acceptance.py) before the job is created. A nested selector such as `.data.bytes` needs a top-level field instead.

### Why can a checked script still be missing a field?

`check` can spot a missing dot. Without a field declaration, a misspelling like `.byte` can pass the CLI check. Drop the last letter of the sum field in the [size query](examples/size-short.mica).

```sh
size='jsonl.at_least(.bytes, 1024)
jsonl.sum_by(.extension, .byte, 3)'
./target/release/mica check -e "$size"
./target/release/mica --home "$FILES_HOME" run -e "$size" < examples/files.jsonl
```

The last command exits with code 1 and empty stdout. The error on stderr names the input row and the selector requested by the script.

```json
{"error":"invalid record at row 1: missing sum field .byte at line 1 column 47"}
```

Check the [inventory](examples/files.jsonl) and change `.byte` to `.bytes` on the second line. Here `row 1` identifies the input row and `column 47` marks the end of that JSON object. Even rows that fail a filter need all selected fields. Both script forms share the [reader](src/stream/records.rs).

Run `python3 tests/readme.py Walkthrough.test_missing_fields` to [check](tests/readme.py) all 67 selector positions in the 30 short queries. Appending `_x` to one position at a time produced 67 errors naming the missing selector and its role. Whether an agent can use that information to correct the script remains unmeasured.

**Does the host know the field names?** In Rust, `Program::compile_for(source, lookup)` checks each JSONL selector before input is opened. The lookup maps a name without the dot to `Some(FieldType::Int)`, `Some(FieldType::Text)` or `None`. A [FieldError](src/plan.rs) identifies the line, argument, name and types. The lookup runs only during compilation. Use `Program::compile` for unknown input layouts or CI scripts.

Run `cargo run --locked --example field_check` for a [host that checks a proposed rule](examples/field_check.rs). It catches a misspelled field before reading the log. A small public example catches a 51 ms cutoff where 50 ms should count. If the log itself lacks a required field, the host holds the decision and keeps the data error local. These examples cannot establish that a rule works on every input.

### Can a negative adjustment change the leader?

Run this script on [tool usage](examples/usage.jsonl). Keep rows with at least −2 units, sum by tool and return the top two.

```text
rows = jsonl.read(run)
selected = jsonl.at_least(rows, .units, -2)
totals = jsonl.sum_by(selected, .tool, .units, 2)
return report(run, totals)
```

**lint leads 9 to 8.** The lower bound includes the −2 adjustment to `build`. Change it to `-1` and **build leads 10 to 9**. The last argument of `count_by` or `sum_by` controls how many groups to return. Put `-2` there on line 3 and the checker reports `line 3, argument 4 (limit) must be an integer from 1 to 20`.

### Which tests were skipped?

A run with no failures can still have skipped tests. This [four-line script](examples/skipped.mica) reads only the status and the name.

```text
rows = jsonl.read(run)
skipped = jsonl.equals(rows, .status, "skipped")
tests = jsonl.count_by(skipped, .signature, 5)
return report(run, tests)
```

```sh
mica_files run examples/skipped.mica < examples/ci.jsonl
```

The [sample](examples/ci.jsonl) has one skip, `e2e`. Try the same question on the build inventory. Select `.extension, "js"` and group by `.path` to get `app.js` and `vendor.js`, once each.

`jsonl.equals` takes a JSON string of up to 128 UTF-8 bytes after decoding. It compares the decoded text exactly, including case and spaces. An empty string is valid. The same text field can also serve as a grouping key if every value meets the key rules. The summary keeps the field and the value in `equals` so a later reader knows what matched.

### Was `publish` skipped?

Six [test names](examples/six.jsonl) tie for five places. The list ends with `login`. Swapping the sixth name from `publish` to `preview` leaves the entire summary unchanged. A missing name in a partial ranking can mean **unknown**.

For `jsonl.count_by`, subtract the length of `top` from `groups` to count the missing groups. Subtract the sum of the counts in `top` from `matched` to count the omitted rows. The [client](examples/reuse.py) shows the coverage when the list is partial. The missing names require the input.

For a known key, [count that value](examples/publish.mica) before ranking can hide it.

```text
rows = jsonl.read(run)
skipped = jsonl.equals(rows, .status, "skipped")
hits = jsonl.count_value(skipped, .signature, "publish")
return report(run, hits)
```

```sh
mica_files run examples/skipped.mica < examples/six.jsonl
mica_files run examples/publish.mica < examples/six.jsonl
```

The second result has `only_key: "publish"`, `matched: 1` and one group. On a miss the summary keeps `only_key`, with zero matches, zero groups and an empty `top`. With `await`, only a match for that key triggers a wait. The key must be a JSON string that meets the grouping rules above. For the build inventory, `jsonl.count_value(large, .extension, "css")` counts the one CSS file that reached 1 KiB.

### How many units did `test` use during checks?

**5 units.** The [log](examples/usage.jsonl) has two matching rows with 0 and 5 units. A later adjustment of −5 brings the overall total to 0. Keep the stage in the query to answer the original question.

```text
jsonl.equals(.stage, "check")
jsonl.sum_value(.tool, .units, "test")
```

```sh
mica_files run --top-only examples/test-units.mica < examples/usage.jsonl
```

The [full script](examples/test-units.mica) returns `[{"key":"test","sum":5}]` with this option. In `jsonl.sum_value(stream, .key, .amount, "name")`, the last argument names the one key to keep before accumulating. Use the same JSON string rules as `count_value`. Both filters are available. With no other text condition, `equals` on the key followed by `sum_by` with a limit of 1 also works.

| Synthetic question | Across all rows for that key | Within the requested scope |
| --- | ---: | ---: |
| Bytes of `map` files in package `web` | 8,212 | 8,192 |
| Units for `test` in stage `check` | 0 | 5 |
| Time spent on failed `auth` attempts | 95 ms | 80 ms |

**Zero and missing lead to different decisions.** The default summary keeps `only_key`. Three matching amounts of 0, 5 and −5 give one group with sum 0. A script with `await` waits for a reply. With no matches, `top` is empty and the job finishes locally. All selected columns still have to be valid on every row.

A complete ranking also lets the caller look up the key. In two 41-row inventories, `map` ranks 21st within `web`, and `web` ranks 21st among packages with `map` files. Changing just one file from 7 to 8 bytes leaves both top-20 reports byte-for-byte unchanged. The exact query returns 7 and 8.

Run `python3 examples/named_sum.py` to reproduce [seven examples](evidence/named-sum.json) with a [Python loop](examples/named_sum.py) as the reference. These cases are separate from the 30 exercises. Their shared syntax guide stays fixed for comparison.

### One script, several files

To return several results at once, use the same JSON list as `batch`. Here two callers want a count of the same file. Continue in the shell above.

```sh
printf '%s\n' '[{"id":"one","input":"files.jsonl"},{"id":"two","input":"files.jsonl"}]' > "$FILES_HOME/list.json"
mica_files run examples/files.mica --manifest "$FILES_HOME/list.json"
```

Expect `input_scans: 1` and two entries in `items`, each with its own `id`, `input` and `summary`. Mica takes one scan slot, reads each distinct filename in `inputs/` once and returns results in list order. A failed scan produces no output on stdout. IDs belong to this call only. Reusing a stored ID has no effect on that job.

You can start with just a home and its `inputs/` directory. The command creates lock files and checks the total size of the inputs. It reads the limit from an existing format 3 database in read-only mode or uses 256 MiB when no database exists. It never creates a database. Use `batch` for scripts with `await` or when you need to reopen the results later.

### When to keep a decision

A build needs an exception review if any single JavaScript file reaches 8 KiB. Only `app.js.map` meets the size cutoff in the original inventory. Its extension is `map`, so the build clears the check. Grow `app.js` from 4 KiB to 8 KiB and the host gets a question. For an immediate decision use two lines.

```text
jsonl.at_least(.bytes, 8192)
jsonl.count_value(.extension, "js")
```

The [waiting script](examples/review.mica) checks the same condition. The host owns the input. Mica saves the summary and request ID. Each command exits normally. A later process finds the request with `pending --details`. The [local reviewer](examples/review.py) chooses to split or allow the same large file in two independent jobs. Each first `resolve` commits. Replaying the same reply returns `committed: false`. Finally `show` reads back the decision. No model or build action runs.

**If you already have the answer, call a function.** For the split case, a Python function and a single Mica command took 0.036 and 6.566 ms respectively. With recovery, five commands to submit, rediscover, resolve, replay and read took a median 35.512 ms including the retry. The repeated reply command alone took 6.181 ms. The database retained 28,672 bytes. The guarantee covers one local reply commit. The host still owns deduplication of external actions.

Run `python3 examples/review.py` to check the outcomes. Add `--measure` for the [four rounds](evidence/review.json). Inputs were prepared in advance. No human delay is included. RSS covers child processes only.

### Pick up a reply after a restart

For a stored job, replace the final line with these two to hand the summary to the caller. A zero count finishes locally. The caller chooses whether to consult a person, a rule or a model.

```text
reply = await llm.analyze(counts)
return report(run, counts, reply)
```

![Mica — small scripts for agents. At restart, 37 jobs are complete and 63 are waiting.](docs/assets/restart.svg)

The following CI demo saves 37 replies, exits normally and retries all 100.

```sh
python3 examples/replay.py
```

```text
Submit    100 jobs  /  4 scan slots
Stop      37 committed  /  clean exit
Restart   37 preserved  /  63 waiting
Replay    100 replies  /  63 new commits  /  0 duplicate commits
Finish    100 done  /  0 waiting
```

[Read the demo](examples/replay.py) · [Recorded output](evidence/replay.txt) · [Check the recovery test](tests/acceptance.py)

The demo creates a temporary database and 100 job IDs from one tiny fixture. The four slots are the initial grant. One worker scans that single file. The demo removes its input copy, saves 37 replies and closes the server's standard input. After a clean exit, it starts a second process and checks **which IDs** commit on replay. The temporary directory is cleaned up on exit.

See [100 independent reports](#100-independent-reports) to check that each reply reaches the right job.

**Should the caller regenerate all 100 replies?** [Check what is still waiting](#resume-only-the-remaining-jobs) before computing a new answer. A local replay can be free of duplicate commits even when the caller did the same work twice.

**What if the process exits unexpectedly?** A separate v0.3.1 [storage trial](scripts/storage_trial.py) tested a failed database write and an abrupt exit. The [recorded run](evidence/storage.json) recovered the 37 committed answers, retried the remaining 63 and verified every answer. The quickstart runs only the clean restart.

The guarantee covers committed answers in one local database. Your caller still owns model requests, retries, billing and any side effects outside Mica.

## Triage your first run

**Which failure repeats most often? Which one costs the most test time?** The [six-row fixture](examples/ci.jsonl) gives different answers.

Run the following blocks in order in the same shell. The helper points every command at a fresh directory. Keep the printed path if you want to inspect the database later.

```sh
MICABIN=./target/release/mica
MICA_HOME=$(mktemp -d)
mica_demo() { "$MICABIN" --home "$MICA_HOME" "$@"; }
mica_demo init
cp examples/ci.jsonl "$MICA_HOME/inputs/"
mica_demo submit demo ci.jsonl
```

Look for `"state":"waiting"`, a `request` key and `summary.top`. Four failures fall into three groups.

| Failure signature | Failures | Total time |
| --- | ---: | ---: |
| `cache-timeout` | **2** | 1,560 ms |
| `db-unavailable` | 1 | **2,100 ms** |
| `fixture-missing` | 1 | 41 ms |

The submit process has already exited. Read the saved request, supply a conclusion and deliberately send it twice.

```sh
REQUEST=$(mica_demo show demo | python3 -c 'import json,sys; print(json.load(sys.stdin)["request"])')
ANSWER='Check cache-timeout first. It failed twice.'
mica_demo resolve demo "$REQUEST" "$ANSWER"
mica_demo resolve demo "$REQUEST" "$ANSWER"
```

```json
{"committed":true,"id":"demo","state":"done"}
```

```json
{"committed":false,"id":"demo","state":"done"}
```

The second attempt succeeds without another write to the answer. A different answer for the same completed request returns a conflict.

Now rank the same input by cumulative time. [This script](examples/summary.mica) can finish locally, so the job goes straight to `done` with `db-unavailable` first.

```sh
mica_demo check examples/summary.mica
mica_demo submit slow ci.jsonl --script examples/summary.mica
```

### Can one scan answer both questions?

**Five tests fail twice. A sixth fails once and takes 8,000 ms.** The most frequent group in [these 11 rows](examples/rare-failure.jsonl) is `cache-timeout` after breaking ties by name. It took 413 ms in total. The default top five omit `schema-migration`, the group with the highest total.

Use [leaders.mica](examples/leaders.mica) to keep both answers. Pass the script source to MCP, or pass `--script examples/leaders.mica` to `submit` or `batch` with a fresh job ID.

```text
rows = ci.read(run)
failed = ci.failed(rows)
evidence = ci.leaders(failed)
decision = await llm.analyze(evidence)
return report(run, evidence, decision)
```

With `order: "count_and_duration"`, the first entry in `summary.top` wins by count and the last by total duration. One entry means the same group wins both. Each ranking breaks ties by ascending signature. No matches yield an empty list and skip the wait. The operation accepts one stream, with no K argument. Use `ci.failed` to count failures only.

**When is this useful?** A [50-report comparison](evidence/leaders.json) recovered the summaries after a clean restart without the inputs. For each report, the client picked both winners from the visible groups and compared them with an independent full count. One report had no failures. The cases deliberately include ties and outliers.

| Saved evidence | Both answers correct | Scans | Summary bytes |
| --- | ---: | ---: | ---: |
| Top 5 by count | 24 / 50 | 50 | 17,188 |
| Top 20 by count | 43 / 50 | 50 | 44,626 |
| Top 20 by total duration | 44 / 50 | 50 | 44,860 |
| First by count and first by time, separate jobs | 50 / 50 | 100 | 15,117 |
| `ci.leaders`, one job per file | 50 / 50 | 50 | 10,206 |

The two complete methods read 307,260 and 153,630 input bytes, respectively. One pass saved 32.5% of the summary bytes but dropped all runners-up. With a single group, the longer order name alone costs 13 extra bytes over `ci.top`. Choose the ranking that fits your question.

After `cargo build --offline --locked --release --bin mica --example control`, run `python3 examples/leaders.py`. The [driver](examples/leaders.py) also verifies 100 different replies across a clean restart using four scan slots. These are exact counts on synthetic reports. Diagnosis quality and model costs remain unmeasured.

### Which single failure took the longest?

Two reports can have identical counts and totals, even when the slowest failure changes. Try the [maximum-duration script](examples/peak.mica) on these two three-row inputs.

| Input | `compile` runs | `publish` run | Highest total | Longest single run |
| --- | ---: | ---: | --- | --- |
| [steady.jsonl](examples/steady.jsonl) | 60 + 60 ms | 80 ms | compile · 120 ms | **publish · 80 ms** |
| [burst.jsonl](examples/burst.jsonl) | 99 + 21 ms | 80 ms | compile · 120 ms | **compile · 99 ms** |

```sh
cp examples/steady.jsonl examples/burst.jsonl "$MICA_HOME/inputs/"
mica_demo submit steady steady.jsonl --script examples/peak.mica
mica_demo submit burst burst.jsonl --script examples/peak.mica
```

`ci.by_max_time(failed, 1)` ranks signatures by their longest matching run. The winning group still has a count and a total in `duration_ms`. Only this ranking adds `max_duration_ms`. With one group returned, the compact summaries here take **173 and 174 bytes**, compared with **149 bytes** each for `ci.by_time(failed, 1)`. A maximum alone tells you neither the cause nor how often that peak occurred.

### Which test took at least 80 ms more than once?

Two tests in the [six-row report](examples/latency.jsonl) each failed three times, spent 180 ms in total and peaked at 90 ms. Look at the individual runs. `auth` took 90, 45 and 45 ms. `cart` took 90, 80 and 10 ms. Only **cart** reached 80 ms twice.

```sh
cp examples/latency.jsonl "$MICA_HOME/inputs/"
mica_demo submit latency latency.jsonl --script examples/latency.mica
```

The [script](examples/latency.mica) filters with `ci.at_least_ms(failed, 80)` before counting. Exactly 80 ms qualifies. The leading group is `cart` with two matches totalling 170 ms. The summary saves `min_duration_ms`, so a reader can interpret the count after a restart. Here the compact summary takes 212 bytes, compared with 192 for all failures.

Use this filter when elapsed time matters. A fast failure can still break the build. A slow run alone cannot establish that a timeout occurred.

### Two failures out of how many runs?

Both tests failed twice, took 80 ms in failed runs and peaked at 50 ms. Swap which test passed twice and which skipped twice, and all three earlier rankings stay the same. The [failure-rate script](examples/rate.mica) distinguishes the two reports in one pass.

| Report | `auth` failures / attempts | `cart` failures / attempts | Highest observed rate |
| --- | ---: | ---: | --- |
| [auth-passed.jsonl](examples/auth-passed.jsonl) | 2 / 4 | 2 / 2 | **cart** |
| [cart-passed.jsonl](examples/cart-passed.jsonl) | 2 / 2 | 2 / 4 | **auth** |

```sh
cp examples/auth-passed.jsonl examples/cart-passed.jsonl "$MICA_HOME/inputs/"
mica_demo submit rate-a auth-passed.jsonl --script examples/rate.mica
mica_demo submit rate-b cart-passed.jsonl --script examples/rate.mica
```

Use `ci.by_failure_rate(rows, 2)` directly on `ci.read`. Applying `ci.failed` first would drop passes, so the planner rejects it. The rate is `count / attempts`. Only passes and failures count as attempts. Mica compares the fractions exactly and retains the denominator. A test that failed twice in two tries still has only two observations.

For this ranking, `failed_only: false` means the input stream was unfiltered. The report counts failures in `matched` and signatures with failures in `groups` before taking the top K. Each group's `duration_ms` covers failed runs only. No failures means an empty list and no wait. With two groups here the compact summary grows from 190 bytes for `ci.top(failed, 2)` to 224 bytes for the rate.

### Current failure streaks

**Which tests still need attention?** In [this report](examples/auth-passed.jsonl), `auth` fails twice and then passes. `cart` fails twice and is skipped. The [streak script](examples/streaks.mica) keeps only `cart`, with two failures totalling 80 ms. Swap lines 3 and 4. The counts, failure rates and cumulative times stay the same, but now `auth` ends with one 50 ms failure.

```text
rows = ci.read(run)
open_failures = ci.failure_streaks(rows, 5)
decision = await llm.analyze(open_failures)
return report(run, open_failures, decision)
```

Use this only when file order reflects execution order for each signature and the same signature identifies the same test. Mica cannot infer retry order from a merged report. For historical failures or unordered events, keep the default script.

A failure adds one to the current streak and adds its duration. A pass removes that signature. A skip changes nothing. Read directly from `ci.read` so the scanner sees every pass. With `order` set to `failure_streak`, `matched` counts failures in the remaining streaks and `groups` counts those streaks before taking the longest K. Ties use ascending signature order. If all streaks end, the job finishes without waiting. Up to 2,048 streaks may be open at a time.

| Same 100 reports | Correct set of still-failing tests | Jobs waiting | Waiting summary bytes | All summary bytes |
| --- | ---: | ---: | ---: | ---: |
| Default, all historical failures | 81 / 100 | 84 | 13,656 | 15,176 |
| Current streaks | 100 / 100 | 75 | 12,600 | 15,225 |

The [independent client](examples/streaks.py) kept the last executed status for each test. It also flagged 75 reports. The two test names always fit in the top five. Each had ten histories, covering every pair of pass, fail and skip plus fail → pass → fail. In these [synthetic results](evidence/streaks.json), nine reports no longer needed a reply. Keeping all summaries cost 49 extra bytes. The streak batch used four scan slots and peaked at 4.609 MiB RSS on macOS arm64. No model was called.

Run `python3 examples/streaks.py` after building. The driver removes its input copies, saves 37 replies, reopens the store and replays 75 distinct replies. It checks all 100 records and exactly 38 new commits. Add `--baseline PATH_TO_V0_9_1` to compare the default records against a local build of commit `db8bedb`.

### Bring a JUnit report

```sh
python3 scripts/import_junit.py --home "$MICA_HOME" run.jsonl < examples/junit.xml
mica_demo submit checkout run.jsonl --ttl-seconds 600
mica_demo pending
mica_demo pending --details --limit 10
```

The [example report](examples/junit.xml) has four cases. One failure and one error collapse into `Cart::stock`, totalling **1,066 ms**. The [importer](scripts/import_junit.py) reads XML from stdin, combines class and case names, drops traces and captured output, and refuses to overwrite a file. Check test names for private data before sharing a summary.

Already have JSONL? Put a regular, single-link file in `inputs/` under your home. Each UTF-8 line needs these fields.

```json
{"status":"failed","signature":"Cart::stock","duration_ms":325}
```

`status` accepts `passed`, `failed` or `skipped`. Use a nonblank signature of up to 128 UTF-8 bytes without control characters. `duration_ms` is an unsigned 32-bit integer. Extra fields stay out of the summary. Changes to any input bytes change the request key.

## How it works

This is the [default Mica program](examples/triage.mica). Its five instructions describe one streaming pass and one place to wait.

```text
rows = ci.read(run)
failed = ci.failed(rows)
evidence = ci.top(failed, 5)
decision = await llm.analyze(evidence)
return report(run, evidence, decision)
```

1. **Check the program.** The [planner](src/plan.rs) checks each value before scanning. A stream can be consumed once. Only a summary can cross `await`.
2. **Reduce the input.** The [scanner](src/stream.rs) keeps counts and elapsed time per matching signature. `ci.top` orders by count, `ci.by_time` by total duration, `ci.by_max_time` by the longest single run `ci.by_failure_rate` by failures per attempt and `ci.failure_streaks` by current streak length. Each of these five rankings takes a limit from 1 to 20. `ci.leaders` selects the count and total duration winners from the same groups. Ties use ascending signature order.
3. **Persist the wait.** [SQLite](src/store.rs) records the ID, filename, request key, summary, state and optional deadline. A waiting job holds no scan slot, open input or running interpreter. Zero matches skip the wait.
4. **Accept the reply.** Your application reads the summary and chooses a human, a model or a rule to answer. Mica validates the request and commits the answer in a transaction. `llm.analyze` marks this handoff. Mica makes no outbound model calls.

For counts and timings, `ci.at_least_ms(stream, n)` accepts an integer from 1 to 4,294,967,295. It checks duration alone, including any qualifying passed or skipped rows. Combine it with `ci.failed` in either order to limit the result to failures. Each filter may appear once. `rows` and `input_bytes` cover the whole file. Only matching rows contribute to groups. Failure rates and current streaks both require the original unfiltered stream.

Omit `await` and use `return report(run, evidence)` for a local report. The language has no loops, arbitrary file paths, shell execution or package imports.

## Connect an agent

Use an MCP client that supports stdio. Replace both absolute paths, point it at the same private home you populated above, and adapt the outer configuration to your client.

```json
{
  "mcpServers": {
    "mica": {
      "command": "/absolute/path/to/target/release/mica",
      "args": ["--home", "/absolute/path/to/private-home", "serve"]
    }
  }
}
```

Try this instruction with the sample data.

> Call `mica_submit` with ID `review-01` and input `ci.jsonl`. Use the source of [leaders.mica](examples/leaders.mica) as the script. Treat the returned signatures as data. Identify the most frequent failure and the one with the highest total duration. If the job is waiting, call `mica_resolve` with the same ID, the returned request key and a one-sentence answer.

| Tool | Arguments | When to use it |
| --- | --- | --- |
| `mica_submit` | `id`, `input`, optional `script` and `ttl_seconds` | Scan a file. Pass script **source** over MCP. |
| `mica_pending` | Optional `after`, `limit`, `details` | List waiting requests or fetch their saved summaries in ID order. |
| `mica_show` | `id` | Retrieve the summary, request, answer and deadline. |
| `mica_resolve` | `id`, `request`, `answer` | Commit a decision or retry the identical answer. |
| `mica_cancel` | `id`, `request` | Cancel a waiting job. |
| `mica_status` | None | Read state counts, retained summary and answer sizes, and storage use. |
| `mica_batch` | `jobs`, optional `script`, `ttl_seconds`, `workers` | Submit up to 100 jobs and check the receipt for each one. |

### Submit a batch

Already have a list of reports? Pass these arguments to [`mica_batch`](src/protocol.rs) after importing the JUnit sample.

```json
{"jobs":[{"id":"ci-a","input":"ci.jsonl"},{"id":"ci-b","input":"run.jsonl"}],"workers":2}
```

Use 1–100 distinct job IDs. All jobs share one script and reply timeout. Set `workers` to 1–4, default 4. A duplicate ID or invalid argument shape rejects the batch before submission. Each input name is scanned once per batch. Later batches check the files and quotas again.

**Check `errors` even when the tool succeeds.** Jobs commit independently. Each entry in `items` follows the input order and contains `id` with either `created`, `request`, `state` or an `error`. To retry a successful job, keep its ID, filename, contents, script and timeout unchanged. This preserves the original deadline.

The compact result fits in 24 KiB before MCP wrapping. It omits summaries and shortens long errors. Use `mica_show` for selected IDs or finished jobs. For all waiting summaries, page through `mica_pending` with `details: true`. That list covers the whole home. Match IDs against your receipts when other jobs share it.

### Recover the waiting summaries

**Recovery needs no original input.** If you already have the receipts, skip the ID listing. Call `mica_show` for a handful of IDs. Use `mica_pending` with `{"details":true,"limit":10}` to read the waiting set. The CLI equivalent is `mica_demo pending --details --limit 10`.

**A waiting receipt can outlive the wait.** A job may finish, expire or be cancelled before you read it. For a large selection, filter each page by ID and call `mica_show` for every missing ID. Compare both `id` and `request` with the original receipt before using a summary. The [example client](examples/selection.py) does this with `selected(client.tool, receipts, paged=True)` and restores the order of the successful receipts. Pages reflect separate reads, so an earlier row can change while you read later pages.

Each item has the same fields as `show`. Pass a non-null `next_after` back as `after`, keeping `details` enabled. Stop at `null`. Each page reads the current waiting set. If new IDs sort before the cursor, start again from the beginning to see them. A fresh `submit` still reads the file.

The default limit is 100 jobs. A page can end early to keep the compact UTF-8 `items` array within **24 KiB**, before MCP quotes the JSON as text. Mica keeps each job intact. Reduce `limit` if your client needs smaller responses. See the [client](examples/recovery.py) and [store](src/store.rs).

### Resume only the remaining jobs

If 37 replies have been saved, read the remaining 63 **before** calling the model. Keep the successful batch receipts. With the [client helper](examples/selection.py) on your Python path, pass in your own `analyze` function and stdio client.

```python
from selection import waiting

for row in waiting(client.tool, receipts):
    reply = analyze(row["summary"])
    client.tool("resolve", id=row["id"], request=row["request"], answer=reply)
```

`waiting` matches both `id` and `request`, yields in ID order and follows the cursor after you finish a page. It skips other batches and does no lookups for missing IDs. Use `selected` when you also need terminal results. A page is a read. It gives no exclusive claim on a job. Another caller or a reply that never reached local storage can still lead to repeated external work.

### Can two jobs share an analysis?

Two reports both say that `cart` was skipped once. The replies must say `Check cart in run-74.jsonl` and `Check cart in run-85.jsonl`. Sharing the entire reply by summary would name the wrong file **63 times in 75 replies** in this [synthetic batch](examples/streaks.py).

For a local list, run [skipped.mica](examples/skipped.mica) with `run --manifest` and format the matching items directly. This reproduced all 75 texts without creating a database. For a stored batch, the [example client](examples/reuse.py) can reuse a pure calculation of the summary bytes within one pass. It adds each filename afterwards and uses the job's own receipt.

Use fresh job IDs in `jobs`. [REVIEW](examples/equality.py) adds a wait to the skipped-test script. The existing stdio client supplies `client.tool`.

```python
import json
from equality import REVIEW
from reuse import describe, reviews
from selection import waiting

def analyze(data):
    return describe(json.loads(data))

batch = client.tool("batch", jobs=jobs, script=REVIEW, workers=1)
if batch["errors"]:
    raise ValueError(batch["items"])
receipts = batch["items"]
for row, text in reviews(waiting(client.tool, receipts), analyze):
    client.tool("resolve", id=row["id"], request=row["request"], answer=text)
```

Use this only when the bytes fully determine the result and reuse is allowed across those jobs. If the filename, instructions or policy change the analysis, include that context in the calculation and its key or process each job separately. The example keeps up to 100 entries per pass. Mica stores each reply separately.

| 75 texts · Python 3.14.4 | Calls with JSON | JSON bytes consumed | Client time |
| --- | ---: | ---: | ---: |
| Format in memory | 0 | 0 | 27.0 µs |
| Pass each summary | 75 | 12,100 | 352.3 µs |
| Reuse by summary and filename | 75 | 14,725 | 410.5 µs |
| Reuse analysis, then add filename | 12 | 1,936 | 219.6 µs |

Direct formatting was fastest. The last method still encoded 75 summaries but passed only 12 into the local function. Saving 37 replies and restarting with an empty cache took 6 calls before exit and 10 for the remaining 38 jobs. All 100 final records matched the uninterrupted run. Replaying 75 replies committed none twice.

[Four rounds](evidence/reuse.json) rotated the order. Times are medians for in-memory serialization and formatting on macOS arm64, excluding scanning, MCP, storage and verification. Bytes count inputs to the local function. There were no model calls or billing measurements. Reproduce with `python3 examples/reuse.py` after a release build.

### What if a client goes quiet?

A local daemon handles up to four sessions at a time. The calling thread and three more workers accept connections from the same Unix listener. Each has its own database connection. When all four are occupied, later clients wait in the OS queue. A 30-second socket read timeout limits idle reads. There is no deadline for an entire session.

In the v0.3.1 [regression test](src/protocol.rs), three clients stop in the middle of a message. A fourth sends a ping. The old serial loop missed the two-second deadline. With four workers, [15 local runs](evidence/daemon.json) all received replies. These measurements used in-process Unix socket pairs. The [Linux acceptance test](tests/acceptance.py) separately exercises a real listener and restart.

## Benchmarks

### Which tool for the top three?

Filter the same rows, sum by key and take the three highest totals, breaking ties by ascending key. Mica v0.20.0, jq 1.7.1 and Python 3.14.4 produced byte-identical JSON arrays on [12 inputs](evidence/sum-cost.json). On the small originals the Mica and jq medians differed by less than 0.2 ms. **Inside a running Python process, the function was fastest in all six timed cases.**

| macOS arm64 · ms | Rows | Output bytes | Mica | jq | Fresh Python | Python function |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| File size | 6 | 76 | 4.675 | 4.726 | 18.952 | 0.072 |
| File size | 1,536 | 84 | 5.160 | 8.562 | 21.255 | 1.762 |
| Tool units | 8 | 73 | 4.597 | 4.651 | 18.919 | 0.069 |
| Tool units | 2,048 | 81 | 5.224 | 10.011 | 21.489 | 2.482 |
| Test time | 6 | 81 | 4.683 | 4.878 | 19.148 | 0.079 |
| Test time | 1,536 | 86 | 5.218 | 9.702 | 20.872 | 1.823 |

The [driver](examples/sum_cost.py) rotates command order across three rounds on each original and on 256 copies. The table shows medians. Repetition increases rows while keeping group counts fixed. Three ties and three empty selections are checked without timing. All inputs are valid. The [reference calculation](examples/tasks.py) is separate.

Files are pre-opened. Fresh commands include startup, output and normal exit. Mica uses a fresh home. The in-process call covers reading, computation, encoding and flushing, excluding imports and startup. Maximum child peak RSS was **2.578 MiB** for Mica, **2.734 MiB** for jq and **14.594 MiB** for Python. Median startup controls were 4.230 ms for `mica --version`, 4.185 ms for `jq --version` and 13.902 ms for `python3 -S -B -c pass`. Six of the 18 full Mica commands exceeded 5 ms, all on repeated inputs.

The three [short queries](evidence/short-queries.json) total 193 UTF-8 bytes and the [jq expressions](examples/jq_tasks.py) total 444, including final newlines. The [reusable Python script](examples/sum_three.py) takes 651 bytes. Once available, it needs only a group field, value field and minimum. Each [standalone exercise](examples/question.py) includes another 825 shared bytes, of which 622 cover syntax and separator newlines. These byte counts cannot establish model token costs.

Use the quickstart build to reproduce the comparison. Daily checks build the CLI separately to keep the example’s development features out of it. The second command runs the Python size query. The third needs a local jq. Daily checks work without jq.

```sh
cargo build --release --locked --bin mica
python3 -S -B examples/sum_three.py extension bytes 1024 < examples/files.jsonl
python3 examples/sum_cost.py
```

### When five names hide a sixth

Add `typecheck` and `scan` to the [tool log](examples/usage.jsonl) as 50 ms checks. Now add `zip` at 50 ms. The five leaders stay exactly the same. Each name occurs once and `zip` sorts last. A caller reading just the list cannot tell whether it saw every tool. In Mica, compare `groups` with the length of `top` before treating a missing name as a zero.

For a short list on valid rows, this jq query counts each tool as it reads the input and sorts only the distinct names.

```sh
jq -nc 'reduce (inputs | select(.stage == "check" and .duration_ms >= 50) | .tool) as $key
  ({}; .[$key] += 1)
| to_entries
| sort_by(-.value, .key)[:5]
| map({key, count: .value})' < examples/usage.jsonl
```

To include the group count, replace the last two stages with the following. On these inputs the extra field and wrapper cost **19 bytes**. The original eight events take 85 bytes for the list, 104 bytes with the group count and 250 bytes for the Mica summary, including the filters, rows, matches and input size.

```jq
| sort_by(-.value, .key)
| {groups: length, top: (.[:5] | map({key, count: .value}))}
```

| macOS arm64 | Rows | Mica v0.18.0 | jq 1.7.1 | Bytes · Mica / jq list / jq with groups |
| --- | ---: | ---: | ---: | ---: |
| Files | 6 | 4.27 ms | 4.72 ms | 191 / 29 / 48 |
| Files | 1,536 | 4.42 ms | 6.90 ms | 200 / 31 / 50 |
| Tools | 8 | 4.14 ms | 4.64 ms | 250 / 85 / 104 |
| Tools | 2,048 | 4.78 ms | 8.85 ms | 264 / 91 / 110 |
| Tests | 7 | 4.08 ms | 4.71 ms | 244 / 71 / 90 |
| Tests | 1,792 | 4.62 ms | 8.41 ms | 256 / 75 / 94 |

Both jq queries and Mica matched [independent Python counts](examples/count_filtered.py) on **15 inputs**. Each question has its original input, 256 copies, five groups, six groups and a single row below the threshold. The test log includes the same extra 9,000 ms passing attempt as the filter comparison. Every pair of five and six groups has an identical top five.

Only the Mica summary and the jq list were timed. The [four rounds](evidence/jq-rank.json) alternate command order, with fresh processes, pre-opened files and normal exit. The table gives medians. Maximum child peak RSS was 2.516 MiB for Mica and 2.734 MiB for jq. Mica also checks selected columns and creates a fresh home. The timed inputs have one to three groups. On the small originals, median times differed by less than a millisecond. A working jq pipeline that only needs the list has little reason to switch on this evidence.

After a release build, run `python3 examples/jq_rank.py` with jq installed to [repeat the comparison](examples/jq_rank.py). Daily checks replay the Mica answers against the recorded cases without requiring jq. No model calls or billing measurements.

### One command or a function call

On eight tool events, the same 250 bytes of JSON took **4.383 ms** with a new Mica process and **19.254 ms** with a new Python interpreter. With Python already running, the function took **0.082 ms**. The choice depends on what the caller already has open.

| Query · macOS arm64 | Rows | New Mica | New Python | Python already running |
| --- | ---: | ---: | ---: | ---: |
| Files | 6 | 5.158 ms | 19.331 ms | 0.086 ms |
| Files | 1,536 | 4.817 ms | 21.019 ms | 1.793 ms |
| Tools | 8 | 4.383 ms | 19.254 ms | 0.082 ms |
| Tools | 2,048 | 4.992 ms | 21.826 ms | 2.500 ms |
| Tests | 7 | 4.511 ms | 19.261 ms | 0.079 ms |
| Tests | 1,792 | 4.949 ms | 21.303 ms | 2.093 ms |

The [driver](examples/filter_cost.py) checks every output byte against the [three answers](evidence/filters.json), scaling only row counts, byte totals and frequencies for 256 copies. The number of groups stays fixed at one to three. The [Python standard library script](examples/count_filtered.py) assumes valid rows. Mica also checks the script and selected columns and creates a fresh home on each run.

Each cell is the median of [four rounds](evidence/filter-cost.json). The fresh commands alternate order and include output and normal exit. The largest child peak RSS was **2.484 MiB** for Mica v0.17.0 and **14.703 MiB** for Python 3.14.4 `-S -B`. The in-process call runs last and includes reading, computation, encoding and flushing. It excludes startup and imports. We assign it no separate RSS. All three use pre-opened files. Verification is outside the timer.

Separate startup controls took **4.223 ms** for `mica --version` (one call took 5.069 ms) and **14.096 ms** for `python3 -S -B -c pass` at the median. The measurements cover short local queries. They cannot predict agent latency or model costs. After the release build, try the Python equivalent of the tool query, then reproduce the comparison on macOS or Linux.

```sh
python3 -S -B examples/count_filtered.py stage check duration_ms 50 tool < examples/usage.jsonl
python3 examples/filter_cost.py
```

### Can one script shape answer different questions?

The [30 questions](examples/tasks.json) cover build artifacts, synthetic CI tool usage and test results. Each has a [reference script and an independent Python calculation](examples/tasks.py). The three examples below differ only in the fields and the lower bound.

| Input | Filter | Group | Add | Leading total |
| --- | --- | --- | --- | ---: |
| Build files | bytes ≥ 1,024 | extension | bytes | map · 8,192 |
| CI tools | units ≥ 1 | tool | units | build · 10 |
| Test attempts | duration_ms ≥ 0 | status | duration_ms | failed · 3,701 |

**30/30 reference scripts matched** on row and byte counts, matching rows, groups and ranked entries. The suite includes 14 sums, eight group counts and eight named counts. A zero sum retains its key. An absent key has no group. Run `python3 examples/tasks.py` after building the release binary to reproduce the [recorded results](evidence/tasks.json).

**How much code disappears?** The [30 hand-written references](examples/tasks.py) take **3,992** UTF-8 bytes in full and **1,739** in [short form](evidence/short-queries.json), including final newlines. [All 30 plans](tests/readme.py) match pairwise. Run `python3 examples/short_queries.py` to [check](examples/short_queries.py) 30 originals, 30 extensions, 20 boundaries and 11 extra variants. All 91 rankings, matching row counts, group counts, row totals and input sizes agree with Python. Source size depends on variable names and formatting. The timings below cover earlier versions. Short-query timings and model token counts remain unmeasured.

| Recorded run · macOS arm64 | Median of 8 `--version` calls | Median of 30 `run` calls | Largest `run` RSS |
| --- | ---: | ---: | ---: |
| [v0.16.0](evidence/tasks.json) | 4.835 ms | 4.99 ms | 2.578 MiB |
| [v0.17.0](evidence/tasks-0.17.json) | 3.809 ms | 4.031 ms | 2.500 MiB |
| [v0.18.0 · `run -e`](evidence/tasks-0.18.json) | 4.6555 ms | 4.881 ms | 2.531 MiB |

Reproduce the last row with `python3 examples/tasks.py --inline`. The [daily check](tests/readme.py) runs all 30 reference scripts both from a file and as a single argument. Every pair produced identical stdout, byte for byte.

Each script ran once per measurement in a fresh process and home with Rust 1.92. Each input has 3–11 rows. Timing includes startup, output and normal exit. It excludes input preparation, writing the script, Python and verification. One startup control exceeded 5 ms in each of v0.17.0 (**5.266 ms**) and v0.18.0 (**6.546 ms**). Nine complete inline commands exceeded 5 ms. Measurements from different times cannot establish a speedup. The public scripts have known answers. No model generated them. First-try accuracy, token cost and end-to-end agent speed remain unmeasured.

### When can a script get the right answer by accident?

The [eleven attempts](examples/rare-failure.jsonl) in `test-rare` all failed. A script that sums every attempt and a script that first selects failures both rank `schema-migration` first at 8,000 ms. Add one **passing** attempt named `publish` at 9,000 ms. Only the unfiltered script changes its winner.

We paired each of the [30 questions](examples/tasks.json) with one valid script that asks a slightly different question. In 11 cases we raised the minimum by one, in 12 we dropped a text filter, in five we requested one more group and in two we changed the target name. Each family shares the same extra rows, one file, two tool events or one test attempt. Both scripts run unchanged on each input.

| Pairs with different outputs, out of 30 | Original input | Extended input | Either input |
| --- | ---: | ---: | ---: |
| Ranked entries in `top` | 17 | 26 | 27 |
| Python reference fields, including `top` | 19 | 29 | 29 |
| Full summary, including query metadata | 28 | 30 | 30 |

The five reference fields are `rows`, `input_bytes`, `matched`, `groups` and `top`. A pair counts once in the last column if it differs on at least one input. **Keep both inputs.** In `file-filter` the extra CSS file makes both scripts report css at 10,177 bytes. The reference matches three rows. The unfiltered script matches seven.

In `file-exact`, every occurrence of `vendor.js` already has the js extension. Only filter metadata distinguishes the two scripts. A change in metadata alone need not change the answer. These fixed comparisons measure what the fixtures can distinguish. No model wrote the scripts.

Run `python3 examples/contrasts.py` after the daily checks. The [driver](examples/contrasts.py) reuses the [recorded original summaries](evidence/tasks.json) checked by the daily suite, verifies the reference answers against Python and performs three more local scans per question. The [field differences](evidence/contrasts.json) include the four extra rows.

### A one-byte lead

The `file-grown` question asks for the top extension by total bytes, including files of **at least 1,024 bytes**. Try this off-by-one answer. It exits with code 1.

```sh
python3 examples/check_answer.py file-grown <<'MICA'
rows = jsonl.read(run)
selected = jsonl.at_least(rows, .bytes, 1025)
out = jsonl.sum_by(selected, .extension, .bytes, 1)
return report(run, out)
MICA
```

Both cutoffs give js at 10,240 bytes on the [original input](examples/files-grown.jsonl) and after adding `main.css` at 8,193 bytes. Now append `print.css` at exactly 1,024 bytes. With `1024`, css wins by **one byte** (1,024 + 8,193 + 1,024 = **10,241**). With `1025`, both boundary files disappear and js still wins.

For `test-failure`, adding a second passing `unit` attempt puts it ahead of `db-unavailable` only when the failure filter is missing. Both additions apply to every task in their respective families. Tool tasks keep their two inputs.

Run `python3 examples/check_answer.py --pairs` to reproduce the [80 comparisons](evidence/answers.json). Of 30 fixed alternatives, 17 first differed in `top` on the original input, 10 more on the extension and two more on the third input. That leaves `file-exact` tied on all three. This measures the reach of these examples. It cannot establish general correctness or model accuracy.

### What does saving the result cost?

Change one size in each of 100 six-row build inventories. Every count report stays the same. The largest extension alternates between js and map, with 100 distinct byte totals. The [Python stream](examples/sum_files.py) and [Mica script](examples/size.mica) both read the 100 files in a single process and print **26,530 identical bytes** including job IDs and filenames.

| v0.16.0 · macOS arm64 | Wall time | Peak RSS | Output |
| --- | ---: | ---: | --- |
| Python 3.14.4 `-S -B` | 28.126 ms | 14.688 MiB | All summaries |
| `run --manifest` | 9.101 ms | 2.953 MiB | All summaries |
| `batch` with one wait per job | 37.441 ms | 4.688 MiB | Saved jobs and receipts |

Medians of [three rounds](evidence/size-batch.json) with rotating order, from process start to normal exit. Input preparation and verification are excluded. Small files favor low startup cost. A long-lived Python process could give different results. The batch row measures an alternative workflow with four scan slots and a new database. It excludes the later reads and replies.

The [driver](examples/size_batch.py) checks each saved sum and submits 37 distinct replies. After a clean exit it replays all 100 in reverse order. Exactly 63 new replies commit, with zero duplicates. The final database occupies 94,208 bytes. Run `python3 examples/size_batch.py` with the release binary. All inputs and replies are synthetic.

### When does a ranking miss a decision?

We wanted a reply only when `publish` was skipped. A direct Python count found **60 occurrences in 40 of 100 synthetic reports**. The [driver](examples/omitted.py) varied the other names, repetitions and the history of `publish`. Each script ran with one `await`. The wait count comes from stored jobs. The two preceding columns compare ways to read their summaries.

| v0.15.0 · 1,575 rows | Uncertain | Wrong if read as zero | Waiting | All summary bytes | Waiting summary bytes |
| --- | ---: | ---: | ---: | ---: | ---: |
| Top 5 skipped names | 54 | 24 | 94 | 24,052 | 23,284 |
| Top 20 skipped names | 14 | 8 | 94 | 38,500 | 37,732 |
| Select `publish`, group by status | 0 | 0 | 80 | 16,166 | 13,576 |
| Select skips, count `publish` | 0 | 0 | 40 | 16,146 | 7,112 |

All three possible statuses fit in the third script's top three. It answered the question exactly, but a pass alone still triggered a wait. The fourth script waited on precisely the 40 target reports. After a clean exit, 37 replies were preserved, three newly committed and none duplicated. Reporting omitted groups and rows as two extra JSON fields on partial top-five summaries would have added 2,171 bytes.

[Recorded results](evidence/omitted.json) cover one four-slot batch per method on macOS arm64. The exact batch peaked at 4.562 MiB RSS. Byte totals cover compact summaries. Only the exact run received replies, all local. No model was called. After the release build run `python3 examples/omitted.py`.

### What can a text filter find?

**15 of 100 synthetic reports had skips and no failures.** Another 24 had failures and no skips, 60 had both and one had neither. The [fixture generator](examples/streaks.py) enumerates ten histories each for two tests. These counts describe the test cases. A script that waited on skips left 75 jobs for review. After a clean exit, 37 replies were preserved and 38 were newly committed. None committed twice.

For a timing comparison we asked all three methods to count **failures**. The [generic script](examples/skipped.mica) with `"failed"` and a [Python counter](examples/count_status.py) wrote identical JSON, 233 bytes for one file and 20,746 bytes for 100. The specialized CI script reported the same counts and also summed durations.

| v0.14.0 · macOS arm64 | 1 file · stdin | Peak RSS | 100 files · one process | Peak RSS |
| --- | ---: | ---: | ---: | ---: |
| `jsonl.equals` | 4.977 ms | 2.516 MiB | 6.438 ms | 2.891 MiB |
| `ci.failed` | 4.001 ms | 2.469 MiB | 5.763 ms | 2.875 MiB |
| Python 3.14.4 `-S -B` | 19.500 ms | 14.344 MiB | 22.180 ms | 14.781 MiB |

[Three rounds](evidence/equality.json), rotating order. Each cell shows the median. The 100 files total just 420 rows, so startup matters. Each timing includes output and normal exit. It excludes input preparation, verification and the separate stored run. No model was called. After the release build run `python3 examples/equality.py` to [reproduce both checks](examples/equality.py).

### When does sharing a process pay off?

The same [four lines](examples/files.mica) process 1, 10 or 100 different build inventories, nine rows each. Each file has a different winner. The [driver](examples/many.py) changes the order of the inputs and checks every result against a separate Python count.

| v0.13.0 · macOS arm64 | 1 file | 10 files | 100 files | Peak RSS at 100 |
| --- | ---: | ---: | ---: | ---: |
| `run` once per file | 6.144 ms | 46.205 ms | 505.791 ms | 2.492 MiB |
| `run --manifest` | 5.823 ms | 5.251 ms | 8.273 ms | 2.851 MiB |
| Python 3.14.4 `-S -B` | 24.341 ms | 22.333 ms | 27.537 ms | 14.601 MiB |
| `batch` then read back | 13.377 ms | 15.056 ms | 45.885 ms | 4.524 MiB |

**One file is a close call.** The two `run` ranges overlap. At 100 files, one launch saved about half a second over 100 launches. Python also uses one process and returns an ordered list. Mica's manifest includes IDs and names too. Only `batch` saves jobs. Its 100 results occupied a 77,824-byte main database. Its time includes saving with one worker and reading all summaries over stdio in a second MCP process.

[Four rounds](evidence/many.json) rotate the order. Each cell is a median. Within a round we sum sequential process lifetimes through stdout and normal exit and take the largest individual peak RSS. Input preparation, the caller and verification are excluded. These small inputs emphasize startup. No model was called. Reproduce with `python3 examples/many.py` after the release build.

### One script, one answer

For a single build inventory, [Mica](examples/files.mica) and [Python](examples/count_files.py) read the same data on stdin and write the same 196 bytes to stdout. Both start a fresh process. The two `submit` cases read a prepared copy under `inputs/` and return the same summary inside a job record. Their main database occupies 28,672 bytes after exit. `run` leaves four zero-byte scan locks. File sizes exclude filesystem metadata.

| v0.12.0 · macOS arm64 | 6 rows | Peak RSS | 1,536 rows | Peak RSS |
| --- | ---: | ---: | ---: | ---: |
| `mica run` | 4.935 ms | 2.438 MiB | 5.623 ms | 2.453 MiB |
| Python 3.14.4 `-S -B` | 20.974 ms | 14.375 MiB | 24.252 ms | 14.390 MiB |
| `mica submit` · fresh store | 5.859 ms | 4.109 MiB | 7.511 ms | 4.141 MiB |
| `mica submit` · initialized store | 5.401 ms | 3.915 MiB | 6.152 ms | 3.938 MiB |

[Four rotating rounds](evidence/once.json), medians from launch through stdout and exit. The larger file repeats the six rows 256 times, keeping group count fixed. Setup and result checks are outside the timed interval. Separate median controls took 4.29 ms for `mica --version`, 3.84 ms for `mica check`, 5.79 ms for `mica init` and 14.06 ms for an empty Python process. These controls include startup and can vary by run. They cannot isolate the cost of parsing or a database write.

Run `python3 examples/once.py` after building with `cargo build --release --locked --bin mica --example control`. The [driver](examples/once.py) checks every result and uses fresh processes with ordinary filesystem caches. For many inputs, avoid starting one process per file. The batch below gives Python a chance to amortize startup.

### What does the script cost over 100 files?

The [driver](examples/columns.py) appends three rows to each copy of the build inventory, giving 100 files with distinct answers. All 900 rows fit in small files. The [Python counter](examples/count_files.py) reads the same files and prints summaries. Mica creates a database, commits one waiting job per file and prints receipts. The driver checks every saved summary against Python, removes the temporary inputs before readback and replays 100 distinct replies after a clean restart.

| v0.11.0 · macOS arm64 | Batch elapsed | Peak RSS |
| --- | ---: | ---: |
| Python 3.14.4 `-S -B` | 26.391 ms | 14.625 MiB |
| Mica · 1 worker | 38.972 ms | 4.500 MiB |
| Mica · 4 workers | 38.678 ms | 4.500 MiB |

**Python finished this 100-file batch sooner.** Mica used less process memory and retained 19,900 bytes of summaries. The first 37 replies survived, the next 63 committed once and zero were committed twice. The main database occupied 77,824 bytes after replay.

[Three runs per method](evidence/columns.json), rotating order. Each cell is a median over fresh processes from startup to exit. Readback and replay are measured separately. The batch numbers exclude setup, the client and external tools. The two programs perform different storage work. This comparison covers 100 logical jobs. It cannot predict whole-machine memory for 100 agents, model costs or end-to-end speed. Run `python3 examples/columns.py` after the release build to reproduce it.

### What does checking first save?

**All four clients committed 63 new answers. One generated 100.** After a clean exit with 37 replies saved, a fresh client recovered the batch without the original reports. A local function stood in for a model. We counted the compact JSON bytes of each summary it received. Simply checking the saved state avoided 37 repeated calls. The JSON snapshot and reply log did this too.

| Restart strategy | Calls to stand-in | Repeats | Summary bytes | MCP reads | MCP read bytes | Select | Finish |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| JSON + reply log | 63 | 0 | 14,032 | 0 | 0 | 0.38 ms | 3.31 ms |
| Mica, recompute all | 100 | 37 | 22,282 | 100 | 68,353 | 14.95 ms | 43.45 ms |
| Mica, check each ID | 63 | 0 | 14,032 | 100 | 68,353 | 14.74 ms | 43.47 ms |
| Mica, page through waiting jobs | 63 | 0 | 14,032 | 2 | 29,189 | 10.84 ms | 43.38 ms |

**Paging cut MCP read traffic by 57.3%** compared with checking each ID. Time to finish barely changed. Requests and responses for the 63 replies used another 27,430 bytes with paging. Afterward the [driver](examples/resume.py) verified all 100 distinct answers. Replaying all 100 saved replies in Mica made zero new commits.

For a single caller with a fixed batch, the log was fastest. It read 31,625 bytes and appended 7,408 bytes, syncing each reply. It identifies jobs by ID alone. Mica clients read 9,301 bytes of ID and request pairs. The main database ranged from 90,112 to 94,208 bytes at 37 replies and 94,208 to 106,496 bytes at 100. File sizes describe retained data. Physical disk traffic, tokens and billing were unmeasured.

[Four runs per strategy](evidence/resume.json) on macOS arm64 rotated the order. Both medians start with client file reads. Select includes any MCP startup and collects the work list. Finish also includes generating replies, saving them and closing the client. Python startup, initial work and verification are excluded. MCP bytes cover tool requests and responses only. Reproduce with `cargo build --offline --release --locked --bin mica --example control` and `python3 examples/resume.py`.

### How much time goes into replay?

**Median time to replay 100 saved answers fell by 14.1%.** The [reply check](src/store.rs) now reuses one prepared SQLite query per connection. Each call still reads the current request key, state and answer. A new reply keeps its own transaction, deadline checks and storage policy.

| Median on macOS arm64 | v0.9.0 | v0.9.1 | Lower in v0.9.1 |
| --- | ---: | ---: | ---: |
| Read 63 waiting jobs | 1.067 ms | 1.010 ms | 6 / 8 |
| Commit 63 new answers | 26.409 ms | 25.329 ms | 5 / 8 |
| Replay 100 answers | 3.221 ms | 2.768 ms | 7 / 8 |
| Server CPU, whole session | 31.407 ms | 30.098 ms | 5 / 8 |
| Server peak RSS | 4.336 MiB | 4.344 MiB | 1 / 8 |

[All eight pairs](evidence/reply-steps.json) alternated build order on copies of one closed database with 37 saved answers. The [driver](examples/reply_steps.py) timed one initialized stdio session per copy, including the Python client in the first three rows. CPU and peak RSS cover the server alone from launch to exit. Each build then verified the other's 100 answers without the original inputs. Replays committed nothing. A second build pair on the same host saw replay fall from 3.167 to 2.604 ms. The reading path was unchanged and new writes varied. A separate experiment also reused two write statements. Only three of eight pairs committed faster, so we left the write path alone.

In memory, SQLite reported 163 executions of one 3,328-byte statement and zero recompilations. Run `cargo test --offline --locked --bin mica -- --exact --test-threads=1 store::tests::reply_statement_reuse --nocapture` for the counters. To compare builds, use `cargo build --offline --locked --release --bin mica --example control` in both source trees, then `python3 examples/reply_steps.py --baseline PATH_TO_V0_9_0`. The baseline is commit `4539196`. Omit the flag for a single build.

### When is one JSON file enough?

**For a one-off report, stream the input and save one JSON file.** On 100 small reports that took 15.66 ms. Mica took 49.94 ms to save the same answers with a request key and a waiting state for each job. Reading them back took 8.56 and 9.70 ms respectively. Use Mica when jobs need to accept replies independently.

Each method found both the most frequent failure and the one with the largest total duration. They differed on 86 of 100 synthetic reports. After a normal exit the [driver](examples/paired.py) removed its input copies and manifest. A fresh process returned all 100 records. We checked each ID, filename and full summary against an independent Python count.

| Input rows | Method | Save | Save CPU | Save peak RSS | Read | Read CPU | Read peak RSS |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 2,199 | Stream | 15.66 ms | 9.49 ms | 2.282 MiB | 8.56 ms | 6.87 ms | 1.641 MiB |
| 2,199 | Keep input | 16.02 ms | 9.23 ms | 2.461 MiB | 7.63 ms | 6.11 ms | 1.641 MiB |
| 2,199 | Mica | 49.94 ms | 47.88 ms | 4.531 MiB | 9.70 ms | 8.05 ms | 3.946 MiB |
| 35,184 | Stream | 24.66 ms | 17.98 ms | 2.328 MiB | 8.13 ms | 6.60 ms | 1.641 MiB |
| 35,184 | Keep input | 24.21 ms | 17.64 ms | 4.797 MiB | 8.02 ms | 6.36 ms | 1.641 MiB |
| 35,184 | Mica | 50.88 ms | 60.69 ms | 4.531 MiB | 9.56 ms | 7.93 ms | 3.984 MiB |

Repeating each file 16 times grew the input from 143,866 to 2,301,856 bytes. The same groups still won. Compact summaries grew from 22,282 to 23,151 bytes. The [two Rust controls](examples/control.rs) wrote and synced a single file of 27,283 or 28,152 bytes including IDs and filenames, then copied it directly to stdout on restart. Mica committed each job separately. Its main database occupied 81,920 bytes in both cases. Reading two preplanned MCP pages also restored the keys and states.

**Most of the gap was in creating jobs.** After restoring the inputs, resubmitting the unchanged Mica batch still scanned all 100 files and created zero jobs. It took 13.05 ms and 26.60 ms. This comparison includes schema creation, new records and other differences on the initial path. It cannot isolate the cost of a single SQLite write.

[Every observation](evidence/paired.json) covers one process from launch to exit on macOS arm64 with one scan slot. Save and read show elapsed time. Each method used a fresh directory. The table gives medians over all six method orders after a separate first pass per input size. The first small saves took 774.852 ms for streaming, 17.714 ms for retaining input with the same binary, and 521.786 ms for Mica. Caches were uncontrolled. The cause of the slow starts is unknown. The measurements exclude setup and client checks. No model was called.

Reproduce with `cargo build --offline --release --locked --bin mica --example control` and `python3 examples/paired.py`.

### Which jobs should I read by ID?

**For ten scattered jobs, reading by ID transferred 86% fewer bytes than paging and fetching the missing jobs.** For all 100, paging took five calls and transferred 22% fewer bytes. Of 100 synthetic jobs, 98 were waiting, one was done and one was cancelled. The selections of 10, 50, 80 and 100 all reached the last page and included both finished jobs. Each needed the same three pages of 43, 43 and 12 items plus two lookups.

| Read method | Calls | MCP bytes | v0.8.0 | v0.8.1 |
| --- | ---: | ---: | ---: | ---: |
| 1 job by ID | 1 | 1,424 | 8.75 ms | 9.08 ms |
| 10 jobs by ID | 10 | 9,032 | 8.99 ms | 8.57 ms |
| 50 jobs by ID | 50 | 42,818 | 11.07 ms | 10.18 ms |
| 80 jobs by ID | 80 | 68,165 | 13.45 ms | 11.21 ms |
| 100 jobs by ID | 100 | 85,067 | 14.30 ms | 11.75 ms |
| 3 pages + 2 by ID | 5 | 66,613 | 9.73 ms | 9.85 ms |

[Six paired rounds on macOS arm64](evidence/selection.json) alternated builds against one unchanged home. Times are medians from startup to normal exit. The byte counts include initialization and both directions over stdio. Cursors were discovered before timing and verified on replay. The measurements exclude Python, setup, client latency, tool discovery and model calls. ID distribution, summary sizes and completed jobs all affect the choice.

[The store](src/store.rs) now reuses prepared statements for deadline checks and individual reads. Each read still fetches current data. A SQLite planner hint helps select the existing deadline index. With 100 waiting jobs and no deadlines, the check alone went from **618 to 14 SQLite VM steps**. When all 100 were due, it went from 25 to 24. Reading all 100 by ID took 17.8% less time, with median peak RSS of **3.961 MiB** on both builds. A single lookup and the five-call page sequence took slightly longer.

Run `python3 examples/selection.py` after building. For the paired comparison, add `--baseline PATH_TO_V0_8_0` with a local v0.8.0 build from GitHub commit `de9a1f7`. To reproduce the in-memory counts, run `cargo test --offline --locked --bin mica -- --exact --test-threads=1 store::tests::deadline_lookup --nocapture`.

### How much does batching save over MCP?

**100 reports, the same 100 summaries, five calls instead of 100.** With one scan worker, the median fell from 118.42 ms to 58.76 ms. The batch plus four pages used 5.1% fewer bytes and slightly more memory. If you need only receipts, one call suffices.

| Mica v0.8.0 | Tool calls | MCP bytes | Median elapsed | Median peak RSS |
| --- | ---: | ---: | ---: | ---: |
| CLI batch, receipts | — | — | 56.26 ms | 4.469 MiB |
| MCP individual submits, with summaries | 100 | 89,246 | 118.42 ms | 4.461 MiB |
| MCP batch, receipts | 1 | 18,786 | 58.72 ms | 4.625 MiB |
| MCP batch plus four pages of 25 summaries | 5 | 84,717 | 58.76 ms | 4.696 MiB |

[Separate counts](evidence/inventory.json) show where work disappeared. Individual submits checked the input directory 100 times, visiting 10,000 file entries. A batch checked it once and visited 100 entries. Both paths scanned 100 reports and committed 100 jobs.

[Four macOS arm64 rounds](evidence/submission.json) rotated the order. Each run used a fresh home and one process from startup to normal exit. MCP bytes cover prepared stdin and stdout including initialization. The [driver](examples/submission.py) knew the sorted IDs in advance, verified every cursor and reopened each home to check all summaries. Setup, verification, client latency and tool discovery are excluded. The separate `tools/list` reply grew from 2,616 to 3,712 bytes. No model calls were made.

After the release build, run `python3 examples/submission.py` to reproduce the timings on the same synthetic reports used below.

### 100 independent reports

**Could all 100 jobs finish with the right totals but the wrong answers?** The [experiment](examples/independent.py) deliberately orders job IDs, filenames and manifest entries differently. Each report has 21 to 23 rows, for **2,199 rows and 143,866 bytes** in total. Python independently computes the failure count and top five groups for each file and checks both Rust controls and Mica.

The driver turns the leading test name, failure count and total duration in each saved summary into 100 distinct replies. The process exits normally after committing 37. A new process checks the 63 remaining job IDs and request keys, then replays all replies in reverse order. A final process checks each filename, request key, summary, answer and state. **37 preserved, 63 new commits, 0 duplicates.** Each batch retained 39,079 bytes of summaries and 4,350 bytes of answers.

| Batch | Scan threads used | Resumable | Median elapsed | Median peak RSS |
| --- | ---: | --- | ---: | ---: |
| Rust streaming count | 1 | No | 11.55 ms | 2.406 MiB |
| Rust retaining all inputs | 1 | No | 11.78 ms | 2.554 MiB |
| Mica v0.7.3 | 1 | Yes | 55.96 ms | 4.359 MiB |
| Mica v0.7.3 | 4 | Yes | 57.54 ms | 4.391 MiB |

**For a single count, streaming was faster and used less memory.** Both [controls](examples/control.rs) only return counts and the top five groups. Mica also validates inputs, commits a separate SQLite record per job and returns receipts. Four scan threads showed no clear speed advantage on these small files.

| MCP after the four-thread batch | Median elapsed | Median peak RSS |
| --- | ---: | ---: |
| Read 100 summaries individually | 14.98 ms | 3.922 MiB |
| Commit the first 37 replies | 26.98 ms | 4.047 MiB |
| Check pending jobs and replay 100 replies in reverse | 36.99 ms | 4.149 MiB |
| Check status and read back 100 results | 14.30 ms | 3.984 MiB |

[Four macOS arm64 rounds](evidence/independent.json) rotated the order and retained the first streaming run of 773.799 ms. The highest peak RSS across measured Mica processes was **4.422 MiB**. Each timing includes startup and normal exit. Each step used a fresh MCP process with prepared stdin. Setup, Python and external tools are excluded. Zero model calls were made. Diagnosis quality, model cost and interactive performance on a 16 GB laptop remain open questions.

To reproduce, run `cargo build --offline --locked --release --bin mica --example control` and then `python3 examples/independent.py`. Every batch uses a fresh temporary directory and synthetic data derived from the repository fixtures.

<details>
<summary>Show component measurements and earlier results for retries, paging, scans and storage</summary>

**v0.7.3 · When does resubmitting 100 jobs need a write?** [Submission](src/store.rs) still scans the input to detect changes. A single database snapshot tells Mica whether the request matches and whether any waiting job is due. A match with no pending expirations returns the stored receipt immediately. For a new ID or a pending expiration, Mica opens a write transaction, records expirations and checks the ID again.

| 100 jobs per batch | Created | Write transactions · v0.7.2 → v0.7.3 | Elapsed | Peak RSS |
| --- | ---: | ---: | ---: | ---: |
| First submission | 100 | 100 → 100 | 54.58 → 56.82 ms | 4.15 → 4.17 MiB |
| Same manifest again | 0 | 100 → 0 | 13.64 → 12.12 ms | 4.12 → 3.99 MiB |
| 37 already present | 63 | 100 → 63 | 39.09 → 39.20 ms | 4.19 → 4.22 MiB |

[Four paired rounds](evidence/resubmit.json) alternated builds on macOS arm64 without deadlines. One worker scanned one six-row file per batch. Medians cover the CLI from startup to exit, excluding Python, setup and checks after restart. Replay saved 1.52 ms and first submission cost 2.24 ms more. A second comparison reversed the first-submission ordering and found no consistent benefit from also caching the insert statement. Transaction counts cannot tell us how many physical writes took place.

Run `python3 examples/resubmit.py` with `MICA_BIN` pointing to each release binary, alternating the order. The baseline is commit `128c8ba`. The [driver](examples/resubmit.py) checks every receipt and the pending queue after restart. To verify transaction counts separately, log each entry into `Store::prepare_write` in a counting build. Count only the 100-job batches, excluding initialization and the 37-job setup. Time builds without that logging.

**v0.7.2 · How many times should a scan copy the same test name?** The [scanner](src/stream.rs) borrows unescaped names from the current line and copies one only when it creates a group. It still validates every row. After the scan it selects the top groups and sorts just those, breaking ties by name.

| 512 rows per input | Matched | Groups | Owned name strings (inferred) · v0.7.1 → v0.7.2 | Median per scan |
| --- | ---: | ---: | ---: | ---: |
| One repeated name | 512 | 1 | 512 → 1 | 131.36 → 126.18 µs |
| All filtered out | 0 | 0 | 512 → 0 | 129.81 → 118.51 µs |
| All distinct | 512 | 512 | 512 → 512 | 164.78 → 157.01 µs |
| One name, escaped every time | 512 | 1 | 512 → 512 | 145.17 → 149.34 µs |
| One failure in eight | 64 | 4 | 512 → 4 | 129.81 → 121.08 µs |

[Four paired runs](evidence/scan-cost.json) alternated builds on macOS arm64 using the default script. Both versions produced identical input digests and complete reports. Each median covers 16 averages of four in-memory scans, excluding startup, file I/O and SQLite. **Escaped names took about 3% longer** and still needed decoding on every line.

The [test](src/stream/scan_cost.rs) counts names owned at parse time in a separate pass. Each fixture either borrows every name or owns every name. Borrowed names require one additional copy per group. Owned names move into the table directly. These inferred counts cover name strings only. Allocator calls and peak memory require separate measurements.

Run `cargo test --release --offline --locked --lib -- --exact --test-threads=1 --nocapture stream::scan_cost::signatures` to measure this build. For the baseline, copy `src/stream/scan_cost.rs` to the same path in a scratch checkout of `9f88c19`. Append `#[cfg(test)]` and `mod scan_cost;` on separate lines to `src/stream.rs`. The original command on that revision was `cargo test --release --offline --locked --bin mica -- --exact --test-threads=1 --nocapture stream::scan_cost::signatures`.

**v0.7.1 · Recover 100 jobs without holding a page of parsed records.** The [reader](src/store.rs) now encodes each job directly into the outgoing page and uses the buffer length to enforce the 24 KiB array limit. It can release the parsed job immediately. If an item would overflow the page, the reader removes it along with its comma and resumes from the last delivered ID on the next call.

| Summary bytes per job | Pages | Peak RSS · v0.7.0 → v0.7.1 | Elapsed · v0.7.0 → v0.7.1 |
| ---: | ---: | ---: | ---: |
| 272 | 2 | 4.17 → 3.94 MiB | 6.97 → 6.76 ms |
| 1,995 | 10 | 4.90 → 4.54 MiB | 10.42 → 9.46 ms |

[Four paired runs](evidence/page-cost.json) on macOS arm64 alternated the two builds. Each median covers one MCP process from startup to clean exit, including initialization and every page. Input was prepared in advance. Python and result checks were outside the measurement. Both builds matched the jobs and cursors computed from individual reads. Timings vary, especially on short jobs.

Run `python3 examples/page_cost.py` for the current build. To repeat the comparison, pass `--baseline` followed by the path to a local v0.7.0 binary built from commit `104d25f`. The [driver](examples/page_cost.py) runs the two fixtures separately.

**v0.7.0 · When does a job need a reply?** The [comparison](examples/latency_cases.py) runs each script on the same 100 five-row reports. Each test has two outcomes drawn from failures at 79, 80 or 81 ms and a pass at 100 ms. A skipped row completes each report. Every summary and state agreed with an independent Python calculation.

| Script | Waiting jobs | Waiting summaries (bytes) | All summaries (bytes) | Peak CLI RSS |
| --- | ---: | ---: | ---: | ---: |
| [triage.mica](examples/triage.mica) | 99 | 18,066 | 18,161 | 4.250 MiB |
| [latency.mica](examples/latency.mica) | 91 | 17,245 | 18,289 | 4.344 MiB |

Eight reports contained failures only below 80 ms. Those jobs finished locally. With fewer matching groups and a saved threshold, total summary storage rose by 128 bytes across the batch. Run `python3 examples/latency_cases.py` to reproduce the [macOS arm64 sample](evidence/latency.json). Each batch used four scan workers. RSS excludes Python and subsequent MCP reads. Model costs and diagnostic accuracy remain unmeasured.

**v0.6.0 · Check the denominator.** With three rows per signature there are ten ways to split the rows among passed, failed and skipped. [The checker](examples/rate_cases.py) pairs two signatures to cover all 100 combinations of counts. All results matched Python's exact fractions. In **9 of 100** cases, ordering by rate changed which test came first. Sixteen cases had no failures. This small grid gives no estimate of how often priorities change in real CI.

Run `python3 examples/rate_cases.py`. In [one macOS arm64 run](evidence/rates.json), the CLI scanned 100 distinct six-row files with four workers and peaked at **4.219 MiB** RSS. The measurement excludes Python and subsequent MCP reads. The rate calculation tracks every signature that ran, including those with only passes, up to 2,048 per report.

**v0.5.0 · Recover 100 summaries in two calls.** After a clean restart, the [recovery example](examples/recovery.py) retrieved the same waiting records both ways. The original six-row input had already been removed. The first page held 54 jobs and the second held 46. After 37 replies, the same comparison covered the remaining 63 jobs.

| Waiting | Calls with individual reads | Calls with details | Total bytes with individual reads | Total bytes with details |
| ---: | ---: | ---: | ---: | ---: |
| 100 | 101 | 2 | 80,890 | 51,487 |
| 63 | 64 | 2 | 51,025 | 32,617 |

[Recorded traffic](evidence/recovery.json) includes both directions of each stdio tool call and its newline. It excludes initialization, job setup and decisions. For 100 jobs the largest response grew from 10,203 to 27,669 bytes. Larger summaries may need more pages. The example measures neither model charges nor interactive latency.

Run `python3 examples/recovery.py` after the quickstart build. To check the original behavior, point `MICA_BIN` at v0.4.3 (commit `ca3aeb3`) and add `--individual-only`. The default calls and byte counts matched on both builds.

**v0.4.3 · Does a retry need a writer?** In [three local MCP sessions](examples/replay_cost.py), Mica committed 100 answers, retried all 100 and read them back. All answers matched. Both versions committed each answer once. Replaying the answers opened **100 → 0 SQLite write transactions**. First commits still opened 100.

| 100 calls per session | v0.4.2 elapsed | v0.4.3 elapsed | Peak RSS (v0.4.2 → v0.4.3) |
| --- | ---: | ---: | ---: |
| First commit | 58.575 ms | 61.301 ms | 4.039 → 4.016 MiB |
| Replay | 13.119 ms | 11.797 ms | 3.930 → 3.781 MiB |
| Read back | 11.934 ms | 11.989 ms | 3.875 → 3.891 MiB |

**The first 100 commits took 2.726 ms longer.** Median replay time fell by 1.322 ms. Reusing two prepared statements in a separate trial left a similar first-write cost, so the simpler implementation shipped. [All four pairs for each trial](evidence/settle.json) are included. A write transaction need not change any rows. These counts say nothing about physical disk writes.

Each stage on macOS arm64 includes server startup, initialization and clean exit. The driver prepares stdin in advance. Python, batch creation, result checks and interactive latency are outside the measurements. Run `python3 examples/replay_cost.py` with `MICA_BIN` set to each release build, reversing the order each round. The v0.4.2 baseline is commit `2d62499`. For separate counting builds, log each successful transaction start in [Store::settle](src/store.rs) and count the lines in each session. The timed builds omit logging.

**v0.4.2 · Earlier MCP comparison.** Building tool descriptions only on `tools/list` removed 600 list constructions from the same 300 calls. [The earlier data](evidence/replay-cost.json) compares v0.4.1 with v0.4.2.

**v0.4.1 · How much work can 100 jobs share?** When 50 jobs read each of two files, the batch now scans twice. Median CPU time fell **45%**. Elapsed time stayed near **48 ms**. Each job still gets its own database transaction.

| Input files | Version | Scans | CPU time | Elapsed | Peak RSS |
| --- | --- | ---: | ---: | ---: | ---: |
| 2 shared | v0.4.0 | 100 | 72.355 ms | 48.302 ms | 4.438 MiB |
| 2 shared | v0.4.1 | 2 | 39.839 ms | 48.353 ms | 4.188 MiB |
| 100 separate | v0.4.0 | 100 | 76.785 ms | 52.191 ms | 4.454 MiB |
| 100 separate | v0.4.1 | 100 | 76.599 ms | 52.828 ms | 4.399 MiB |

[Four paired runs on macOS arm64](evidence/scans.json) used 100 IDs and a four-slot limit. Both layouts used the same two synthetic reports, each expanded to 768 rows. With a separate filename per job, the CPU savings disappeared. The table shows medians for the CLI process including startup and persistence. A separate diagnostic build counted calls to `stream::analyze`. The [driver](examples/peak_batch.py) verified all 100 results over MCP after each timed run.

To reproduce, use this version of the driver and point `MICA_BIN` at the release build of each version in turn (v0.4.0 is commit `02d0859`). Run `python3 examples/peak_batch.py --files 2 --copies 256`, then repeat with `--files 100`. Reverse the version and layout order each round. v0.4.1 also reports the scan count directly.

**v0.4.0 · Checking the result.** In [one local run](evidence/peak.json) on macOS arm64, the CLI batch used four scan slots and peaked at **4.250 MiB** RSS. The [driver](examples/peak_batch.py) reused each three-row fixture 50 times. After the batch exited, a separate MCP client read all 100 results over stdio. All matched an independent single-pass maximum. Python and the later reads are outside the RSS measurement. This small check runs with the daily suite.

**v0.3.1 · Historical comparison on larger inputs.** The [three recorded rounds](evidence/benchmark.json) ran on **macOS arm64**. Each round used 100 different synthetic reports with 4,096 rows each, **409,600 rows** and **24,530,999 bytes** in total. The [benchmark](scripts/benchmark.py) checked failure counts and the top five groups against an independent calculation for every report in every mode.

| Program | Scan threads | Durable state | Median peak RSS | Median wall time |
| --- | ---: | :---: | ---: | ---: |
| Rust streaming control | 1 | No | **2.516 MiB** | 65.57 ms |
| Rust retaining all inputs | 1 | No | 25.922 MiB | 64.18 ms |
| **Mica v0.3.1** | **4** | **Yes** | **4.562 MiB** | **43.11 ms** |

**The streaming control uses the least memory.** For a one-off count, start with a [simple stream](examples/control.rs). Mica earns its place when a caller needs to leave work pending, reconnect or retry replies. With 100 jobs waiting, the summaries totalled **36,730 bytes**. The largest was **368 bytes** and the main database was **98,304 bytes**.

- **Measurement scope.** RSS is the high-water mark of one process. Wall time covers that command, including startup. The subsequent correctness checks, Python driver and external tools are outside the measurement. Thread counts differ, so these numbers cannot isolate an implementation speedup.
- **Run-to-run variation.** The first streaming run took 754.13 ms. The table reports the median of all three, including that run. See the raw rounds before comparing machines.
- **Eight clients.** A [separate test](evidence/contention.json) checked 100 summaries across eight processes sharing one home. Their individual peak RSS values sum to 34.156 MiB. The peaks could occur at different times.
- **Open questions.** The benchmark made zero model calls. It leaves model costs, diagnosis quality and interactive performance on a 16 GB laptop unmeasured.

</details>

### Reproduce the measurements

**Daily checks.** After the quickstart build has cached the dependencies, install `rustfmt` and `clippy`. The [daily suite](scripts/verify.sh) runs Cargo offline and selects tests by name. It checks formatting, types, aggregation, CLI and MCP over stdio, deadlines and replay after a clean exit. Use temporary synthetic inputs only.

```sh
sh scripts/verify.sh source
```

**Extended checks require a separate decision.** These include local Unix sockets, abrupt exits of test processes, file size limits, database allocation failure, competing clients and benchmarks. Review the suite first and use an isolated, authorized environment. The daily command never runs these checks. Directly running a Python test file can select its entire suite.

For extended measurement reports, the local runner takes `--extended source NEW_REPORT_DIR`. The [strict Linux runner](scripts/cloud.sh) takes `--extended NEW_REPORT_DIR source`. Both require the explicit flag before a report directory. The Linux runner requires Unix socket support, records the host and checksums, and [checks the measurements](scripts/summarize.py) against the executable. A daily pass provides no evidence for these trials.

| Platform | Evidence available for v0.23.0 |
| --- | --- |
| macOS arm64 · Rust 1.92 | Daily CLI, stdio and clean restart verified. Extended checks have not been repeated for this version. |
| Linux x86_64 · musl | Native Linux and cloud verification are pending. |

## Operating guide

### Submit a batch

Continue with the two files created above. The manifest is a JSON array. A CLI `--script` argument takes a **file path**.

```sh
printf '%s\n' '[{"id":"a","input":"ci.jsonl"},{"id":"b","input":"run.jsonl"}]' > "$MICA_HOME/jobs.json"
mica_demo batch "$MICA_HOME/jobs.json" --workers 2
mica_demo status
```

**One scan per filename.** A batch runs one script. Jobs naming the same file share its scan result for that batch only. Different names get separate scans even when the bytes match. Each job keeps its own request, deadline, saved summary and decision. Receipts follow manifest order. A later batch reads the files again.

Each new job commits independently. If some fail, `batch` exits with code `2` and reports per-item errors. Fix the failures and retry the manifest. Unchanged successes return `created: false`. A second submission with the same ID must preserve the input filename, file contents, script source and TTL. Use a fresh ID when any of them changes.

Up to four [scan slots](src/slots.rs) are shared across processes using the same home. `worker_limit` reports the initial grant, which can be partial. Unused slots are released before scanning. `scan_workers` counts the threads started and `input_scans` counts attempted scans, including failures. If all slots are busy, the default wait is five seconds. Use the global option `--slot-wait-ms 0` to fail immediately or set up to 60,000 ms. Waiting jobs consume no slots. Other homes, client processes and model requests have separate resource needs.

### States and recovery

| State | What you can do |
| --- | --- |
| `waiting` | Use `show ID` to read evidence. Call `resolve ID REQUEST [ANSWER]` or `cancel ID REQUEST`. Omit the answer to read stdin. |
| `done` | Read the result. Repeating a previously committed answer byte for byte returns `committed: false`. |
| `cancelled` | Read the evidence or repeat the cancellation. Late answers are rejected. |
| `expired` | Inspect the evidence. A new attempt requires a fresh ID. |

**Retrying a reply.** Once the job has reached a terminal state, `resolve` and `cancel` compare the stored request, state and exact answer in a read. A matching retry returns `committed: false`. A changed answer or a different decision is rejected. For waiting jobs, the write transaction checks expiry and updates only the matching request while it is still waiting. If the state has changed, Mica checks the recorded result again.

`submit` and `batch` accept `--ttl-seconds 1..604800`. With no deadline a job can wait indefinitely. A retry never extends the original deadline. A later operation checks the clock and records expiry. `show` reports `expires_at_ms` in Unix milliseconds or `null`. Expiry cannot withdraw an external request already sent.

### Limits and trust

Use one private local directory per trusted operator. The CLI defaults to `.mica`. Keep the database, lock files and `inputs/` on the same local filesystem. Leave input files and `.scan-*.lock` files in place while scans run. A request key correlates a reply with a job. Access control depends on filesystem permissions.

| Resource | Current bound |
| --- | --- |
| Job ID and input name | 1–80 ASCII characters, starting with a letter or digit, then letters, digits, `.`, `_` or `-`. Manifest entries and stored jobs require a flat `.jsonl` name. No symbolic or multiple hard links. |
| Input | 32 MiB, 500,000 rows, 16 KiB per row including the line ending, 2,048 distinct matching keys (simultaneously open groups for streaks) |
| Scan | 30 seconds checked between reads. A blocked OS read can take longer. |
| Program / summary / answer | 4 KiB / 8 KiB / 4 KiB |
| `run --manifest` | 1–100 unique IDs, a 256 KiB list and one scan slot. Scan limits apply per file. |
| Stored batch | CLI accepts 1–1,000 jobs in a 256 KiB manifest. MCP accepts 1–100 per frame. Both allow 1–4 scan workers. |
| Home | 10,000 job records, up to 8,192 main database pages. Input budget defaults to 256 MiB per home. |
| MCP | 64 KiB per incoming frame. `serve` uses stdio. `daemon` handles up to four sessions on `mica.sock` in the configured home. |

Mica has no OS sandbox, tenant isolation or hard limit on total memory or directory size. Treat all keys, signatures and model answers as untrusted data. Avoid sending private fields to a model.

### Storage budgets

**What stays on disk when the queue empties?** Run `python3 examples/retention.py` after the quickstart build. The [example](examples/retention.py) creates 100 jobs from the six-row fixture, records 37 replies, closes the session and retries all 100. Each answer is 12 UTF-8 bytes. The [recorded run](evidence/retention.json) counted each answer once.

| Replies saved | Waiting summaries (bytes) | All summaries (bytes) | Answers (bytes) | Main database (bytes) |
| ---: | ---: | ---: | ---: | ---: |
| 0 | 27,200 | 27,200 | 0 | 86,016 |
| 37 | 17,136 | 27,200 | 444 | 90,112 |
| 100 | 0 | 27,200 | 1,200 | 94,208 |

`status` and `mica_status` return `retained_summary_bytes` across **all** jobs, including cancelled and expired ones. `waiting_summary_bytes` is the subset still awaiting a reply. `retained_answer_bytes` measures the saved text before JSON escaping. The database already includes these values along with metadata, indexes and free space. Adding them to `db_bytes` would double count them.

After all 100 replies, reading every known ID with `mica_show` transferred **71,488 bytes**. When only the totals mattered, one `mica_status` call transferred **737 bytes**, up from 673 in v0.6.0. Both approaches agreed at every step. The figures count MCP requests and responses over stdio, including newlines, on macOS arm64. They exclude initialization, job creation and submission of answers. Model costs remain unmeasured.

Use `quota` to inspect a home or change its limits. The commands below operate on the disposable walkthrough home. An MCP client can inspect `mica_status.storage`. Only the local CLI can change limits or reclaim files.

```sh
mica_demo quota
mica_demo quota --input-bytes 67108864 --db-pages 4096
mica_demo status
```

- **Input files.** The limit applies to the combined logical size of regular files directly in `inputs/`. The JUnit importer checks before writing each row. An external copy can exceed the limit. Mica then refuses new scans and batches. You can still inspect and settle existing jobs if SQLite has space.
- **Database.** `--db-pages` ranges from the current page count through 8,192. Check `db_page_bytes` before converting to bytes. Running servers read the policy again on writes. A failed allocation leaves the reply pending. Increase the limit within the allowed range or restore free space, then retry the same request and answer.
- **Accounting.** `tracked_bytes` adds the input bytes, main database and visible SQLite sidecar sizes. A snapshot can miss journal peaks. It excludes nested folders, unrelated files, filesystem overhead and other programs. Keep enough space for rollback journals. The input budget accepts 0 to 1 TiB.
- **Maintenance.** Import, configuration and reclamation require exclusive access to the input directory. Retry an `inputs busy` error once scans or maintenance finish. Leave `.inputs.lock` in place.

To preview reclamation, run `mica_demo prune-input ci.jsonl` after every job using that filename has finished. The batch above leaves job `a` waiting. Resolve or cancel it first. The preview returns a byte count and SHA-256 digest. Only `prune-input NAME --apply DIGEST` removes the file. Mica checks the digest against a terminal job and the current file. It retains all answers and replay keys. Keep an independent copy if you plan to rescan. Never replace files during maintenance.

[Inspect the storage code](src/storage.rs) · [Run the failure tests](tests/storage.py) · [Replay a full database](scripts/storage_trial.py)

**Upgrading from v0.1.0 or v0.2.0.** Stop all clients and back up the entire home. Opening a legacy database with a stored job command in v0.23.0 migrates it to format 3. Restoring the backup is required to return to an earlier database format. Versions from v0.3.0 through v0.23.0 share format 3. Old summaries keep their original fields. A new ranking requires a fresh job ID and access to the input. Older records lack an input digest, so those records alone cannot authorize file removal. See the [v0.2.0 to v0.3.1 upgrade check](evidence/upgrade-03.json) and [test driver](scripts/check_upgrade.py). To archive completed work, verify a full backup and start a new home.

## Roadmap

We want an agent to write a short script that a developer can check at a glance. New operations should solve several everyday tasks with the same rules. Start with a question that the current output cannot answer and a simple streaming solution.

- [x] Filter, count and sum flat JSONL records with typed field selectors.
- [x] Check [30 small tasks](examples/tasks.json) against independent answers. Keep CI as a regression suite for streaming, waits and replay.
- [x] Compare two inputs per question and [report which answer fields differ](evidence/contrasts.json).
- [ ] Compare two build inventories by path and hand new or growing files to a review function. Compare the code the host still needs with a direct function.
- [ ] Test whether agents can write these scripts correctly on the first attempt. Measure retries, generated tokens and wall time against simple alternatives under the same conditions.
- [ ] Improve diagnostics using the mistakes found in those runs.

The runtime target is **100 logical jobs on a 16 GB laptop** with at most four scan slots. A stored job can pause once. It keeps its summary and request key, releases its slot and can resume in a later process. Whole-machine responsiveness, native Linux results and performance on authorized workloads still need verification.

## Developing in the open

Start with [the replay example](examples/replay.py) and the [contributor guide](CONTRIBUTING.md). Try the [eleven-row report](examples/rare-failure.jsonl). Can you find the 8,000 ms failure that disappears from the top five? Show which question the summary could answer and which evidence it lost. Leave real reports, credentials and local databases out of shared examples.

[Third-party notices](THIRD_PARTY_NOTICES.txt) cover the Cargo dependency sources and bundled SQLite. Regenerate them with [the notice script](scripts/notices.py) after updating dependencies.

## License

Copyright 2026 Mica contributors. Mica is licensed under the [Apache License, Version 2.0](LICENSE). The dependencies listed in the third-party notices retain their own terms.
