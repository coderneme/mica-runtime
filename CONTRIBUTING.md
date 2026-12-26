# Working on Mica

[English README](README.md) · [中文说明](README.zh-CN.md) · [中文贡献指南](#参与开发)

## Try a second input schema

Take the [file inventory script](examples/files.mica) and change only its field selectors and threshold. Try it on [test events](examples/ci.jsonl). Compare the output with a streaming count, then explain what survives the wait. For a new operation, show a second use case with a different schema.

## Find a failure the summary misses

The [eleven-row fixture](examples/rare-failure.jsonl) contains five failures that repeat and one slow failure that occurs once. Imagine your question is *Which failed test consumed the most time?* The default top five omit the answer.

From the root of a source checkout, run the following on Unix.

```sh
cargo build --release --locked --bin mica
CASE_HOME=$(mktemp -d)
mica_case() { ./target/release/mica --home "$CASE_HOME" "$@"; }
mica_case init
cp examples/rare-failure.jsonl "$CASE_HOME/inputs/"
mica_case submit frequency rare-failure.jsonl
mica_case submit duration rare-failure.jsonl --script examples/summary.mica
```

| Field | `frequency` | `duration` |
| --- | --- | --- |
| Matching rows / distinct groups | 11 / 6 | 11 / 6 |
| First signature | `cache-timeout` | `schema-migration` |
| Total for the first signature | 413 ms | 8,000 ms |
| Includes `schema-migration` | No | Yes |
| State | `waiting` | `done` |

All five repeating groups have the same count, so the first column uses the signature as its tie-breaker. The second script changes the ranking and skips the external wait. Neither report establishes **causality**. [Two three-row inputs](examples/peak_batch.py) show a different limit. Even returning every group leaves the longest individual run unknown. The [new ranking](examples/peak.mica) retains the maximum. Try finding a question it still cannot answer and estimate the cost in bytes of preserving the missing information.

Try `mica_case submit both rare-failure.jsonl --script examples/leaders.mica` in the same shell. The [two winners](examples/leaders.mica) fit in 229 bytes of summary. To test whether a summary is sufficient, look for two inputs that produce the same saved fields but different answers. The [comparison](examples/leaders.py) includes three such pairs. Can your question distinguish another pair?

## How we decide what to change

Start with a failing example or a measurement. Name the data that must survive, who owns it and the point at which it may be released. Look for a simpler representation that makes an invalid state impossible. Keep existing jobs readable and explain any compatibility change. Compare with the simplest working baseline and include the case where the change stops helping.

## Where to start

| Change | Read first | A useful check |
| --- | --- | --- |
| Language or type checking | [plan.rs](src/plan.rs) | Reject a row stream crossing an external wait. |
| Aggregation | [stream.rs](src/stream.rs) | Cover ties, very long names and a group just outside the cutoff. |
| Recovery | [store.rs](src/store.rs) | Prove an old or conflicting answer cannot overwrite a committed one. |
| Storage | [storage.rs](src/storage.rs) | Check a rejected write, a retry, and the previous answer after restart. |
| Worker limits | [slots.rs](src/slots.rs) | Show the fifth scan waits and a killed worker releases its slot. |
| MCP | [protocol.rs](src/protocol.rs) | Exercise stdio with [a real client](examples/replay.py). |
| Command line | [main.rs](src/main.rs) | Check JSON, exit codes and partial batch retries. |

## Make a change reproducible

1. Use the smallest synthetic fixture that exposes the behavior. Include OS, architecture, Rust version, command, expected output and actual output. Strip private paths, real logs, credentials, model prompts and databases.
2. Add a focused test. Keep CLI and MCP behavior consistent. When adding a limit, include a case at the boundary and a failure just beyond it. Check that committed answers still survive.
3. Run the [daily checks](scripts/verify.sh) with cached dependencies, Rust, Cargo, rustfmt, Clippy, a C compiler and Python 3.10+. New tests stay outside the daily list until reviewed. Keep the [extended checks](README.md#benchmarks) separate and report what actually ran.
4. For a performance change, keep inputs and thread counts comparable, rerun [both controls](examples/control.rs), report individual rounds and explain which processes are measured. Keep the original baseline intact.
5. Update both READMEs when a command or guarantee changes. A report of a skipped or failed check is useful evidence.

```sh
sh scripts/verify.sh source
```

Please submit only material you have the right to share. Unless you explicitly state otherwise, contributions intentionally submitted for inclusion in Mica are governed by Section 5 of the [Apache License 2.0](LICENSE). Avoid posting security-sensitive details publicly.

## 参与开发

试试只改[清单脚本](examples/files.mica)的字段和门槛，能否用来统计[测试记录](examples/ci.jsonl)。把结果和简单流式计数对照，并说明哪些数据需要跨过等待点。提出新操作时，请举出另一个字段结构不同的使用场景。

先用失败样例或测量说明问题。明确哪些数据必须保留、由谁持有、何时可以释放。优先选能消除非法状态的数据结构。保护现有任务和接口，说明兼容性变化。与最简单的可行方案比较，并写清优化在什么情况下失效。

先跑上面的两条 `submit` 命令。样例中五种故障各出现两次，另有一个 `schema-migration` 只出现一次，却耗时 8,000 毫秒。按频次取前五名会遗漏它，按累计耗时排序则会把它排在第一位。两种统计都不足以直接认定故障根因。

在同一个终端里运行 `mica_case submit both rare-failure.jsonl --script examples/leaders.mica`，229 字节的摘要可以同时保留这两个结果。要检验摘要是否够用，可以找两份摘要各字段都相同、问题答案却不同的输入。[对照程序](examples/leaders.py)包含三组这样的反例。

[三行样例](examples/peak_batch.py)揭示了另一个局限。即使保留了全部分组，按次数或累计耗时排名的摘要也无法回答哪次失败最慢。[新脚本](examples/peak.mica)保留了最大值。可以试试它还漏掉了哪些证据，并估算保存这些信息需要增加多少字节。

- 使用合成样例，记录环境、命令、预期值和实际值。不要公开真实日志、模型提示词、凭据、机器路径或任务数据库。
- 修改脚本、调度或恢复行为时，覆盖正常值、边界值和越界失败，并确认已有结论仍可读取。CLI 与 MCP 的行为应保持一致。
- 缓存依赖后运行 `sh scripts/verify.sh source`，说明实际覆盖范围。新用例经审阅后再加入日常清单。[专项验收](README.zh-CN.md#性能实测)单独报告。性能比较要写清输入、线程数、测量范围和每轮结果，保留原来的对照数据。
- 命令或行为有变动时同步更新两种语言的 README。仅提交有权分享的材料。除非你明确另行声明，为合入 Mica 而主动提交的贡献按 [Apache License 2.0](LICENSE) 第 5 条处理。
