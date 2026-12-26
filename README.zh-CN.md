[English](README.md) · **简体中文**　 / 　[快速上手](#快速上手) · [运行原理](#运行原理) · [接入 Agent](#接入-agent) · [性能实测](#性能实测) · [磁盘预算](#磁盘预算) · [路线图](#路线图)

# Mica

Mica 是一门给 Agent 写的小型脚本语言。给它一份逐行排列的 JSON 数据和几行脚本。它先检查类型，再读一遍输入，输出一份简短的答案。任务需要等人或模型判断时，可以保存进度，释放执行槽。

**v0.23.0** · 实验阶段 · [Rust 进程内调用](#在-rust-进程内运行) · 本地 CLI 和 MCP 标准输入输出 · 无需 API 密钥

**哪类文件最占空间？** [构建清单](examples/files.jsonl)里，JavaScript 文件数量最多。用[两行 Mica](examples/size-short.mica) 先选出至少 1 KiB 的文件，再按扩展名累计字节数，取前三名。

```text
jsonl.at_least(.bytes, 1024)
jsonl.sum_by(.extension, .bytes, 3)
```

| 输入 | 文件数最多 | 总字节数最多 |
| --- | --- | --- |
| [原始构建清单](examples/files.jsonl) | js 两个 | **map · 8,192** |
| [一个 JS 文件增大 4 KiB](examples/files-grown.jsonl) | js 两个 | **js · 10,240** |

两份输入的[计数报告](examples/files.mica)完全相同，都是 196 字节。求和能看出差别。换掉字段和门槛，同样两行还能汇总[工具用量](examples/usage.jsonl)或[测试耗时](examples/ci.jsonl)。

## 快速上手

执行 `git clone https://github.com/coderneme/mica.git`，进入 `mica` 目录后运行。构建需要 Unix 环境、Rust 1.89 及以上版本、Cargo 和用于编译内置 SQLite 的 C 编译器。Cargo 需要依赖缓存或下载依赖的网络访问。编译好的 CLI 可以独立运行。重放演示使用 Python 3.10 及以上版本的标准库。

```sh
cargo build --release --locked --bin mica
FILES_HOME=$(mktemp -d)
./target/release/mica --home "$FILES_HOME" run examples/size-short.mica < examples/files.jsonl
./target/release/mica --home "$FILES_HOME" run examples/size-short.mica < examples/files-grown.jsonl
./target/release/mica --home "$FILES_HOME" run examples/files.mica < examples/files.jsonl
```

前两次运行的 `top[0]` 给出总字节数最多的扩展名。最后一次运行下面的[计数脚本](examples/files.mica)，统计原清单里的文件数。

```text
rows = jsonl.read(run)
large = jsonl.at_least(rows, .bytes, 1024)
counts = jsonl.count_by(large, .extension, 3)
return report(run, counts)
```

四个文件符合条件，分别是 **js 两个、css 一个、map 一个**。三次运行各输出一个 JSON 对象，`rows` 为 6，`matched` 为 4，`top` 有三组。只需要本地结果时，运行 **`mica run SCRIPT < input.jsonl`** 即可。错误写到标准错误流，遇到无效行时不会输出部分结果。

**只想把排名传给下一步？** 加上 `--top-only`，就能直接得到 `top` 数组。上面的求和题从 213 字节缩到 76 字节，含末尾换行。

```sh
./target/release/mica --home "$FILES_HOME" run --top-only examples/size-short.mica < examples/files.jsonl
```

```json
[{"key":"map","sum":8192},{"key":"js","sum":6144},{"key":"css","sum":1024}]
```

[91 组对照](tests/readme.py)的总输出从 **16,311** 减至 **4,677** 字节，数组逐项相同。其中 **30 组**还有未上榜的键。比如[工具日志](examples/usage.jsonl)里有四个工具的用量为正，按用量取前三名会漏掉 `format, lint`。要确认是否列全，请保留默认摘要，比较 `groups` 和 `top` 的长度。

这个选项仅用于 `run` 从标准输入读取数据，脚本可来自文件或 `-e`。空结果是 `[]`。完整摘要通过校验和大小检查后才会输出数组。`--manifest` 需要保留每项的任务号，不能与此选项合用。

调用方提供有结束点的数据流。每行大小、总输入字节、时间和行数上限与持久化任务一致。生成摘要时还沿用分组和摘要大小限制。工作目录默认为 `.mica`，用于协调四个扫描槽。新目录会留下四个空锁文件。从标准输入读取时，`run` 不复制输入、不保存任务，也不会创建或打开数据库。扫描器在两次读取之间检查时限，输入端停顿时仍可能占用一个槽。上游可能长时间等待时，建议先准备好输入。

**一条数据流，最后一行给出答案。** 每行写一个 `jsonl.` 调用。可以省略筛选，也可以按任意顺序使用 `at_least` 和 `equals`，每个字段限一个筛选条件。要排名，最后用 `count_by` 或 `sum_by`。要查指定键，用 `count_value` 或 `sum_value`。比如要数出工具名恰好是 `format, lint` 的记录，一行就够了。

```sh
./target/release/mica --home "$FILES_HOME" run -e 'jsonl.count_value(.tool, "format, lint")' < examples/usage.jsonl
```

这份[日志](examples/usage.jsonl)里有一条匹配记录。引号中的逗号属于工具名。简写自动读取输入。需要逐行结果时，用 [`select`](#下游需要逐行清单时) 收尾。需要 `await` 或 `ci.*` 时，用完整写法。一个脚本只能选一种写法。上面两行求和与下面的[完整脚本](examples/size.mica)生成相同的执行计划，可用 `mica check` 核对。

```text
rows = jsonl.read(run)
large = jsonl.at_least(rows, .bytes, 1024)
sizes = jsonl.sum_by(large, .extension, .bytes, 3)
return report(run, sizes)
```

**需要保留结果时**，在同一个终端继续执行下面的命令。`submit` 会为任务分配一个由调用方指定的编号，并把摘要存入 SQLite。含 `await` 的脚本请用 `submit`。`run` 在读取标准输入之前就会拒绝这类脚本，即使最后可能没有匹配行。

```sh
mica_files() { ./target/release/mica --home "$FILES_HOME" "$@"; }
mica_files init
cp examples/files.jsonl "$FILES_HOME/inputs/"
mica_files check examples/files.mica
mica_files submit sizes files.jsonl --script examples/files.mica
```

提交后查看 `"state":"done"` 和 `summary.top`。[读取器](src/stream/records.rs)会跳过未选择的值。每个分组保留一个字符串和一个 32 位计数或 128 位求和累加器。摘要记录选择的字段、筛选条件，以及**截取前 K 项之前**的匹配行数和组数。

* `jsonl.read(run)` 每行读取一个对象。宿主提供输入文件。字段写成一个点加上最多 40 个 ASCII 字母、数字或下划线，首字符不能是数字。
* 可以省略筛选，也可以用任一种或同时用两种。`jsonl.at_least` 比较有符号 64 位整数，包含下界。`jsonl.equals` 比较文本。两种筛选都可以在不同字段上重复使用，记录必须满足所有条件。执行计划和报告按操作分别记录条件。未使用时省略，单个条件保留对象格式，多个条件按字段名排序后组成数组。原有 30 道练习仍沿用之前的语法范围。
* `jsonl.count_by` 按文本字段分组，值不能全为空白，最多 128 个 UTF-8 字节，不含控制字符。取前 1–20 组，次数相同时按键名字典序升序排列。
* `jsonl.sum_by(stream, .key, .value, k)` 按文本键分组，累加每条匹配记录的有符号 64 位整数。按总和降序排列，同分时按键名升序。分组名和 K 的限制与 `count_by` 相同。摘要中的 `sum_by` 和 `value` 标明字段，`top` 中每项包含键名和总和。每组最终总和都必须在有符号 64 位范围内，未上榜的组也一样。中间结果可以先超出这个范围再相消。
* 同一整数可以同时用于筛选和求和。即使加数为零，这一行也计入 `matched`。有 `await` 时，匹配记录相消到零仍要等待。没有匹配记录才直接完成。
* [检查器](src/plan.rs)在扫描前拒绝同一字段同时用作整数和文本。每个选中的字段在**每一行**都必须出现一次且类型正确，包括会被过滤的行。扫描器会指出第一处错误所在的行号。
* 把字段和门槛换成 `.duration_ms`、`7` 和 `.status`，就能用[同样三步](tests/acceptance.py)统计 [ci.jsonl](examples/ci.jsonl) 中耗时至少 7 ms 的记录，得到失败四次、通过一次。

### 检查阶段有哪些工具耗时至少 50 毫秒？

[工具日志](examples/usage.jsonl)里有 4 条记录属于检查阶段，5 条耗时至少 50 毫秒，只有 **3 条**同时满足这两个条件。下面的[五行脚本](examples/slow-checks.mica)只需读一遍这 8 条记录。

**一次性查询可以省掉脚本文件。** 用 `-e` 或 `--code` 把整段 Mica 代码作为一个参数传入。换行会保留，标准输入留给 JSONL 数据。

```sh
query='rows = jsonl.read(run)
checks = jsonl.equals(rows, .stage, "check")
slow = jsonl.at_least(checks, .duration_ms, 50)
tools = jsonl.count_by(slow, .tool, 5)
return report(run, tools)'
./target/release/mica check --code "$query"
./target/release/mica --home "$FILES_HOME" run -e "$query" < examples/usage.jsonl
```

已保存脚本时，用 `./target/release/mica --home "$FILES_HOME" run examples/slow-checks.mica < examples/usage.jsonl` 得到相同的 JSON。两种写法共用检查器，脚本上限均为 4,096 个 UTF-8 字节。每次只选一种。命令行参数可能出现在历史记录或进程列表里，私有脚本请用文件。`submit` 和 `batch` 的 `--script` 仍接受文件路径。

结果中 `format, lint`、`lint`、`test` 各出现一次。把计数调用改为 `jsonl.sum_by(slow, .tool, .units, 5)` 就能按工具累计用量。两种条件也能和 `count_value` 或 `sum_value` 一起使用。

即使第一个条件不匹配，[读取器](src/stream/records.rs)仍会检查所有选中字段。同一个文本值可以同时用于比较和分组，同一个整数可以同时用于筛选和求和。调换筛选顺序不影响执行计划和摘要。[重试已保存的任务](tests/acceptance.py)时仍需使用原脚本。

| 匹配记录数 | 只按文本 | 只看下界 | 两者同时成立 |
| --- | ---: | ---: | ---: |
| 至少 4,096 字节的 js 文件 | 2 | 2 | 1 |
| 检查阶段耗时至少 50 毫秒的事件 | 4 | 5 | 3 |
| 耗时至少 100 毫秒的失败测试 | 4 | 4 | 3 |

运行 `python3 examples/filters.py` 可将[两种顺序与 Python 对照](examples/filters.py)。测试数据在 [ci.jsonl](examples/ci.jsonl) 上追加了一次耗时 9,000 毫秒的通过记录。[这三组结果](evidence/filters.json)单独记录，不计入 30 道练习。三份输入各试四种条件组合，12 次运行都通过参数传入源码，省去了对同一个临时脚本文件的 12 次写入。

**已经在用 Python 进程？** 处理这几份输入时，直接调用[这个函数](examples/count_filtered.py)更快。如果每次都要启动一条命令，可以[比较两种启动方式](#启动命令还是调用函数)。

**已经在用 jq？** 这份输入的排名只占 85 字节。[再加 19 字节能知道什么](#前五名相同却多了一组)？

### 慢的那次调用，真的计费了吗？

宿主只想送审检查阶段里耗时至少 50 毫秒、计费至少 1 个单位的 `test` 调用。[日志](examples/usage.jsonl)里有一次慢调用，也有一次付费调用。关键在于这两个条件是否落在**同一条记录**上。

```text
jsonl.equals(.stage, "check")
jsonl.at_least(.duration_ms, 50)
jsonl.at_least(.units, 1)
jsonl.count_value(.tool, "test")
```

| 计费归属 | 62 毫秒那次 | 40 毫秒那次 | 慢调用数 | 计费调用数 | 同时命中 | 宿主决定 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| 原始记录 | 0 | 5 | 1 | 1 | 0 | 通过 |
| 把 5 个单位移给另一次调用 | 5 | 0 | 1 | 1 | 1 | 送审 |

用[已有函数](examples/count_filtered.py)分别统计耗时和计费，两份日志会得到完全相同的两份报告。只看报告无法知道哪次调用同时满足条件。[这段脚本](examples/paid-check.mica)在每一行检查全部条件。宿主在 `Program::matched` 返回正数时送审。出现错误就暂不决定，即使之前已有记录命中。

```sh
./target/release/mica --home "$FILES_HOME" run examples/paid-check.mica < examples/usage.jsonl
python3 examples/paid_check.py
```

[复现程序](examples/paid_check.py)用直接调用的 Python 函数和分两段执行的 Mica 脚本核对了两次决定。合成一段脚本后，每份日志都省去了 86 字节的中间 JSONL。追加一条缺少 `units` 的第九行时，单段脚本报错，没有输出。

**Agent 需要传多少内容？** 这份[手写对照](evidence/paid-check.json)把全部 490 字节原始记录留在宿主。以原始日志为例，计入 195 字节的题目、工具说明、答案和 6 字节的宿主回传。首次使用，Python 共 439 字节，Mica 共 546 字节。复用说明后，分别为 356 和 323 字节。Python 函数假设输入是已解析的有效记录，规则固定时可直接保留。这里只统计两份特定答案的 UTF-8 字节数，没有调用模型。

### 下游需要逐行清单时

构建工具要拿到每个至少 1,024 字节的文件，只需要路径和大小。两行脚本就能把[构建清单](examples/files.jsonl)交给下一步。

```text
jsonl.at_least(.bytes, 1024)
jsonl.select(.path: text, .bytes: int)
```

```sh
./target/release/mica --home "$FILES_HOME" run examples/paths.mica < examples/files.jsonl
./target/release/mica --home "$FILES_HOME" run examples/slow-tools.mica < examples/usage.jsonl
```

[第一份脚本](examples/paths.mica)输出四行。把输入倒序，第一行变为 `app.js.map`。把原始首行再加一次，输出就有五行。按路径分组求和仍然只有四组，倒序前后的摘要也完全一样。

```jsonl
{"path":"app.js","bytes":4096}
{"path":"app.css","bytes":1024}
{"path":"vendor.js","bytes":2048}
{"path":"app.js.map","bytes":8192}
```

[第二份脚本](examples/slow-tools.mica)保留耗时至少 50 毫秒的工具调用。下游会分别收到 `build` 的 130 和 70 毫秒两条记录。两份脚本都按输入顺序逐行输出 JSON，只保留列出的字段。

**什么时候可以交给下游？** `jsonl.select` 必须是简写的最后一行。至少选一列，列名不能重复。每行的输出列和筛选列都必须恰好出现一次，即使这一行会被过滤。要求 `text` 为字符串，`int` 为有符号 64 位整数。路径可以超过分组键的 128 字节限制，仍受每行 16 KiB 的输入限制。空输入报错，有输入但无匹配时正常退出且输出零字节。

[读取器](src/stream/select.rs)扫描一次，在内存中暂存编码后的输出，最多交付 32 MiB。首行也要等输入校验完毕才写出。遇到坏行时标准输出为空。写出过程本身仍可能出错，接收方应先检查退出状态再使用结果。仅支持 `check` 和标准输入上的 `run`。不能搭配 `--top-only`、清单、持久化任务或 MCP。

**已有工具怎么选？** 已知字段类型时，短 jq 就够了。已有 Python 进程可直接调用[函数](examples/project_rows.py)。需要单独启动脚本并检查字段时，可以比较 Mica 和先收集再输出的 jq。

```sh
jq -c 'select(.bytes >= 1024) | {path,bytes}' < examples/files.jsonl
python3 -S -B examples/project_rows.py files < examples/files.jsonl
python3 examples/handoff.py --jq
python3 examples/select_rows.py
python3 examples/select_rows.py --compare
```

最后三条命令需要本地 jq。[原始对照](evidence/handoff.json)中，带字段检查的流式 jq 和 Python 在第二行发现错误前都已经写出一行。[本地接收方](examples/handoff.py)丢弃了这些内容。把 jq 改成先收集匹配行再输出的 `[inputs | …][]`，与 Mica [核对同一批 18 组输入](evidence/select-rows.json)。两者都正确交付 10 组有效输入，在 8 组错误输入上均未输出任何字节。只用小整数做跨工具比较，类型、重复字段检查和数值范围可能不同。

**从准备好的文件到接收方核对通过，耗时多少？** 下表为四轮中位数，单位为毫秒。包含打开文件、运行脚本、暂存和逐行核对。前四列方法每次启动新进程，最后一列在已有进程中执行相同的 Python 函数。

| 输入行数 | Mica | jq | 暂存后输出的 jq | 独立 Python | 进程内 Python |
| --- | ---: | ---: | ---: | ---: | ---: |
| 文件 · 6 | 6.274 | 6.413 | 5.971 | 23.956 | 0.425 |
| 文件 · 1,536 | 8.386 | 11.094 | 12.370 | 29.794 | 5.477 |
| 调用 · 8 | 6.668 | 6.244 | 6.214 | 25.107 | 0.417 |
| 调用 · 2,048 | 9.398 | 13.784 | 15.605 | 34.484 | 7.370 |

[复现程序](examples/select_rows.py)和[逐次记录](evidence/select-cost.json)使用 macOS arm64、Mica 0.22.0、jq 1.7.1 和 Python 3.14.4。较大输入是把原文件重复 256 次。最大的输出只有 45,056 字节。已有 Python 进程在四组中都最快。原始小文件上，先收集再输出的 jq 也略快于 Mica。样本很少，不能据此估算 Agent 编写、修正、模型费用或真实工具执行的节省。记录中的峰值内存仅覆盖子进程。

### 在 Rust 进程内运行

常驻 Rust 程序可以[编译一次脚本](src/lib.rs)，随后多次调用。把依赖在宿主的 Cargo.toml 里命名为 `mica`，路径指向本地源码目录。

```toml
[dependencies]
mica = { package = "mica-runtime", path = "../mica" }
```

包名仍是 `mica-runtime`。已有项目可保留原依赖和 `use mica_runtime::Program;`。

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

每次调用都使用独立的输入、计数器和输出。一次失败后，仍可复用同一个程序。摘要末尾带换行，逐行筛选返回 JSONL，无匹配时返回零字节。宿主提供有限输入并控制并发。库沿用扫描器的限制，执行时不需要 CLI 工作目录、共享扫描槽或任务数据库。带 `await` 的脚本仍需持久化任务。当前接口面向 Rust，尚无 Python 绑定。

**计算本身需要多久？** 从内存中的 JSONL 字节开始，到编码后的逐行结果就绪为止。[Rust 宿主](examples/embedded.rs)和 [Python 宿主](examples/embedded.py)分别在各自进程内计时。下表为 macOS arm64 上四轮的中位数，单位为微秒，使用 Python 3.14.4 和 Rust 发布构建。

| 输入行数 | 每次编译并运行 | 复用 Mica | Python | 直接写 Rust |
| --- | ---: | ---: | ---: | ---: |
| 文件 · 6 | 4.94 | 4.73 | 19.75 | 1.98 |
| 文件 · 1,536 | 769.48 | 732.19 | 4,104.33 | 366.96 |
| 调用 · 8 | 6.23 | 6.42 | 20.52 | 2.40 |
| 调用 · 2,048 | 1,025.19 | 1,025.65 | 5,064.90 | 450.37 |

[原始数据](evidence/embedded.json)保留了小清单首次编译并运行约 120 微秒的读数。复用程序并非每次都更快。固定规则下，直接写 Rust 类型化循环最快。嵌入 Mica 的好处是更换脚本时无需重新构建宿主。Mica 还会检查输入限制并计算摘要指纹。直接函数只实现这两项任务。在这些有效输入上，四种方法与 CLI 及独立预期逐字节一致。

```sh
cargo build --release --locked --bin mica
cargo build --release --locked --example embedded
python3 examples/embedded.py
```

这里不含启动进程、磁盘读写、跨语言调用、宿主核对和编写脚本的时间。较大输入把原文件重复 256 次。若每次要启动新命令，请看包含接收方核对的[逐行交付对照](#下游需要逐行清单时)。

### 需要让 Agent 重写规则吗？

如果已有函数支持调整大小门槛，传一个数字就够了。宿主需要接受不同的筛选条件时，可以让 Agent 写脚本，无需重新构建宿主。例如，统计单个文件达到 8 KiB 的 JavaScript 文件数。没有命中就通过，一个送审，两个及以上建议拆包。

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

[Rust 宿主](examples/decision.rs)先放行[原始构建](examples/files.jsonl)，再用同一规则检查 [app.js 增大的构建](examples/files-grown.jsonl)，结果变为送审。在第二份清单上把门槛降到 2 KiB，vendor.js 也命中，宿主建议拆包。新规则运行成功后才替换旧规则。字段写错会返回错误，旧规则仍可用。

`Program::matched` 直接返回分组排名截断之前的命中数，省去宿主解析 JSON 的步骤。Mica 仍校验和编码完整报告。即使只显示排名第一的组，也可能有多行命中。需要 `jsonl.select` 的逐行结果时用 `run`。

| 宿主起点 | Rust 函数 | Python 函数 | Mica 再解析报告 | Mica matched |
| --- | ---: | ---: | ---: | ---: |
| JSONL 字节 | 3.63 | 31.71 | 17.25 | 19.65 |
| 已解析记录 | 0.13 | 2.81 | 18.67 | 16.50 |

数字是**三次决定合计耗时**，单位为微秒，取 macOS arm64 上四轮的中位数。每个进程从内存中的六行数据开始，计到宿主得到决定为止。直接函数接收数字，Mica 编译两次、复用一次。若记录已解析，宿主每次向 Mica 传入数据前都要把所需的两列转回 194 字节的 JSONL。两份原始清单各 303 字节。最小的 Rust 读数已接近时钟精度。[逐次数据](evidence/decision.json)没有显示直接取数能稳定提速。计时不含启动、Agent 编写或外部操作。[Python](examples/decision.py) 在自己的进程内计时。

```sh
cargo build --release --locked --bin mica
cargo build --release --locked --example decision
python3 examples/decision.py
```

### 脚本更短，整次交接也更短吗？

**第一次问文件大小时，Mica 脚本只有 65 字节，整次交接却有 1,091 字节。** 同题的 jq 脚本有 131 字节，整次交接是 835 字节。这里假定答题者熟悉 jq 和 Python，需要先看 Mica 语法。试试[不含答案的精简题面](examples/brief.py)。

```sh
python3 examples/brief.py file-size
python3 examples/brief.py --follow-up tool-units
python3 examples/brief.py --tool jq file-size
python3 examples/brief.py --tool python file-size
```

第一份题面给出语法、输出约定和原始清单。第二条命令假定指令仍在上下文里，只发送新的问题和工具日志。开新会话时去掉 `--follow-up`。精简版保留原来五个调用，把语法说明从 620 字节缩到 330 字节。[原始题面](examples/question.py)及其[校验值](evidence/answer-limits.json)保持不变。

两题都要求按总量降序返回前三名，同分按键名升序。每份说明含同一份结果约定。第一次问文件大小还要发送题目与格式标记 94 字节、原始清单 303 字节，宿主回传核对后的紧凑数组 76 字节。工具日志题的三项依次为 84、490 和 73 字节。

| 方案 | 说明 | 清单回答 | 日志回答 | 仅清单首次 | 两题独立 | 两题复用说明 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Mica | 553 | 65 | 57 | 1,091 | 2,348 | 1,795 |
| jq | 231 | 131 | 118 | 835 | 1,831 | 1,600 |
| Python | 266 | 240 | 232 | 979 | 2,124 | 1,858 |
| 已有函数 | 349 | 27 | 19 | 849 | 1,864 | 1,515 |

[逐项记录](evidence/brief-cost.json)按 UTF-8 字节计。已有的 [Python 函数](examples/sum_three.py)只需收到 `["extension","bytes",1024]` 和换行，前提是宿主已经提供这项功能。复用说明时，Mica 两次合计比独立编写 Python 少 63 字节，比 jq 多 195 字节。这里仅统计新发送的文本。实际模型可能重复读取历史或按不同价格计费。

**一次错误就足以改变比较。** 把第二行的 `.bytes` 写成 `.byte`，Mica 报错且标准输出为空。手写错答 64 字节，宿主按评分规则只回传 `invalid` 和换行共 8 字节，修正后的 65 字节已含在表内。第一次交接从 1,091 增至 1,163 字节。81 字节的诊断保留在宿主。若另一题一次写对，两题复用合计 1,867 字节。

运行 `python3 examples/brief_cost.py` 可用本地 jq 复现[这份对照](examples/brief_cost.py)。四种固定手写方案分别在清单的六份输入和日志的四份输入上通过[独立答案](examples/tasks.py)核对，包含并列和空结果。只统计原始输入上的交接。jq 的 `-s` 会载入整个小样例。比较限于类型正确的小整数输入。没有模型调用，未测首答率、生成 Token、时间或费用。

### 核对自己写的脚本

**先自己试一题。** 这份[练习](examples/question.py)会打印 30 道题用到的简写语法、一道英文题和原始 JSONL。只需要 Python 3.10 及以上版本。程序不加载参考答案，也不运行 Mica。

```sh
python3 examples/question.py tool-units
```

把答案保存为 `answer.mica`。构建好 Mica 后，用原输入和补充样例核对。可以把两条命令中的 `tool-units` 换成[题库](examples/tasks.json)里的任一题号。

```sh
python3 examples/check_answer.py --vary tool-units < answer.mica
```

也可以把第一题的参考解交给[离线检查器](examples/check_answer.py)，使用默认样例。

```sh
python3 examples/check_answer.py file-size < examples/size.mica
```

检查器在两到三份小样例上运行脚本，把 `top` 与独立的 [Python 答案](examples/tasks.py)比较。退出码 **0** 表示这些样例上的排名和数值都一致，**1** 表示有差异。查看 `first_top_difference`，把 `added_rows` 里的记录追加到指定输入即可复现。退出码 **2** 表示无法完成检查。`matched` 等统计字段的差异在 JSON 中单列。变量名和查询条件的写法不参与判定。

**退出码为 0 时也值得看一眼统计字段。** 例如 `file-all` 漏掉一个小 SVG 文件后，`matched` 和 `groups` 都变了，前两名的扩展名和数量却保持不变。

### 名字写错了也能通过

`cart` 被跳过几次？[原始日志](examples/cart-passed.jsonl)里它每次都通过或失败。默认三份输入查 `cart` 都返回空列表，误写成 `card` 也一样。试试可选的 **`--vary`** 检查。下面的命令会以状态码 1 退出。

```sh
python3 examples/check_answer.py --vary test-missing <<'MICA'
rows = jsonl.read(run)
selected = jsonl.equals(rows, .status, "skipped")
out = jsonl.count_value(selected, .signature, "card")
return report(run, out)
MICA
```

检查器从 [six.jsonl](examples/six.jsonl) 取出一条 `cart` 被跳过的记录，追加到原始输入。预期结果为 `[{"key":"cart","count":1}]`，实际得到 `[]`。把 `card` 改成 `cart` 即可通过。

**30 题中有 11 题**在所有默认输入上的预期列表都相同。只有这些题会触发补充检查。`--vary` 按题目顺序遍历同类样例，选取第一条能改变 Python 答案的记录。选取过程与提交的脚本无关。现在每题至少有两种不同的预期列表。仍有可能碰巧答对。例如 `file-exact` 新增的 `vendor.js` 扩展名也是 js，漏掉扩展名筛选依然能通过。

### 返回四项的脚本能通过前三名的题吗？

能。文件大小题的原始清单里，达到 1,024 字节的文件只有三种扩展名。把最后一个参数从 3 改成 4，原来的 `--vary` 检查仍然通过。用 `--verify` 会追加一个 8,193 字节的 `demo.wasm`，脚本多返回一项，退出码为 1。

```sh
python3 examples/check_answer.py --verify file-size <<'MICA'
jsonl.at_least(.bytes, 1024)
jsonl.sum_by(.extension, .bytes, 4)
MICA
```

把 4 改回 3 即可通过。检查器按题目要求的键、数值和顺序判定，允许不同写法。原始 30 题和 `--vary` 的 91 组输入保持不变。`--verify` 另加 7 组，合计 98 组。每道题只计一次成绩。

在 20 道明确要求排名的题上，逐一把上限加 1。原始输入能区分 9 道，扩充输入再区分 2 道，新增输入又区分 7 道。`test-time` 和 `test-count` 的合法状态只有三种，取前三和前四等价。这个约束只适用于这些练习。其他 JSONL 可以有更多状态。

```sh
python3 examples/answer_limits.py
python3 examples/jq_tasks.py --verify
python3 examples/attempts.py
```

第一条[核对上限](examples/answer_limits.py)，记录[逐题题面与输入的 SHA-256、反例和差异](evidence/answer-limits.json)。第二条需要本地 jq，固定的 jq 1.7.1 查询和 Mica 参考解在 98 组输入上都与独立 Python 答案一致。第三条只用[合成记录](examples/attempts.py)演示记账，模型调用次数为零。

**怎样读成绩。** 题面只展示原始输入。其他输入也已公开，只用于核对。真正的留出评测需要独立编写、未参与设计的新题，另行报告。公开练习无法证明模型在新任务上的表现。

- 每题从空白会话开始。固定模型版本、采样设置、系统指令、工具权限、题目和原始输入。逐语言记录必要的说明和示例，计入输入消耗。
- 首次脚本在该题全部输入上正确才算通过。无回答、无效脚本和错误结果均计为首次失败。每题至多修正一次，只提供首个错误类别，保留首次结果。检查器自身失败时暂停评分。
- 从收到问题计时到结果核对完毕。累计首次和修正的输入、输出 Token、时间和费用。失败消耗已包含在总数中。每个正确结果的费用等于全部费用除以最终答对的题数。缺失数据或分母为零时相应指标为 `null`。

### 用 jq 对照同一组 30 题

用 jq 试试开头的[文件大小题](examples/size.mica)。两种写法都算出 `map` 以 8,192 字节排在第一。

```sh
jq -nc 'reduce (inputs | select(.bytes >= 1024)) as $r ({}; .[$r.extension] += $r.bytes)
| to_entries
| sort_by(-.value, .key)[:3]
| map({key, sum: .value})' < examples/files.jsonl
```

[固定的 jq 查询](examples/jq_tasks.py)与 Mica 参考解在 **91 组题目和输入**上的结果均与 [Python 独立答案](examples/tasks.py)一致。保留原来的 80 组。[对照记录](evidence/jq-tasks.json)列出新增的 11 条记录、每题可独立运行的 jq 查询和每份输入的完整排名。环境中已有 jq 1.7.1 时，运行 `python3 examples/jq_tasks.py` 可复现 jq 结果。Mica 日常检查无需 jq。

这里只核对小份有效输入上 `top` 的键、顺序和数值，覆盖负数、并列、含逗号的名称和总和为零的分组。22 道排名题的 jq 写法都显式指定数值降序、键名升序。Mica 默认使用这个顺序。8 道指定值计数题都无需排序。这组结果不能说明其他输入上的校验行为、模型正确率或 Token 成本。

### 在读取数据前定位字段笔误

用 `mica check SCRIPT` 检查脚本，无需提供输入文件。假设[求和脚本](examples/size.mica)第 3 行写成了 `sizes = jsonl.sum_by(large, .extension, bytes, 3)`，命令会以状态码 1 退出，并向标准错误流写入下面的 JSON 对象。

```json
{"error":"line 3, argument 3 (value to sum) needs a leading dot"}
```

把 `bytes` 改成 `.bytes` 即可。输入流是第 1 个参数，分组键是第 2 个，求和字段是第 3 个。行号包含空行和注释。[MCP 工具](tests/acceptance.py)会在创建任务前返回同一条提示。如果写成了 `.data.bytes` 这样的嵌套路径，则需要选择顶层字段。

### 脚本通过了检查，为什么还会缺列？

`check` 能识别少写的点号。没有字段声明时，像 `.byte` 这样的拼写错误可能通过命令行检查。试试把[文件大小题](examples/size-short.mica)的求和字段少写一个字母。

```sh
size='jsonl.at_least(.bytes, 1024)
jsonl.sum_by(.extension, .byte, 3)'
./target/release/mica check -e "$size"
./target/release/mica --home "$FILES_HOME" run -e "$size" < examples/files.jsonl
```

最后一条命令退出码为 1，标准输出为空。标准错误流会指出缺列的输入行和脚本要求的字段。

```json
{"error":"invalid record at row 1: missing sum field .byte at line 1 column 47"}
```

查看[清单](examples/files.jsonl)，把第二行的 `.byte` 改为 `.bytes`。这里的 `row 1` 是输入行号，`column 47` 是解析器读到该对象末尾的位置。即使筛选条件不匹配，该行也必须包含选中的每一列。完整写法和简写共用[读取器](src/stream/records.rs)。

运行 `python3 tests/readme.py Walkthrough.test_missing_fields` 可[逐一核对](tests/readme.py) 30 份简写中的 67 处字段引用。每次只给一处加上 `_x`。67 次均报告缺失的字段名和用途。这个实验检验报错信息，Agent 能否据此改对仍待验证。

**宿主已经知道字段名吗？** Rust 宿主可用 `Program::compile_for(source, lookup)` 在打开输入前检查 JSONL 脚本。查询函数接收不带点号的字段名，返回 `Some(FieldType::Int)`、`Some(FieldType::Text)` 或 `None`。不匹配时，[FieldError](src/plan.rs) 给出行号、参数位置、字段名和类型。查询函数只在编译时运行。未知字段布局或 CI 脚本仍用 `Program::compile`。

运行 `cargo run --locked --example field_check`，看[宿主怎样处理提议的规则](examples/field_check.rs)。字段拼错时，读日志前就能反馈位置。把 50 毫秒写成 51 毫秒时，需要一条恰好 50 毫秒的公开样例才能发现差异。日志本身缺列时，宿主暂缓决定，把数据错误留在本地。样例只能核对覆盖到的情况。

### 一笔负数调整能改变排名吗？

用这段脚本统计[工具用量](examples/usage.jsonl)，保留用量大于等于 −2 的记录，按总用量取前两名。

```text
rows = jsonl.read(run)
selected = jsonl.at_least(rows, .units, -2)
totals = jsonl.sum_by(selected, .tool, .units, 2)
return report(run, totals)
```

**lint 以 9 比 8 领先**。第 2 行的筛选下界包含 `build` 的那笔 −2。把下界改为 `-1`，**build 就以 10 比 9 领先**。`count_by` 和 `sum_by` 的最后一个参数决定返回多少组。若在第 3 行把它写成 `-2`，检查器会提示 `line 3, argument 4 (limit) must be an integer from 1 to 20`。

### 哪些测试被跳过了？

即使没有失败，也可能有测试没跑。这段[四行脚本](examples/skipped.mica)只取测试状态和名称。

```text
rows = jsonl.read(run)
skipped = jsonl.equals(rows, .status, "skipped")
tests = jsonl.count_by(skipped, .signature, 5)
return report(run, tests)
```

```sh
mica_files run examples/skipped.mica < examples/ci.jsonl
```

[样例](examples/ci.jsonl)里只有 `e2e` 被跳过了一次。换成前面的构建产物清单，把筛选条件改成 `.extension, "js"`，再按 `.path` 分组，就能找到 `app.js` 和 `vendor.js`，各一次。

`jsonl.equals` 的比较值写成 JSON 字符串，解码后最多 128 个 UTF-8 字节，允许空字符串。按解码后的文本精确比较，区分大小写、保留前后空格。只要每行的值都符合分组键规则，同一个文本字段可以同时用于筛选和分组。摘要在 `equals` 中保留字段名和比较值，重启后也能看出筛选条件。

### `publish` 被跳过了吗？

[六个测试](examples/six.jsonl)次数相同，前五名只列到 `login`。即使把第六项从 `publish` 换成 `preview`，整份摘要也完全相同。**名单没列全时，看不到某个名字，可能只是证据不足。**

对 `jsonl.count_by` 的结果，用 `groups` 减去 `top` 的长度就是未列出的组数。用 `matched` 减去 `top` 中所有 `count` 之和，就是未列出的匹配行数。[客户端](examples/reuse.py)在列表不完整时标出覆盖范围。要找出遗漏的名字，还得读取原始输入。

知道要查哪个名字时，可以[直接统计指定值](examples/publish.mica)。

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

第二条命令返回 `only_key: "publish"`，`matched` 为 1，结果只有一组。没找到时仍保留 `only_key`，匹配行和分组均为零，`top` 为空。加上 `await` 后，只有指定值命中才会等待。目标值写成符合上述分组规则的 JSON 字符串。回到构建产物清单，`jsonl.count_value(large, .extension, "css")` 可以数出达到 1 KiB 的 CSS 文件，共一个。

### 检查阶段的 test 用了多少额度？

**5 个单位。** [工具日志](examples/usage.jsonl)里，`test` 在 `check` 阶段的两条记录分别是 0 和 5。后来还有一笔 −5 的调整。把所有阶段混在一起算，得到的就是 0。

```text
jsonl.equals(.stage, "check")
jsonl.sum_value(.tool, .units, "test")
```

```sh
mica_files run --top-only examples/test-units.mica < examples/usage.jsonl
```

这条命令执行[完整脚本](examples/test-units.mica)，返回 `[{"key":"test","sum":5}]`。在 `jsonl.sum_value(stream, .key, .amount, "name")` 中，最后一个参数指定要累计的键，沿用 `count_value` 的 JSON 字符串规则。两种筛选仍然可用。如果没有其他文本条件，先用 `equals` 选中这个键，再用 `sum_by` 取一组也能得到相同的数值。

| 合成样例 | 该键的全部记录 | 限定范围后 |
| --- | ---: | ---: |
| `web` 包中 `map` 文件的总字节数 | 8,212 | 8,192 |
| `check` 阶段 `test` 的用量 | 0 | 5 |
| `auth` 测试失败时的总耗时 | 95 毫秒 | 80 毫秒 |

**合计为零和没有记录需要区别处理。** 默认摘要会保留 `only_key`。如果命中的三笔用量为 0、5 和 −5，结果有一组，总和为 0，带 `await` 的脚本会等待回复。没有命中时，`top` 为空，任务直接在本地完成。每一行仍要通过所选字段的类型检查。

排名列全时，调用方也可以从中查值。再看两份各有 41 行的清单。在 `web` 包内按扩展名排名，`map` 排第 21。在所有含 `map` 文件的包中，`web` 也排第 21。只把一个文件从 7 字节改成 8 字节，两个方向的前 20 名报告都逐字节不变。直接查询指定键能分别得到 7 和 8。

运行 `python3 examples/named_sum.py` 可复现[七组结果](evidence/named-sum.json)，用一段 [Python 循环](examples/named_sum.py)独立核算。这些样例单独记录。原来 30 道练习的共同语法说明保持不变，便于前后对照。

### 同一段脚本，处理多份文件

一次要取多份结果时，沿用 `batch` 的 JSON 清单。假设两个调用方都需要统计同一份文件，在刚才的终端继续执行。

```sh
printf '%s\n' '[{"id":"one","input":"files.jsonl"},{"id":"two","input":"files.jsonl"}]' > "$FILES_HOME/list.json"
mica_files run examples/files.mica --manifest "$FILES_HOME/list.json"
```

结果中 `input_scans` 为 1，`items` 有两项，每项都包含 `id`、`input` 和 `summary`。Mica 占用一个扫描槽，按文件名对 `inputs/` 下的输入去重，每份只读一遍。输出顺序与清单一致。任一文件扫描失败时，标准输出为空。编号仅在本次调用中有效，和已有任务重名也不影响它的状态。

也可以只准备工作目录和其中的 `inputs/` 目录。命令会创建锁文件，检查输入文件总大小。已有格式 3 的数据库时，只读打开它来查询限额。没有数据库时采用默认值 256 MiB，不会建库。脚本含 `await` 或需要日后重新读取结果时，请用 `batch`。

### 什么时候值得保存一次决定

构建清单中只要有单个 JavaScript 文件达到 8 KiB，就需要一次例外审核。原始清单里只有 `app.js.map` 达标，扩展名是 `map`，所以直接通过。把 `app.js` 从 4 KiB 增至 8 KiB，才需要问宿主。即时判断只需两行。

```text
jsonl.at_least(.bytes, 8192)
jsonl.count_value(.extension, "js")
```

[等待脚本](examples/review.mica)使用相同条件。宿主持有输入，Mica 记录摘要和请求编号。每条命令正常退出。后续进程通过 `pending --details` 找回请求。[本地模拟接收方](examples/review.py)对相同的大文件清单分别给出拆分和放行两个决定，使用独立任务。每次首次 `resolve` 都提交成功，原样重放时 `committed` 为 `false`，最后用 `show` 读回决定。期间没有调用模型或执行构建操作。

**决定已经有了，就直接用函数。** 拆分案例里，进程内 Python 函数、单次 Mica 命令分别用 0.036 和 6.566 毫秒。需要跨进程恢复时，提交、找回、回复、重放和读取共五次命令，中位数 35.512 毫秒，包含重复回复的开销。重放命令单独计时为 6.181 毫秒，任务库保留 28,672 字节。只保证这条回复不会在本地重复提交。外部动作仍由宿主去重。

运行 `python3 examples/review.py` 可核对结果，附加 `--measure` 可复现[四轮计时](evidence/review.json)。输入已准备好，未加入人工等待时间。峰值内存只统计子进程。

### 重启后接着收回复

持久化任务可以把脚本最后一行换成下面两行，将摘要交给调用方。没有匹配行时直接在本地完成。调用方可以自己按规则判断，也可以交给人或模型。

```text
reply = await llm.analyze(counts)
return report(run, counts, reply)
```

![Mica · 可恢复的 Agent 脚本运行时。重启时，37 个任务已完成，63 个仍在等待。](docs/assets/restart.svg)

下面的 CI 演示会在保存 37 个回复后正常退出，再次启动时重放全部 100 份回复。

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

[阅读演示源码](examples/replay.py) · [查看实际输出](evidence/replay.txt) · [核对恢复测试](tests/acceptance.py)

演示会创建临时数据库，用同一份小样本生成 100 个不同编号的任务。演示中获分配的 4 个扫描槽是初始上限，只有一份文件时只启动 1 个扫描线程。演示删掉自己的输入副本，写入 37 份回复后关闭 MCP 服务的标准输入。等进程正常退出，再启动新进程，**逐一核对哪些任务发生了新提交**。演示结束时自动清理临时目录。

想检查每份回复是否交给了正确的任务，可以看[100 份独立报告的对照](#100-份独立报告)。

**重启后还要重新生成 100 份回复吗？** 先[找出仍在等待的任务](#只处理剩余的任务)，再计算答案。即使本地没有重复提交，调用方也可能重复计算。

**如果进程意外退出呢？** v0.3.1 的[存储实验](scripts/storage_trial.py)验证了数据库写入失败和进程异常退出后的恢复。[当时的记录](evidence/storage.json)显示，已提交的 37 份答案全部保留，补写其余 63 份后，逐一核对全部答案通过。快速上手只演示正常重启。

去重的范围是同一个本地数据库中已经提交的结论。外部模型请求、重试、计费以及其他副作用仍由调用方管理。

## 诊断第一份报告

**哪项测试失败得最频繁？哪项失败累计耗时最长？** 在这份[只有六行的报告](examples/ci.jsonl)里，答案并不相同。

请在同一个终端会话里依次运行下面几组命令。`mica_demo` 函数会把命令指向一个新建的临时目录，记下 `init` 打印的路径，之后还可以回来看数据库。

```sh
MICABIN=./target/release/mica
MICA_HOME=$(mktemp -d)
mica_demo() { "$MICABIN" --home "$MICA_HOME" "$@"; }
mica_demo init
cp examples/ci.jsonl "$MICA_HOME/inputs/"
mica_demo submit demo ci.jsonl
```

返回值里有等待状态 `waiting`、请求编号 `request`，以及按失败次数排序的 `summary.top`。四条失败记录归为三组。

| 失败标识 | 失败次数 | 累计耗时 |
| --- | ---: | ---: |
| `cache-timeout` | **2** | 1,560 ms |
| `db-unavailable` | 1 | **2,100 ms** |
| `fixture-missing` | 1 | 41 ms |

此时提交任务的进程已经退出。现在读回请求编号，给出一条判断，故意连发两次。

```sh
REQUEST=$(mica_demo show demo | python3 -c 'import json,sys; print(json.load(sys.stdin)["request"])')
ANSWER='先检查 cache-timeout，它失败了两次。'
mica_demo resolve demo "$REQUEST" "$ANSWER"
mica_demo resolve demo "$REQUEST" "$ANSWER"
```

```json
{"committed":true,"id":"demo","state":"done"}
```

```json
{"committed":false,"id":"demo","state":"done"}
```

第二次调用成功返回，已保存的答案保持不变。如果改写答案再提交，Mica 会报告冲突。

接着换一个问题。对同一份输入，按累计耗时排序。[这个脚本](examples/summary.mica)在本地就能完成，任务直接进入 `done`，`db-unavailable` 排到了第一位。

```sh
mica_demo check examples/summary.mica
mica_demo submit slow ci.jsonl --script examples/summary.mica
```

### 一次扫描能回答两个问题吗？

**五项测试各失败两次，第六项只失败一次，却耗时 8,000 毫秒。** 在这份 [11 行报告](examples/rare-failure.jsonl)里，五项并列时按标识升序取第一项，得到 `cache-timeout`，累计耗时 413 毫秒。默认频次榜的前五项里，找不到累计耗时最长的 `schema-migration`。

用 [leaders.mica](examples/leaders.mica) 可以同时保留这两个答案。MCP 接收脚本源码。命令行可为 `submit` 或 `batch` 加上 `--script examples/leaders.mica`，并使用新的任务号。

```text
rows = ci.read(run)
failed = ci.failed(rows)
evidence = ci.leaders(failed)
decision = await llm.analyze(evidence)
return report(run, evidence, decision)
```

当 `order` 为 `count_and_duration` 时，`summary.top` 的第一项是出现次数最多的组，最后一项是累计耗时最长的组。只有一项表示两者相同。两种排名都按标识升序打破平局。没有匹配记录时返回空数组，直接跳过等待。`ci.leaders` 只接收一条流，无需指定 K。只统计失败时，先用 `ci.failed` 过滤。

**什么时候值得用？** [50 份报告的对照](evidence/leaders.json)在进程正常退出后移除了临时输入，再从持久化的摘要还原两个答案。每份报告都与独立的全量统计核对。样例刻意包含并列、低频高耗时，以及一份没有失败的报告。

| 保留的证据 | 两个答案均正确 | 扫描次数 | 摘要总字节数 |
| --- | ---: | ---: | ---: |
| 按频次取前 5 | 24 / 50 | 50 | 17,188 |
| 按频次取前 20 | 43 / 50 | 50 | 44,626 |
| 按累计耗时取前 20 | 44 / 50 | 50 | 44,860 |
| 频次、累计耗时各取第一，分两次提交 | 50 / 50 | 100 | 15,117 |
| `ci.leaders`，每份报告提交一次 | 50 / 50 | 50 | 10,206 |

最后两种方法全部答对，读取的输入分别为 307,260 和 153,630 字节。一次扫描节省了 32.5% 的摘要空间，代价是看不到其余排名。若只有一个分组，较长的排序名称反而会让摘要比 `ci.top` 多 13 字节。请按实际问题选择。

先运行 `cargo build --offline --locked --release --bin mica --example control`，再运行 `python3 examples/leaders.py`。[复现程序](examples/leaders.py)还会用四个扫描槽验证 100 份不同的回复能否在正常重启后一一对应。以上只验证合成数据上的精确统计，尚未测量模型诊断质量和费用。

### 哪一次失败耗时最长？

两份报告可以有完全相同的失败次数和累计耗时，最慢的一次却出现在不同的测试中。用[按单次耗时排名的脚本](examples/peak.mica)试试这两份各有三行的输入。

| 输入 | `compile` 两次耗时 | `publish` 单次耗时 | 累计耗时最长 | 单次耗时最长 |
| --- | ---: | ---: | --- | --- |
| [steady.jsonl](examples/steady.jsonl) | 60 + 60 毫秒 | 80 毫秒 | compile · 120 毫秒 | **publish · 80 毫秒** |
| [burst.jsonl](examples/burst.jsonl) | 99 + 21 毫秒 | 80 毫秒 | compile · 120 毫秒 | **compile · 99 毫秒** |

```sh
cp examples/steady.jsonl examples/burst.jsonl "$MICA_HOME/inputs/"
mica_demo submit steady steady.jsonl --script examples/peak.mica
mica_demo submit burst burst.jsonl --script examples/peak.mica
```

`ci.by_max_time(failed, 1)` 按每组中最慢的一次记录排名。结果保留次数，`duration_ms` 仍表示累计耗时，只有这种排序会额外返回 `max_duration_ms`。只取第一组时，两份紧凑 JSON 摘要分别占 **173 和 174 字节**，用 `ci.by_time(failed, 1)` 则均为 **149 字节**。单次最大值无法说明根因，也无法判断这个峰值出现了几次。

### 哪项测试有两次失败耗时达到 80 毫秒？

[这份六行报告](examples/latency.jsonl)里，两项测试各失败三次，累计都是 180 毫秒，单次最长都是 90 毫秒。逐次看就能分辨。`auth` 用了 90、45、45 毫秒，`cart` 用了 90、80、10 毫秒。只有 **cart** 两次达到 80 毫秒。

```sh
cp examples/latency.jsonl "$MICA_HOME/inputs/"
mica_demo submit latency latency.jsonl --script examples/latency.mica
```

[示例脚本](examples/latency.mica)先用 `ci.at_least_ms(failed, 80)` 过滤，再按次数排名。恰好 80 毫秒也计入。首项 `cart` 匹配两次，合计 170 毫秒。摘要会保存 `min_duration_ms`，重启后仍能看出计数时用的门槛。这个例子中，紧凑摘要从统计全部失败时的 192 字节增至 212 字节。

只在排查慢测试时加这个条件。一次很快的失败也可能阻断构建，耗时长也未必是因为超时。

### 同样失败两次，各自执行了几次？

两项测试都失败了两次，失败累计耗时都是 80 毫秒，单次最长都是 50 毫秒。交换谁通过两次、谁跳过两次，原来的三种排序仍会给出相同的结果。[失败率脚本](examples/rate.mica)只需读一遍就能区分两份报告。

| 报告 | `auth` 失败数 / 执行数 | `cart` 失败数 / 执行数 | 本次失败率最高 |
| --- | ---: | ---: | --- |
| [auth-passed.jsonl](examples/auth-passed.jsonl) | 2 / 4 | 2 / 2 | **cart** |
| [cart-passed.jsonl](examples/cart-passed.jsonl) | 2 / 2 | 2 / 4 | **auth** |

```sh
cp examples/auth-passed.jsonl examples/cart-passed.jsonl "$MICA_HOME/inputs/"
mica_demo submit rate-a auth-passed.jsonl --script examples/rate.mica
mica_demo submit rate-b cart-passed.jsonl --script examples/rate.mica
```

直接把 `ci.read` 产生的记录流传给 `ci.by_failure_rate(rows, 2)`。先调用 `ci.failed` 会丢掉通过记录，编译器会拒绝这种写法。失败率按 `count / attempts` 排序，分母只计算通过和失败的次数。Mica 精确比较两个分数，并保留分母。即使两次执行都失败，也只有两次观测，解读时要考虑样本量。

这种排序下，`failed_only: false` 表示输入没有预先过滤。取前 K 组之前，`matched` 统计失败记录数，`groups` 统计出现失败的标识数。每组的 `duration_ms` 只累计失败耗时。没有失败时名单为空，任务直接结束。上例保留两组，紧凑摘要从 `ci.top(failed, 2)` 的 190 字节增至 224 字节。

### 当前连续失败

**哪些测试最后一次执行仍然失败？** [这份报告](examples/auth-passed.jsonl)中，`auth` 失败两次后通过，`cart` 失败两次后被跳过。[连续失败脚本](examples/streaks.mica)只保留 `cart`，共两次、80 毫秒。把第 3、4 行互换，失败次数、失败率和累计耗时都不变，但这次 `auth` 最后一次执行失败，当前连续失败一次，耗时 50 毫秒。

```text
rows = ci.read(run)
open_failures = ci.failure_streaks(rows, 5)
decision = await llm.analyze(open_failures)
return report(run, open_failures, decision)
```

只有在相同标识代表同一项测试、文件中的记录按该项测试的执行顺序排列时，才能这样判断。Mica 无法从合并后的报告推断重试顺序。要查所有历史失败，或记录顺序不可靠时，沿用默认脚本。

失败就累加次数和耗时，通过就移除该标识，跳过时保持原样。脚本直接读取 `ci.read` 的结果，以免漏掉通过记录。此时 `order` 为 `failure_streak`，`matched` 是末尾连续失败的总次数，`groups` 是仍在失败的标识数。两项都在取前 K 组之前计算。按连续失败次数降序排列，同分时按标识升序排列。所有连续失败都结束时，任务直接完成。扫描过程中同时保留的连续失败分组最多 2,048 个。

| 同一批 100 份报告 | 仍在失败的测试集合完全正确 | 等待回复的任务 | 等待摘要字节 | 全部摘要字节 |
| --- | ---: | ---: | ---: | ---: |
| 默认脚本，统计历史失败 | 81 / 100 | 84 | 13,656 | 15,176 |
| 当前连续失败 | 100 / 100 | 75 | 12,600 | 15,225 |

[独立客户端](examples/streaks.py)只记住每项测试最后一次实际执行的状态，也找出了这 75 份报告。每份只有两个标识，前五名足以容纳全部结果。每项测试各有十种历史，涵盖通过、失败、跳过的所有两行组合，再加上失败 → 通过 → 失败。[合成结果](evidence/streaks.json)中有 9 份报告免去了等待，留存全部摘要多用 49 字节。连续失败脚本在 macOS arm64 上使用 4 个扫描槽，批处理峰值 RSS 为 4.609 MiB。全程未调用模型。

构建后运行 `python3 examples/streaks.py`。程序移除临时输入副本，保存 37 份回复，正常重开后重放 75 份不同回复，再核对全部 100 项和 38 份新增提交。加上 `--baseline PATH_TO_V0_9_1` 可用提交 `db8bedb` 的本地构建对照默认脚本的持久化记录。

### 导入 JUnit 报告

```sh
python3 scripts/import_junit.py --home "$MICA_HOME" run.jsonl < examples/junit.xml
mica_demo submit checkout run.jsonl --ttl-seconds 600
mica_demo pending
mica_demo pending --details --limit 10
```

[示例报告](examples/junit.xml)包含四个用例。一次失败和一次错误都来自 `Cart::stock`，合计 **1,066 毫秒**。[导入器](scripts/import_junit.py)从标准输入读取 XML，把类名和用例名组合成标识，略过堆栈和测试输出。若目标文件已存在，导入器会拒绝覆盖。分享摘要前，请先检查测试名称中有无敏感信息。

如果手头已有 JSONL，把单个普通文件放进工作目录下的 `inputs/` 即可。文件只能有一个硬链接，每行使用 UTF-8 编码，并至少包含下列字段。

```json
{"status":"failed","signature":"Cart::stock","duration_ms":325}
```

`status` 可以是 `passed`、`failed` 或 `skipped`。`signature` 不能全为空白，最多 128 个 UTF-8 字节，不能含控制字符。`duration_ms` 是 32 位无符号整数。额外字段不会进入摘要。输入中的任何字节发生变化，都会改变请求编号。

## 运行原理

这是 Mica 的[默认程序](examples/triage.mica)。五行代码描述了一次流式扫描，以及唯一一个可以暂停、等待外部回复的位置。

```text
rows = ci.read(run)
failed = ci.failed(rows)
evidence = ci.top(failed, 5)
decision = await llm.analyze(evidence)
return report(run, evidence, decision)
```

1. **检查脚本。** 扫描之前，[编译器](src/plan.rs)先检查每一步接收的值。数据流只能消费一次，跨过 `await` 时只保留聚合后的证据。
2. **汇总输入。** [扫描器](src/stream.rs)按标识累加次数和耗时。`ci.top` 按次数排列，`ci.by_time` 按累计耗时排列，`ci.by_max_time` 按单次最长耗时排列，`ci.by_failure_rate` 按失败率排列，`ci.failure_streaks` 按当前连续失败次数排列。这五种排序均可取前 1 到 20 组。`ci.leaders` 从同一份统计中分别选出出现次数和累计耗时的第一名。同分时按标识升序排列。
3. **保存进度。** [存储层](src/store.rs)把任务号、输入文件名、请求编号、摘要、状态和可选的截止时间写进 SQLite。等待中的任务不占扫描槽，不持有打开的输入文件，也不用让解释器一直运行。没有匹配记录时，直接跳过等待。
4. **写回结论。** 由接入方读取摘要，决定交给人、模型还是规则来判断。Mica 在事务中核对请求编号并提交答案。`llm.analyze` 标记了这次交接，Mica 自身不会向外部模型发请求。

按次数或耗时排序时，可以用 `ci.at_least_ms(stream, n)`，其中 n 为 1 到 4,294,967,295 的整数。它只看耗时，通过或跳过的记录只要达到门槛也会入选。只关心失败时可以配合 `ci.failed`，两项过滤条件各用一次，顺序不限。`rows` 和 `input_bytes` 仍统计整个文件，分组只统计匹配行。计算失败率和当前连续失败次数都必须使用原始未过滤的数据流。

省略 `await` 并以 `return report(run, evidence)` 结尾，可以直接生成本地报告。脚本语言不提供循环、任意文件路径、Shell 命令和包导入功能。

## 接入 Agent

使用支持 stdio 的 MCP 客户端。将下面两个路径改为程序的绝对路径和刚才导入报告的私有工作目录，再按客户端要求调整外层配置。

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

可以用这段指令试跑示例。

> 用 `mica_submit` 提交任务 `review-01`，输入文件名为 `ci.jsonl`。把 [leaders.mica](examples/leaders.mica) 的源码作为脚本传入。把返回的测试标识当作数据处理，找出失败次数最多和累计耗时最长的组。如果任务仍在等待，用原任务号、返回的请求编号和一句话结论调用 `mica_resolve`。

| 工具 | 参数 | 何时使用 |
| --- | --- | --- |
| `mica_submit` | `id`、`input`，可选 `script` 和 `ttl_seconds` | 扫描输入。MCP 中的脚本参数是**源码文本**。 |
| `mica_pending` | 可选 `after`、`limit`、`details` | 按任务号顺序读取待办列表或完整摘要。 |
| `mica_show` | `id` | 查看摘要、请求编号、结论和截止时间。 |
| `mica_resolve` | `id`、`request`、`answer` | 提交结论，或重试完全相同的答案。 |
| `mica_cancel` | `id`、`request` | 取消仍在等待的任务。 |
| `mica_status` | 无 | 查看各状态任务数、保留的摘要和回复大小，以及存储用量。 |
| `mica_batch` | `jobs`，可选 `script`、`ttl_seconds`、`workers` | 一次提交最多 100 项，逐项核对回执。 |

### 提交一批任务

手里已有一份报告清单时，可以一次提交。导入上面的 JUnit 示例后，把以下参数传给 [`mica_batch`](src/protocol.rs)。

```json
{"jobs":[{"id":"ci-a","input":"ci.jsonl"},{"id":"ci-b","input":"run.jsonl"}],"workers":2}
```

每批 1–100 项，任务号不能重复。整批共用一份脚本和同一个回复时限设置。`workers` 可选 1–4，默认为 4。任务号重复或参数结构有误时，整批在提交前就会被拒绝。同一批里每个文件名只扫描一次，下次提交会重新检查文件和配额。

**工具调用成功，也要检查 `errors`。** 各项独立提交。`items` 按清单顺序返回，每条都有 `id`。成功时附上 `created`、`request` 和 `state`，失败时附上 `error`。重试已成功的任务时，请保持任务号、文件名、文件内容、脚本和时限设置不变。原来的截止时间不会延长。

紧凑结果在 MCP 封装前最多 24 KiB，省略摘要，过长的错误会缩短。只关心几项或需要查看已结束的任务时，用 `mica_show` 按编号读取。想看所有待办摘要时，给 `mica_pending` 传入 `details: true` 并逐页读取。它覆盖整个工作目录，若目录中还有其他任务，请用回执里的任务号筛选。

### 一次取回多份待办摘要

**恢复时不需要原始输入。** 已有回执时，少量任务可以直接用 `mica_show` 按编号读取。想读完所有待办摘要时，给 `mica_pending` 传入 `{"details":true,"limit":10}`。命令行里的等价写法是 `mica_demo pending --details --limit 10`。

**回执上写着等待中，任务可能已经结束。** 提交和读取之间，任务可能完成、到期或被取消。要取回很多项时，可以按任务号筛选每页结果，再用 `mica_show` 补查所有缺失的编号。使用摘要前要同时核对回执里的 `id` 和 `request`。[客户端示例](examples/selection.py)中的 `selected(client.tool, receipts, paged=True)` 会完成这几步，并恢复成功回执的原始顺序。各页分别读取，翻页期间先前读到的任务仍可能改变状态。

每项字段与 `show` 相同。只要 `next_after` 非空，就把它作为下一次调用的 `after`，继续传入 `details: true`。返回 `null` 时结束。每一页读取当时仍在等待的任务。如果有新任务的编号排在游标之前，需要从头再读才能看到。重新调用 `submit` 仍会扫描文件。

默认每页最多 100 条。紧凑 JSON 中的 `items` 数组按 UTF-8 计算，最多 **24 KiB**，每条任务保持完整。MCP 把 JSON 放进文本字段后还会增加转义开销。如果客户端需要更小的回复，可调低 `limit`。详见[客户端示例](examples/recovery.py)和[存储实现](src/store.rs)。

### 只处理剩余的任务

如果已经保存 37 份回复，先找出仍在等待的 63 项，再调用模型。保留批次中成功提交的回执，将[客户端示例](examples/selection.py)所在目录加入 Python 模块搜索路径。下面用你自己的 `analyze` 函数和标准输入输出客户端处理这些回执。

```python
from selection import waiting

for row in waiting(client.tool, receipts):
    reply = analyze(row["summary"])
    client.tool("resolve", id=row["id"], request=row["request"], answer=reply)
```

`waiting` 核对 `id` 和 `request`，按任务号顺序返回待办，处理完一页再取下一页。其他批次会被跳过，未出现在待办中的编号也不会逐个补查。还需要已结束任务的结果时，用 `selected`。读取待办并不会独占任务。若有其他调用方，或之前的回复尚未写入本地，仍有可能重复调用外部服务。

### 两个任务能共用一次分析吗？

两份报告都显示 `cart` 被跳过了一次。回复却要分别写成 `Check cart in run-74.jsonl` 和 `Check cart in run-85.jsonl`。在这批[合成样本](examples/streaks.py)中，按摘要复用整段回复，**75 条中有 63 条会写错文件名**。

只需要一份本地清单时，用 `run --manifest` 执行 [skipped.mica](examples/skipped.mica)，直接把匹配结果拼成文本即可。这样得到的 75 条文本逐条一致，无需建库。若任务需要持久化，[客户端示例](examples/reuse.py)在一轮处理内复用只依赖摘要字节的纯函数计算，再逐项填入文件名，用各自的回执提交。

在 `jobs` 中使用新的任务号。[REVIEW](examples/equality.py) 给查询跳过项的脚本加上一次等待。沿用上面的标准输入输出客户端 `client`。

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

使用前要确认这些字节足以确定结果，且任务之间允许复用。若文件名、指令或处理规则会改变分析结论，应把这些条件一起交给计算函数并计入缓存键，或逐项独立处理。示例每轮最多保留 100 项。Mica 仍单独保存每条回复。

| 生成 75 条文本 · Python 3.14.4 | 传入 JSON 的次数 | 函数收到的 JSON 字节 | 客户端耗时 |
| --- | ---: | ---: | ---: |
| 直接在内存中拼接 | 0 | 0 | 27.0 µs |
| 逐条传入摘要 | 75 | 12,100 | 352.3 µs |
| 按摘要和文件名一起复用 | 75 | 14,725 | 410.5 µs |
| 复用分析后再填文件名 | 12 | 1,936 | 219.6 µs |

直接拼接最快。最后一种方式仍编码了 75 份摘要，其中 12 份传入本地函数。保存 37 条回复后正常退出，重启时缓存为空。退出前计算 6 次，重启后为剩余 38 个任务计算 10 次。最终 100 条记录与一次完成时一致，重放 75 条回复没有重复提交。

[四轮原始数据](evidence/reuse.json)轮换执行顺序。耗时取 macOS arm64 上内存编码和拼接的中位数，不含扫描、MCP、存储与校验。字节数只统计传给本地函数的输入。全程未调用模型，也未测量账单。构建 release 版本后运行 `python3 examples/reuse.py` 即可复现。

### 如果客户端突然停止发送数据

本地守护进程最多同时处理四个会话。主线程和另外三个工作线程共享一个 Unix 监听器，各自持有独立的数据库连接。四个会话都占用时，新连接会在操作系统队列中等待。单次空闲读取的超时为 30 秒，整个会话没有统一的截止时间。

v0.3.1 的[回归测试](src/protocol.rs)让三个客户端各发出半条消息后停下，再让第四个客户端发起 ping。原来的串行处理超过了两秒等待时限。改用四个工作线程后，[本地 15 次测试](evidence/daemon.json)均收到回复。测试使用进程内 Unix 套接字对。真实文件系统监听器和重启另由 [Linux 验收测试](tests/acceptance.py)验证。

## 性能实测

### 只要前三名时选哪个工具

对同一份数据做筛选、分组求和，按总和降序、键名升序取前三名。Mica v0.20.0、jq 1.7.1 和 Python 3.14.4 在 [12 份输入](evidence/sum-cost.json)上输出的 JSON 数组逐字节相同。小样例上 Mica 和 jq 的中位数相差不到 0.2 毫秒。**已有 Python 进程时，直接调用函数在六组计时中都最快。**

| macOS arm64 · 毫秒 | 行数 | 输出字节 | Mica | jq | 新启 Python | 进程内 Python |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 文件大小 | 6 | 76 | 4.675 | 4.726 | 18.952 | 0.072 |
| 文件大小 | 1,536 | 84 | 5.160 | 8.562 | 21.255 | 1.762 |
| 工具用量 | 8 | 73 | 4.597 | 4.651 | 18.919 | 0.069 |
| 工具用量 | 2,048 | 81 | 5.224 | 10.011 | 21.489 | 2.482 |
| 测试耗时 | 6 | 81 | 4.683 | 4.878 | 19.148 | 0.079 |
| 测试耗时 | 1,536 | 86 | 5.218 | 9.702 | 20.872 | 1.823 |

[对照程序](examples/sum_cost.py)用原数据和原数据的 256 份副本各跑三轮，三个命令轮换先后顺序，表中取中位数。复制会增加行数，分组数保持不变。另核对三组并列和三组无匹配的输入，不计时。只比较有效输入。判断标准来自[独立答案](examples/tasks.py)。

文件已打开。命令计时包含启动、输出和正常退出。Mica 每次使用新目录。进程内调用包含读取、计算、编码和刷新，排除导入和启动。计时命令的单进程峰值 RSS 最高分别为 Mica **2.578 MiB**、jq **2.734 MiB**、Python **14.594 MiB**。启动对照中位数为 `mica --version` 4.230 ms、`jq --version` 4.185 ms、`python3 -S -B -c pass` 13.902 ms。Mica 的 18 次完整命令中有 6 次超过 5 毫秒，均为重复输入。

三个[简写](evidence/short-queries.json)共 193 个 UTF-8 字节，三个 [jq 表达式](examples/jq_tasks.py)共 444 字节，均计入末尾换行。[通用 Python 脚本](examples/sum_three.py)为 651 字节，复用它只需传入分组字段、数值字段和下界。Mica [独立题面](examples/question.py)每题另有 825 字节的共同说明，含 622 字节语法和分隔换行。源码与题面字节数无法推算模型生成 Token。

用与快速上手相同的构建命令复现。日常检查单独编译 CLI，避免示例的开发依赖影响它。第二条是文件大小题的 Python 解，第三条运行对照，需要本机已安装 jq。日常检查无需 jq。

```sh
cargo build --release --locked --bin mica
python3 -S -B examples/sum_three.py extension bytes 1024 < examples/files.jsonl
python3 examples/sum_cost.py
```

### 前五名相同却多了一组

在[工具日志](examples/usage.jsonl)中加入 `typecheck` 和 `scan` 两条检查记录，各耗时 50 毫秒。再加入同样耗时的 `zip`，前五名完全不变。每个名字都只出现一次，按名字排序，`zip` 排在最后。只看列表就无法判断是否列出了全部工具。用 Mica 时，先比较 `groups` 和 `top` 的长度，再判断未上榜的工具是否真的没有出现。

如果输入有效，只需要排名，下面的 jq 写法可以逐行计数，最后只对不同的工具名排序。

```sh
jq -nc 'reduce (inputs | select(.stage == "check" and .duration_ms >= 50) | .tool) as $key
  ({}; .[$key] += 1)
| to_entries
| sort_by(-.value, .key)[:5]
| map({key, count: .value})' < examples/usage.jsonl
```

要保留总组数，把最后两步改成下面的写法。在这些样例上，加上字段和外层对象共多 **19 字节**。原始 8 条记录的排名占 85 字节，保留组数后占 104 字节。Mica 的摘要占 250 字节，还包含筛选条件、行数、匹配数和输入字节数。

```jq
| sort_by(-.value, .key)
| {groups: length, top: (.[:5] | map({key, count: .value}))}
```

| macOS arm64 | 行数 | Mica v0.18.0 | jq 1.7.1 | 字节数 · Mica / jq 排名 / jq 含组数 |
| --- | ---: | ---: | ---: | ---: |
| 文件 | 6 | 4.27 ms | 4.72 ms | 191 / 29 / 48 |
| 文件 | 1,536 | 4.42 ms | 6.90 ms | 200 / 31 / 50 |
| 工具 | 8 | 4.14 ms | 4.64 ms | 250 / 85 / 104 |
| 工具 | 2,048 | 4.78 ms | 8.85 ms | 264 / 91 / 110 |
| 测试 | 7 | 4.08 ms | 4.71 ms | 244 / 71 / 90 |
| 测试 | 1,792 | 4.62 ms | 8.41 ms | 256 / 75 / 94 |

两种 jq 写法和 Mica 在 **15 份输入**上的排名及计数均与[独立 Python 答案](examples/count_filtered.py)一致。每题各用原始输入、重复 256 次、恰好五组、恰好六组和只含一行且低于下界的输入。测试日志沿用双条件对照里新增的 9,000 毫秒通过记录。三对五组和六组的输入都有完全相同的前五名。

计时只覆盖 Mica 完整摘要和 jq 排名。[四轮实测](evidence/jq-rank.json)交替启动顺序，每次新建进程，提前打开文件，计时到正常退出。表中为中位数。子进程最高峰值 RSS 分别为 2.516 MiB 和 2.734 MiB。Mica 还检查选中字段并新建工作目录。计时样例只有一至三组。三份原始输入的中位耗时相差都不到 1 毫秒。已有 jq 流程只需要排名时，单凭这组数据不值得迁移。

构建 release 版本后，在已有 jq 的环境中运行 `python3 examples/jq_rank.py` 可[复现对照](examples/jq_rank.py)。日常检查用已记录的样例重新核对 Mica，不依赖 jq。没有调用模型或测量费用。

### 启动命令还是调用函数

统计 8 条工具事件，输出同样的 250 字节 JSON，新启 Mica 用了 **4.383 ms**，新启 Python 用了 **19.254 ms**。在已有 Python 进程里调用函数只用 **0.082 ms**。选哪种写法，先看调用方是否已有可用的解释器。

| 查询 · macOS arm64 | 行数 | 新启 Mica | 新启 Python | 复用 Python |
| --- | ---: | ---: | ---: | ---: |
| 文件 | 6 | 5.158 ms | 19.331 ms | 0.086 ms |
| 文件 | 1,536 | 4.817 ms | 21.019 ms | 1.793 ms |
| 工具 | 8 | 4.383 ms | 19.254 ms | 0.082 ms |
| 工具 | 2,048 | 4.992 ms | 21.826 ms | 2.500 ms |
| 测试 | 7 | 4.511 ms | 19.261 ms | 0.079 ms |
| 测试 | 1,792 | 4.949 ms | 21.303 ms | 2.093 ms |

[对照程序](examples/filter_cost.py)逐字节核对[三份完整答案](evidence/filters.json)。每份输入再重复 256 次，只放大行数、字节数和频次，分组数仍为一至三组。[Python 标准库脚本](examples/count_filtered.py)假设输入有效。Mica 还要检查脚本和选中的字段，每次运行都新建工作目录。

表中为[四轮实测](evidence/filter-cost.json)的中位数。两条新启命令交替先后，计时包含输出和正常退出。Mica v0.17.0 与 Python 3.14.4 `-S -B` 的子进程峰值 RSS 最高分别为 **2.484 MiB** 和 **14.703 MiB**。每轮最后在已有解释器里调用函数，计入读取、计算、编码和刷新输出，排除启动和导入，不单列其内存。三种方式都提前打开文件，计时结束后核对答案。

另测启动对照，`mica --version` 中位数为 **4.223 ms**，其中一次为 5.069 ms。`python3 -S -B -c pass` 中位数为 **14.096 ms**。这些短查询的结果无法推算 Agent 总耗时或模型费用。构建 release 版本后，可先运行工具用量题的 Python 写法，再在 macOS 或 Linux 上复现对照。

```sh
python3 -S -B examples/count_filtered.py stage check duration_ms 50 tool < examples/usage.jsonl
python3 examples/filter_cost.py
```

### 同一段脚本能解决几类问题？

[30 道小题](examples/tasks.json)涵盖构建产物、合成 CI 工具用量和测试记录。每题都有[参考脚本和独立的 Python 算法](examples/tasks.py)。下面三题只需要更换字段和下界。

| 输入 | 筛选 | 分组字段 | 求和字段 | 第一名 |
| --- | --- | --- | --- | ---: |
| 构建清单 | bytes ≥ 1,024 | extension | bytes | map · 8,192 |
| CI 工具 | units ≥ 1 | tool | units | build · 10 |
| 测试记录 | duration_ms ≥ 0 | status | duration_ms | failed · 3,701 |

**30/30 份参考脚本通过核对**。逐题比较输入行数、字节数、匹配行数、组数与排名。包含 14 道求和、8 道分组计数和 8 道指定值计数。总和为零仍有分组，找不到指定键时没有分组。构建 release 版本后，运行 `python3 examples/tasks.py` 复现[原始数据](evidence/tasks.json)。

**省掉多少样板代码？** [同一组 30 份手写参考解](examples/tasks.py)改用[简写](evidence/short-queries.json)，源码从 **3,992** 减至 **1,739** 个 UTF-8 字节（含行末换行）。[两种写法的执行计划](tests/readme.py)逐题相同。用 `python3 examples/short_queries.py` [复核](examples/short_queries.py) 30 份原始输入、30 份扩充输入、20 份边界输入和 11 份额外变体。91 次的排名、匹配行数、组数、总行数和输入字节数均与 Python 一致。变量命名和排版都会影响源码大小。下面的计时来自早期版本，简写的速度和模型生成 Token 尚未测量。

| 实测版本 · macOS arm64 | 8 次 `--version` 中位数 | 30 次 `run` 中位数 | `run` 最高峰值 RSS |
| --- | ---: | ---: | ---: |
| [v0.16.0](evidence/tasks.json) | 4.835 ms | 4.99 ms | 2.578 MiB |
| [v0.17.0](evidence/tasks-0.17.json) | 3.809 ms | 4.031 ms | 2.500 MiB |
| [v0.18.0 · `run -e`](evidence/tasks-0.18.json) | 4.6555 ms | 4.881 ms | 2.531 MiB |

运行 `python3 examples/tasks.py --inline` 可复现最后一行。[日常检查](tests/readme.py)分别用文件和内联参数执行 30 份参考脚本，逐字节比较完整输出。两种写法都能得到相同答案。

使用 Rust 1.92 构建，每题各用一个新进程和新目录运行一次。每份输入只有 3–11 行，计时包括启动、输出和正常退出，排除输入准备、脚本写入、Python 和答案核对。v0.17.0 与 v0.18.0 各有一次启动超过 5 ms，分别为 **5.266 ms** 和 **6.546 ms**。最后一组有 9 条完整命令超过 5 ms。各组在不同时间测量，无法据此断言内联方式提速。题目和参考解均公开。没有调用模型，Agent 首次生成正确率、Token 支出和端到端效率仍待验证。

### 脚本写偏了，答案也能碰巧正确吗？

`test-rare` 问的是哪种失败最耗时。[原始 11 条记录](examples/rare-failure.jsonl)全部失败。直接累计所有测试耗时和先筛选失败再求和，都会把 8,000 毫秒的 `schema-migration` 排在第一。加一条耗时 9,000 毫秒、状态为**通过**的 `publish` 记录，只有漏掉筛选的脚本换了第一名。

我们给 [30 道题](examples/tasks.json)各配了一份能运行、但问题略有不同的对照脚本。11 题把下界提高一，12 题省略文本筛选，5 题多取一组，2 题改查另一个名称。每类题共用新增记录，构建清单加一个文件，工具用量加两条事件，测试记录加一次通过。两份脚本在两组输入上都保持原样。

| 出现差异的脚本对数，共 30 对 | 原输入 | 扩展输入 | 任一输入 |
| --- | ---: | ---: | ---: |
| 只看 `top` 中的排名和数值 | 17 | 26 | 27 |
| 核对 Python 参考解的五个结果字段 | 19 | 29 | 29 |
| 比较含查询条件的完整摘要 | 28 | 30 | 30 |

五个字段分别是 `rows`、`input_bytes`、`matched`、`groups` 和 `top`。最后一列中，同一对脚本只要在一组输入上有差异就计一次。**两组输入都要保留。** 比如 `file-filter` 加入一个 CSS 文件后，两份脚本都把 css 排在第一，总计 10,177 字节。但参考脚本只匹配 3 行，未筛选的脚本匹配 7 行。

在 `file-exact` 中，名为 `vendor.js` 的文件扩展名恰好都是 js。只有摘要里是否带筛选条件能区分两份脚本。查询写法不同，实际答案仍可能相同。这组固定对照只衡量样例能区分哪些情况。没有调用模型生成脚本。

完成日常检查后运行 `python3 examples/contrasts.py`。[对照程序](examples/contrasts.py)复用日常检查已核对的[原始摘要](evidence/tasks.json)，与 Python 独立答案比对，每题额外做三次本地扫描。[逐题差异](evidence/contrasts.json)中也保存了四条新增记录。

### 领先一个字节

`file-grown` 要求只统计**至少 1,024 字节**的文件，找出总字节数最多的扩展名。试试下面这份把下界多写了 1 的答案。检查器会以状态码 1 退出。

```sh
python3 examples/check_answer.py file-grown <<'MICA'
rows = jsonl.read(run)
selected = jsonl.at_least(rows, .bytes, 1025)
out = jsonl.sum_by(selected, .extension, .bytes, 1)
return report(run, out)
MICA
```

在[原输入](examples/files-grown.jsonl)上，以及追加 8,193 字节的 `main.css` 后，两个下界都得到 js 第一，共 10,240 字节。再追加一个恰好 1,024 字节的 `print.css`，下界为 `1024` 时，css 总计 1,024 + 8,193 + 1,024 = **10,241** 字节，领先**一个字节**。写成 `1025` 就漏掉了两个刚好达标的文件，仍然是 js 第一。

在 `test-failure` 中，再加一次通过的 `unit` 测试，只有漏掉失败筛选的脚本会让它挤掉第二名 `db-unavailable`。文件题和测试题各自共用本类的新增记录，工具题沿用两份输入。

运行 `python3 examples/check_answer.py --pairs` 可复现[全部 80 次对照](evidence/answers.json)。30 份固定改写中，17 份在原输入上就能看出 `top` 有差异，扩展输入又识别出 10 份，第三份输入再识别出 2 份。剩下的 `file-exact` 在三份输入上都得到相同答案。该结果只反映样例的区分能力，无法证明脚本普遍正确或推算模型准确率。

### 只读汇总和保存任务各要多久？

生成 100 份六行构建清单，每份只改一个文件的大小。计数结果都相同，但总字节数最多的扩展名在 js 与 map 之间交替，100 个总量各不相同。[Python 流式脚本](examples/sum_files.py)和 [Mica 脚本](examples/size.mica)都只启动一个进程，读取相同的 100 份文件，输出含任务编号和文件名的 **26,530 字节，逐字节一致**。

| v0.16.0 · macOS arm64 | 耗时 | 峰值 RSS | 结果 |
| --- | ---: | ---: | --- |
| Python 3.14.4 `-S -B` | 28.126 ms | 14.688 MiB | 输出全部摘要 |
| `run --manifest` | 9.101 ms | 2.953 MiB | 输出全部摘要 |
| `batch` 每个任务等待一次 | 37.441 ms | 4.688 MiB | 保存任务并返回回执 |

[三轮实测](evidence/size-batch.json)轮换顺序，表中取中位数。从进程启动计至正常退出，排除准备输入和核对结果。小文件对启动开销敏感。常驻 Python 进程的表现可能不同。第三行单独测量另一种用法，使用四个扫描槽和新数据库，不含后续读取和回复。

[对照程序](examples/size_batch.py)逐项核对保存的总量，先提交 37 份不同的回复，正常退出后反向重放全部 100 份。只新增 63 次提交，重复为零。重放后主数据库占 94,208 字节。构建 release 版本后运行 `python3 examples/size_batch.py`。输入和回复都是合成数据。

### 只看前几名会误判多少份报告？

这次只想在 `publish` 被跳过时等待回复。直接用 Python 逐行统计，**100 份合成报告中有 40 份命中，共 60 次**。[测量脚本](examples/omitted.py)改变其他名称的数量、重复次数和 `publish` 的执行历史。每个脚本都有一次 `await`。前两列数字比较如何解读摘要，待办数来自实际保存的任务。

| v0.15.0 · 1,575 行 | 缺项且名单不全 | 把缺项当零时的误判 | 待办 | 全部摘要字节 | 待办摘要字节 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 跳过次数前 5 名 | 54 | 24 | 94 | 24,052 | 23,284 |
| 跳过次数前 20 名 | 14 | 8 | 94 | 38,500 | 37,732 |
| 选中 `publish`，按状态分组 | 0 | 0 | 80 | 16,166 | 13,576 |
| 选中跳过项，计数 `publish` | 0 | 0 | 40 | 16,146 | 7,112 |

第三种脚本取前三组，正好装下这批数据的全部三种状态，能准确回答问题。但即使 `publish` 只有通过记录，也会进入待办。第四种脚本只在目标 40 份报告上等待。正常退出后再打开，已提交的 37 份回复全部保留，新增 3 份，重复提交为零。如果给不完整的前五名摘要另存两个 JSON 字段来记录遗漏的组数和行数，会多占 2,171 字节。

[原始结果](evidence/omitted.json)来自 macOS arm64，每种方法各运行一批，使用四个扫描槽。精确计数批次的峰值 RSS 为 4.562 MiB。字节数只计算紧凑摘要。只有精确计数批次接收了本地生成的回复，全程未调用模型。构建 release 版本后运行 `python3 examples/omitted.py` 即可复现。

### 按文本筛选能找出什么？

**100 份合成报告中，15 份有跳过项却没有失败。** 另有 24 份只出现失败、60 份两者都有、1 份两者都没有。[样本生成器](examples/streaks.py)给两个测试各安排十种执行历史，枚举全部组合。这些比例只描述样本。让脚本在发现跳过项时等待回复，共有 75 份进入待办。正常退出再打开后，已保存的 37 份回复都在，其余 38 份各提交一次，重复提交为零。

为比较耗时，三种方法都统计**失败次数**。把[通用脚本](examples/skipped.mica)的比较值换成 `"failed"`，它和 [Python 计数器](examples/count_status.py)输出的 JSON 逐字节一致，单份输出 233 字节，100 份输出 20,746 字节。CI 专用脚本的计数相同，还汇总了耗时。

| v0.14.0 · macOS arm64 | 1 份 · 标准输入 | 峰值 RSS | 100 份 · 单进程 | 峰值 RSS |
| --- | ---: | ---: | ---: | ---: |
| `jsonl.equals` | 4.977 ms | 2.516 MiB | 6.438 ms | 2.891 MiB |
| `ci.failed` | 4.001 ms | 2.469 MiB | 5.763 ms | 2.875 MiB |
| Python 3.14.4 `-S -B` | 19.500 ms | 14.344 MiB | 22.180 ms | 14.781 MiB |

[三轮原始数据](evidence/equality.json)轮换执行顺序，表中各项取中位数。100 份文件合计只有 420 行，启动成本占比较大。计时从启动到输出并正常退出，不含准备输入、核对结果或单独进行的持久化测量。全程未调用模型。用 release 版本运行 `python3 examples/equality.py` 即可[复现两组结果](examples/equality.py)。

### 什么时候值得共用一个进程？

用[同样四行脚本](examples/files.mica)处理 1、10 和 100 份构建产物清单，每份 9 行，排名第一的扩展名各不相同。[测量脚本](examples/many.py)打乱输入顺序，用独立的 Python 计数逐项核对结果。

| v0.13.0 · macOS arm64 | 1 份 | 10 份 | 100 份 | 100 份时的峰值 RSS |
| --- | ---: | ---: | ---: | ---: |
| 逐份启动 `run` | 6.144 ms | 46.205 ms | 505.791 ms | 2.492 MiB |
| `run --manifest` | 5.823 ms | 5.251 ms | 8.273 ms | 2.851 MiB |
| Python 3.14.4 `-S -B` | 24.341 ms | 22.333 ms | 27.537 ms | 14.601 MiB |
| `batch` 保存再读回 | 13.377 ms | 15.056 ms | 45.885 ms | 4.524 MiB |

**单份输入的差距很小。** 两种 `run` 的实测区间重叠。处理 100 份时，一次启动比逐份启动省了约半秒。Python 也只启动一次，按顺序返回摘要。Mica 的清单模式还会带上编号和文件名。只有 `batch` 会保存任务，100 份结果对应的主数据库为 77,824 字节。耗时包括单线程保存，以及另起一个 MCP 进程通过标准输入输出读回全部摘要。

[四轮原始数据](evidence/many.json)轮换执行顺序，表中各项取中位数。每轮累加各进程从启动、输出到正常退出的耗时，峰值 RSS 取其中最高的单进程读数。不计准备输入、调用方和校验开销。小文件放大了启动成本，全程没有调用模型。构建 release 版本后运行 `python3 examples/many.py` 即可复现。

### 一段脚本，只取一次结果

处理一份构建清单时，[Mica](examples/files.mica) 和 [Python](examples/count_files.py) 都启动新进程，从标准输入读取相同数据，输出逐字节一致的 196 字节摘要。两种 `submit` 从事先放在 `inputs/` 里的副本读取，返回的任务记录包含相同摘要。退出后主数据库均占 28,672 字节。`run` 只留下四个零字节的扫描锁文件。文件大小不含文件系统元数据。

| v0.12.0 · macOS arm64 | 6 行 | 峰值 RSS | 1,536 行 | 峰值 RSS |
| --- | ---: | ---: | ---: | ---: |
| `mica run` | 4.935 ms | 2.438 MiB | 5.623 ms | 2.453 MiB |
| Python 3.14.4 `-S -B` | 20.974 ms | 14.375 MiB | 24.252 ms | 14.390 MiB |
| `mica submit` · 首次建库 | 5.859 ms | 4.109 MiB | 7.511 ms | 4.141 MiB |
| `mica submit` · 已建空库 | 5.401 ms | 3.915 MiB | 6.152 ms | 3.938 MiB |

[四轮轮换顺序](evidence/once.json)，表中取中位数。计时从启动到输出并退出，准备输入和核对结果另计。较大的文件将六行样例重复 256 次，分组数保持不变。另测的独立命令中，`mica --version` 为 4.29 ms，`mica check` 为 3.84 ms，`mica init` 为 5.79 ms，空 Python 进程为 14.06 ms。这几项都包含启动开销且有波动，不能直接相减来推算解析或写库耗时。

用 `cargo build --release --locked --bin mica --example control` 构建后，运行 `python3 examples/once.py` 复现。[对照程序](examples/once.py)逐份核对结果，没有清空系统缓存。大量文件一起处理时，可以用同一个进程分摊启动开销。下面的批量实验中 Python 更快。

### 100 份文件清单要花多少资源？

[对照程序](examples/columns.py)给每份构建清单副本各加三行，生成 100 份答案各异的文件，共 900 行。[Python 流式计数](examples/count_files.py)读取相同文件并输出摘要。Mica 还建库，逐项保存等待中的任务并输出回执。程序在读回前移除临时输入副本，以 Python 的结果逐份核对摘要，并在正常重启后重放 100 份不同的回复。

| v0.11.0 · macOS arm64 | 整批耗时 | 峰值 RSS |
| --- | ---: | ---: |
| Python 3.14.4 `-S -B` | 26.391 ms | 14.625 MiB |
| Mica · 1 个扫描线程 | 38.972 ms | 4.500 MiB |
| Mica · 4 个扫描线程 | 38.678 ms | 4.500 MiB |

**同一进程批量统计 100 份清单，Python 更快。** Mica 的进程内存更小，保留了 19,900 字节的摘要。重启后保留原来的 37 份回复，补交 63 份，重复提交 0 份。重放后主数据库占 77,824 字节。

[每种方法各跑三轮](evidence/columns.json)，轮换执行顺序。表中是每次进程启动到退出的中位数，读回和重放单独计量。批处理数据不含准备工作、客户端和外部工具。双方承担的持久化工作不同。这里用的是 100 个逻辑任务，无法由此推算 100 个完整 Agent 的整机内存、模型费用或端到端速度。构建发布版后，运行 `python3 examples/columns.py` 可复现。

### 先查状态能省下什么？

**四种方法都新增了 63 份回复，有一种却生成了 100 份。** 前 37 份回复保存后，进程正常退出。新客户端在没有原始报告的情况下恢复工作，用本地函数模拟模型，按紧凑 JSON 计算传给函数的摘要大小。先查已保存的状态，就能避免 37 次重复调用。JSON 快照配合回复记录也能做到。

| 重启后的做法 | 模拟调用 | 重复调用 | 摘要字节 | MCP 读取次数 | MCP 读取字节 | 选出任务 | 全部完成 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| JSON 快照加回复记录 | 63 | 0 | 14,032 | 0 | 0 | 0.38 ms | 3.31 ms |
| Mica 全部重算 | 100 | 37 | 22,282 | 100 | 68,353 | 14.95 ms | 43.45 ms |
| Mica 逐个查状态 | 63 | 0 | 14,032 | 100 | 68,353 | 14.74 ms | 43.47 ms |
| Mica 分页取待办 | 63 | 0 | 14,032 | 2 | 29,189 | 10.84 ms | 43.38 ms |

与逐个查状态相比，**分页取待办让 MCP 读取流量减少了 57.3%**。完成全部工作的时间几乎不变。分页方案提交 63 份回复另用了 27,430 字节的双向流量。随后[验证程序](examples/resume.py)逐项核对 100 份不同答案。在 Mica 中重放全部 100 份已保存的回复，新增提交为零。

对于单个调用方和固定批次，追加回复记录最快。它按任务号区分任务，共读取 31,625 字节，追加 7,408 字节，每条回复同步一次。Mica 客户端读取了 9,301 字节的任务号和请求号。主数据库在第 37 份回复后占 90,112 至 94,208 字节，在第 100 份后占 94,208 至 106,496 字节。文件大小表示保留的数据量。未测量磁盘实际读写量、模型 token 或费用。

[每种方法各跑四轮](evidence/resume.json)，在 macOS arm64 上轮换顺序。两列耗时均取中位数，从客户端读取文件开始。「选出任务」计入 MCP 启动和收集待办的时间，「全部完成」还包括生成、保存回复和正常关闭。计时排除了 Python 启动、前期准备和结果验证。MCP 字节只含工具请求与响应。依次运行 `cargo build --offline --release --locked --bin mica --example control` 和 `python3 examples/resume.py` 可复现。

### 重放 100 份回复要多久？

**重放 100 份已保存回复的耗时中位数下降了 14.1%。** [回复检查](src/store.rs)在每个 SQLite 连接上复用一条已编译的查询。每次仍读取当前请求号、状态和答案。新回复仍逐项提交，每一项都检查截止时间和存储额度。

| macOS arm64 中位数 | v0.9.0 | v0.9.1 | 新版数值更低的轮次 |
| --- | ---: | ---: | ---: |
| 读取 63 份待办 | 1.067 ms | 1.010 ms | 6 / 8 |
| 提交 63 份新回复 | 26.409 ms | 25.329 ms | 5 / 8 |
| 重放 100 份回复 | 3.221 ms | 2.768 ms | 7 / 8 |
| 服务进程全程 CPU | 31.407 ms | 30.098 ms | 5 / 8 |
| 服务进程峰值 RSS | 4.336 MiB | 4.344 MiB | 1 / 8 |

[八轮对照](evidence/reply-steps.json)交替运行两个版本，每次使用同一份已正常关闭、存有 37 份回复的数据库副本。[验证程序](examples/reply_steps.py)在一个已初始化的标准输入输出会话中分段计时。前三行包含 Python 客户端，CPU 和峰值 RSS 只统计服务进程从启动到退出。两个版本互相打开对方写完的数据库，无需原始报告就能核对全部 100 份答案。重放新增提交为零。同一台机器上另一组构建的重放耗时从 3.167 降到 2.604 ms。待办读取代码没有改动，写入耗时也有波动。另一次实验同时复用了两条写入语句，只有三轮提交更快，因此保留了原写入逻辑。

内存测试中，SQLite 报告同一条查询执行 163 次，重新编译 0 次，语句占 3,328 字节。运行 `cargo test --offline --locked --bin mica -- --exact --test-threads=1 store::tests::reply_statement_reuse --nocapture` 可查看计数。要对照两个版本，在两份源码目录中分别运行 `cargo build --offline --locked --release --bin mica --example control`，再用 `python3 examples/reply_steps.py --baseline PATH_TO_V0_9_0` 比较。基线提交为 `4539196`。仅测本版时可省略参数。

### 什么时候一个 JSON 文件就够了？

**只做一次统计，流式读入后把结果存到一个 JSON 文件就够了。** 100 份小报告用时 15.66 ms。Mica 为每个任务另存请求号和等待状态，用时 49.94 ms。重启后读回全部结果，两者分别用了 8.56 和 9.70 ms。各项任务需要独立接收回复时，再考虑用 Mica。

每份报告都要找出出现次数最多和累计耗时最长的故障。100 份合成报告中，86 份的两个答案不同。进程正常退出后，[对照程序](examples/paired.py)移走临时输入和清单。三种方法都能用新进程读回全部 100 项。每一项的任务号、文件名和完整摘要都与 Python 独立统计一致。

| 输入行数 | 方法 | 保存耗时 | 保存 CPU | 保存峰值 RSS | 读回耗时 | 读回 CPU | 读回峰值 RSS |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 2,199 | 流式统计 | 15.66 ms | 9.49 ms | 2.282 MiB | 8.56 ms | 6.87 ms | 1.641 MiB |
| 2,199 | 保留输入 | 16.02 ms | 9.23 ms | 2.461 MiB | 7.63 ms | 6.11 ms | 1.641 MiB |
| 2,199 | Mica | 49.94 ms | 47.88 ms | 4.531 MiB | 9.70 ms | 8.05 ms | 3.946 MiB |
| 35,184 | 流式统计 | 24.66 ms | 17.98 ms | 2.328 MiB | 8.13 ms | 6.60 ms | 1.641 MiB |
| 35,184 | 保留输入 | 24.21 ms | 17.64 ms | 4.797 MiB | 8.02 ms | 6.36 ms | 1.641 MiB |
| 35,184 | Mica | 50.88 ms | 60.69 ms | 4.531 MiB | 9.56 ms | 7.93 ms | 3.984 MiB |

把每份文件的内容重复 16 次，输入从 143,866 增至 2,301,856 字节。两项排名的第一名都没变。摘要总量从 22,282 增至 23,151 字节。[两个 Rust 对照](examples/control.rs)把整批结果写入一个文件，同步一次，重启后直接复制到标准输出。含任务号和文件名的快照分别占 27,283 和 28,152 字节。Mica 逐项提交，两组的主数据库都占 81,920 字节。预先准备好两次 MCP 分页请求，读回时还核对了每个请求号和状态。

**差距主要在新建任务时。** 放回临时输入，向 Mica 重新提交同一批任务，仍扫描 100 份文件，新增 0 项，分别用了 13.05 ms 和 26.60 ms。首次保存包含建表、新增记录等多项工作，无法用两次耗时的差值推算单次 SQLite 写入成本。

[原始记录](evidence/paired.json)来自 macOS arm64，每种方法都用独立的新目录，单个扫描槽。保存和读回分别从进程启动计到正常退出。每种输入规模先单列一轮，再按三种方法的六种排列各跑一轮，表中为后六轮的中位数。小样本首轮保存时，流式统计用了 774.852 ms，同一程序保留输入用了 17.714 ms，Mica 用了 521.786 ms。未控制系统缓存，启动慢的原因尚未确定。计时排除了样例准备和客户端校验，全程未调用模型。

依次运行 `cargo build --offline --release --locked --bin mica --example control` 和 `python3 examples/paired.py` 可复现。

### 什么时候适合按编号读取？

**只取分散的 10 项时，按编号读取比分页加补查少传了 86% 的字节。** 取回全部 100 项时，分页加补查只用 5 次调用，传输量减少 22%。100 个合成任务中有 98 个等待回复、1 个已完成、1 个已取消。本次选取的 10、50、80、100 项都分布到最后一页，且包含两个已结束的任务。四组都要读三页待办，分别有 43、43、12 项，再补查两项。

| 读取方式 | 调用次数 | MCP 字节数 | v0.8.0 | v0.8.1 |
| --- | ---: | ---: | ---: | ---: |
| 按编号读 1 项 | 1 | 1,424 | 8.75 ms | 9.08 ms |
| 按编号读 10 项 | 10 | 9,032 | 8.99 ms | 8.57 ms |
| 按编号读 50 项 | 50 | 42,818 | 11.07 ms | 10.18 ms |
| 按编号读 80 项 | 80 | 68,165 | 13.45 ms | 11.21 ms |
| 按编号读 100 项 | 100 | 85,067 | 14.30 ms | 11.75 ms |
| 3 页待办，补查 2 项 | 5 | 66,613 | 9.73 ms | 9.85 ms |

[macOS arm64 六轮配对实测](evidence/selection.json)交替使用两个版本读取同一份数据库，期间任务没有变化。表中时间是从启动到正常退出的中位数，传输量包括初始化及双向标准输入输出。计时前先取到实际游标，重放时逐个核对。准备、Python、客户端延迟和工具发现均不计入，未调用模型。任务号分布、摘要大小和已结束任务数都会影响选择。

[存储层](src/store.rs)复用检查期限和按编号读取的预编译语句，每次仍读取当前数据。查询提示让 SQLite 优先考虑已有的截止时间索引。100 个等待任务都未设期限时，单次到期检查从 **618 条 SQLite 虚拟机指令降到 14 条**。全部到期时则从 25 条降到 24 条。逐项读完 100 个任务，耗时中位数减少 17.8%，两版峰值 RSS 中位数均为 **3.961 MiB**。单条读取和分页补查的耗时略有增加。

构建后运行 `python3 examples/selection.py`。配对对照时，用 `--baseline PATH_TO_V0_8_0` 指向本地构建的 v0.8.0（GitHub 提交 `de9a1f7`）。要复现内存数据库的指令计数，可运行 `cargo test --offline --locked --bin mica -- --exact --test-threads=1 store::tests::deadline_lookup --nocapture`。

### MCP 批量提交能省多少时间？

**提交 100 份报告，取回相同的 100 份摘要，工具调用从 100 次减到 5 次。** 使用一个扫描线程，耗时中位数从 118.42 ms 降至 58.76 ms。批量提交再读四页，传输量减少 5.1%，峰值内存略有增加。如果只需要回执，一次调用就够了。

| Mica v0.8.0 | 工具调用次数 | MCP 字节数 | 耗时中位数 | 峰值 RSS 中位数 |
| --- | ---: | ---: | ---: | ---: |
| CLI 批量，只取回执 | — | — | 56.26 ms | 4.469 MiB |
| MCP 逐项提交，带摘要 | 100 | 89,246 | 118.42 ms | 4.461 MiB |
| MCP 批量，只取回执 | 1 | 18,786 | 58.72 ms | 4.625 MiB |
| MCP 批量，再读四页摘要，每页 25 项 | 5 | 84,717 | 58.76 ms | 4.696 MiB |

[单独计数](evidence/inventory.json)显示，逐项提交清点输入目录 100 次，累计查看 10,000 个文件条目。批量提交只清点一次，查看 100 个条目。两种方式都扫描了 100 份报告，独立提交了 100 个任务。

[macOS arm64 四轮实测](evidence/submission.json)轮换了执行顺序。每次使用新工作目录，计时从进程启动到正常退出。MCP 字节数涵盖预先准备的标准输入和实际输出，包含初始化。[测量程序](examples/submission.py)事先知道排好序的任务号，核对每个游标，再重新打开工作目录核对全部摘要。准备、复核、客户端延迟和工具发现均不计入。单独测量的 `tools/list` 回复从 2,616 字节增至 3,712 字节。全程没有调用模型。

构建 release 版本后运行 `python3 examples/submission.py` 可复现计时，输入与下面的合成报告相同。

### 100 份独立报告

**总数对了，回复会不会落到别的任务上？** [这次实验](examples/independent.py)让任务号、文件名和清单位置分别按不同的顺序排列。100 份报告各有 21 到 23 行，合计 **2,199 行、143,866 字节**。Python 独立算出每份报告的失败总数和前五组统计，再核对两个 Rust 对照和 Mica 的结果。

示例程序从 Mica 读回每份摘要，用排名第一的测试名、失败次数和累计耗时生成 100 份不同的回复。前 37 份提交后，进程正常退出。新进程先核对剩余 63 个任务号和请求编号，再倒序重放全部回复。最后重新打开数据库，逐项核对输入文件名、请求编号、摘要、回复和状态。**保留 37 份，补交 63 份，重复提交 0 份。** 每批保留的摘要共 39,079 字节，回复共 4,350 字节。

| 批处理 | 实际扫描线程 | 可恢复 | 耗时中位数 | 峰值 RSS 中位数 |
| --- | ---: | --- | ---: | ---: |
| Rust 流式计数 | 1 | 否 | 11.55 ms | 2.406 MiB |
| Rust 保留全部输入 | 1 | 否 | 11.78 ms | 2.554 MiB |
| Mica v0.7.3 | 1 | 是 | 55.96 ms | 4.359 MiB |
| Mica v0.7.3 | 4 | 是 | 57.54 ms | 4.391 MiB |

**只做一次统计时，流式计数更快、更省内存。** 两个[对照程序](examples/control.rs)只返回失败总数和前五组。Mica 还校验输入，为每个任务独立提交 SQLite 记录并返回回执。这批小文件没有显示出四线程的速度优势。

| 四线程批处理后的独立 MCP 进程 | 耗时中位数 | 峰值 RSS 中位数 |
| --- | ---: | ---: |
| 逐项读回 100 份摘要 | 14.98 ms | 3.922 MiB |
| 首次提交 37 份回复 | 26.98 ms | 4.047 MiB |
| 核对待办并倒序重放 100 份回复 | 36.99 ms | 4.149 MiB |
| 查询状态并读回 100 份结果 | 14.30 ms | 3.984 MiB |

[macOS arm64 四轮原始数据](evidence/independent.json)轮换了四种实现的执行顺序，保留了流式计数首轮的 773.799 毫秒。所有已测 Mica 进程中，最高峰值 RSS 为 **4.422 MiB**。每次计时含进程启动和正常退出，每步启动一个新的 MCP 进程，使用预先写好的标准输入。准备工作、Python 和外部工具另计。未调用模型，真实诊断质量、费用和 16 GB 笔记本上的交互体验仍待验证。

复现时先运行 `cargo build --offline --locked --release --bin mica --example control`，再运行 `python3 examples/independent.py`。每批使用独立临时目录，只处理仓库样例衍生的合成数据。

<details>
<summary>展开分项测量和历史记录，包括重复提交、分页、扫描与存储</summary>

**v0.7.3 · 重新提交 100 个任务，何时需要写数据库？** [提交逻辑](src/store.rs)仍会重新扫描输入，确认内容未变。随后在同一份数据库快照里核对请求编号，检查是否有等待中的任务到期。请求一致且没有到期任务时，直接读回已有结果。新增任务或记录到期状态时，Mica 会开启写事务，先处理到期任务，再核对一次任务号。

| 每批 100 项 | 新增任务 | 写事务 · v0.7.2 → v0.7.3 | 整批耗时 | 峰值 RSS |
| --- | ---: | ---: | ---: | ---: |
| 首次提交 | 100 | 100 → 100 | 54.58 → 56.82 ms | 4.15 → 4.17 MiB |
| 原样重放 | 0 | 100 → 0 | 13.64 → 12.12 ms | 4.12 → 3.99 MiB |
| 已有 37 项 | 63 | 100 → 63 | 39.09 → 39.20 ms | 4.19 → 4.22 MiB |

[四轮交替对照](evidence/resubmit.json)使用 macOS arm64，未设回复期限。每批一个线程扫描一份六行文件。耗时与内存取 CLI 进程从启动到退出的中位数，不含 Python、样例准备和重启后的核对。重放少用了 1.52 毫秒，首次提交多用了 2.24 毫秒。另一次对照中，首次提交的快慢顺序反转，额外缓存插入语句也没有稳定收益。写事务次数无法换算成磁盘写入次数。

运行 `python3 examples/resubmit.py`，用 `MICA_BIN` 分别指定本版与基线 `128c8ba` 的 release 程序，每轮交换顺序。[示例](examples/resubmit.py)会核对全部回执与重启后的待办。若要复核事务次数，可在单独的计数版中为每次进入 `Store::prepare_write` 打印一行，只统计各次 100 项提交，排除初始化和预先创建的 37 项。计时版不含计数输出。

**v0.7.2 · 同一个测试失败 512 次，名称需要复制几次？** 对于不含 JSON 转义的名称，[扫描器](src/stream.rs)从当前行借用文本，第一次把它放进分组表时才复制。过滤掉的行也会校验。扫描结束后，Mica 先选出需要返回的组，再对这几组排序。同分时仍按名称升序排列。

| 每份 512 行 | 匹配行 | 分组 | 新建的名称字符串数（推算）· v0.7.1 → v0.7.2 | 单次扫描中位数 |
| --- | ---: | ---: | ---: | ---: |
| 重复一个名称 | 512 | 1 | 512 → 1 | 131.36 → 126.18 µs |
| 全部过滤 | 0 | 0 | 512 → 0 | 129.81 → 118.51 µs |
| 每个名称都不同 | 512 | 512 | 512 → 512 | 164.78 → 157.01 µs |
| 同一名称，每次都转义 | 512 | 1 | 512 → 512 | 145.17 → 149.34 µs |
| 每八行有一次失败 | 64 | 4 | 512 → 4 | 129.81 → 121.08 µs |

[四轮交替对照](evidence/scan-cost.json)使用 macOS arm64 和默认脚本。新旧版本的输入内容摘要和完整分组报告逐项一致。每组在内存中扫描四次，算出单次平均耗时。表格列出 16 组的中位数。计时不含进程启动、文件读写和 SQLite。**全转义样例慢了约 3%**，这些名称每行都需要解码。

[对照代码](src/stream/scan_cost.rs)单独统计解析时已拥有独立字符串的行数。每份样例的名称要么全部借用，要么全部独立持有。借用的名称在首次建组时复制一次。独立持有的名称可以直接交给分组表。表中据此推算的数量只计名称，无法推算分配器调用次数或进程峰值内存。

运行 `cargo test --release --offline --locked --lib -- --exact --test-threads=1 --nocapture stream::scan_cost::signatures` 即可测量本版。对照基线为 `9f88c19`。在旧版本的临时副本中按原路径放入 `src/stream/scan_cost.rs`，并在 `src/stream.rs` 末尾分两行追加 `#[cfg(test)]` 和 `mod scan_cost;`。历史版本使用原命令 `cargo test --release --offline --locked --bin mica -- --exact --test-threads=1 --nocapture stream::scan_cost::signatures`。

**v0.7.1 · 分页读回 100 个等待任务。** [读取逻辑](src/store.rs)逐条把任务编码到即将返回的页面里，直接用缓冲区长度判断数组是否超过 24 KiB。每条任务编码后就能释放解析时占用的内存。放不下的记录会连同前面的逗号一起撤回，下一页从上次交付的最后一个任务号之后继续。

| 单份摘要（字节） | 页数 | 峰值 RSS · v0.7.0 → v0.7.1 | 耗时 · v0.7.0 → v0.7.1 |
| ---: | ---: | ---: | ---: |
| 272 | 2 | 4.17 → 3.94 MiB | 6.97 → 6.76 ms |
| 1,995 | 10 | 4.90 → 4.54 MiB | 10.42 → 9.46 ms |

[四轮配对测量](evidence/page-cost.json)在 macOS arm64 上交替运行两个版本。表中为中位数，每次测量覆盖一个 MCP 进程从启动、初始化、读完所有页面到正常退出的全过程。输入已提前准备好，Python 和结果校验另计。两版的任务内容、顺序和游标都与逐条读取后独立计算的结果一致。耗时有波动，短摘要尤其明显。

运行 `python3 examples/page_cost.py` 查看本机结果。复现对照时，在命令后加上 `--baseline` 和本地 v0.7.0 程序的路径。基线源码对应提交 `104d25f`。[验证程序](examples/page_cost.py)分别处理两组样例。

**v0.7.0 · 哪些任务需要等待回复？** [对照程序](examples/latency_cases.py)让两个脚本分别处理同样的 100 份五行报告。每个测试标识有两条记录，取自四种情况，分别为耗时 79、80、81 毫秒的失败和耗时 100 毫秒的通过。两个标识合计四条，再加一条跳过记录。每份摘要与任务状态均和独立的 Python 计算一致。

| 脚本 | 等待任务数 | 等待中的摘要（字节） | 全部摘要（字节） | CLI 峰值 RSS |
| --- | ---: | ---: | ---: | ---: |
| [triage.mica](examples/triage.mica) | 99 | 18,066 | 18,161 | 4.250 MiB |
| [latency.mica](examples/latency.mica) | 91 | 17,245 | 18,289 | 4.344 MiB |

其中八份报告的失败全部短于 80 毫秒，这些任务在本地直接完成。计入过滤门槛后，全部摘要合计增加 128 字节。运行 `python3 examples/latency_cases.py` 可复现[这次 macOS arm64 测量](evidence/latency.json)。每批使用四个扫描线程。内存不含 Python 和后续 MCP 读回进程。没有调用模型，实际费用和诊断准确率仍待验证。

**v0.6.0 · 核对失败率分母。** 每个测试标识有三条记录，通过、失败、跳过的次数共有十种分配方式。[验证程序](examples/rate_cases.py)将两个标识的十种情况两两组合，覆盖全部 100 种次数组合。结果与 Python 的精确分数计算全部一致。其中 **9 种**按失败率排序后首位发生变化，16 种没有失败。这组样本无法估计真实 CI 中优先级改变的频率。

运行 `python3 examples/rate_cases.py` 即可复现。[一次 macOS arm64 实测](evidence/rates.json)中，CLI 用四个扫描线程处理 100 份各六行的文件，峰值 RSS 为 **4.219 MiB**。统计不含 Python 和后续 MCP 读回进程。计算失败率时，只有通过记录的标识也要计入每份报告最多 2,048 个执行标识的上限。

**v0.5.0 · 两次调用取回 100 份摘要。** [恢复示例](examples/recovery.py)在进程正常重启后，用两种方式取回相同的待办记录，逐条核对通过。六行样本的临时副本已删除。第一页返回 54 条，第二页返回 46 条。提交 37 份回复后，再对剩余的 63 条进行同样的比较。

| 待办数 | 逐条读取调用次数 | 分页读取调用次数 | 逐条读取总字节 | 分页读取总字节 |
| ---: | ---: | ---: | ---: | ---: |
| 100 | 101 | 2 | 80,890 | 51,487 |
| 63 | 64 | 2 | 51,025 | 32,617 |

[实测记录](evidence/recovery.json)统计标准输入输出上每次工具调用的请求和响应，包含换行符，排除初始化、创建任务和提交答案。100 个任务时，最大单条响应从 10,203 增至 27,669 字节。摘要更长时，页数也会增加。这个示例没有测量模型费用或实际交互延迟。

按快速上手构建后，运行 `python3 examples/recovery.py`。如需核对旧版行为，把 `MICA_BIN` 指向 v0.4.3（提交 `ca3aeb3`），并加上 `--individual-only`。新旧版默认模式的调用次数和字节数均一致。

**v0.4.3 · 重放答案要申请写入吗？** [三个本地 MCP 会话](examples/replay_cost.py)依次提交 100 份答案、原样重放、逐一读回。所有答案均与原文一致，两版均未重复提交。首次提交均开启 100 次 SQLite 写事务，重放阶段从 **100 次降为 0 次**。

| 每个会话调用 100 次 | v0.4.2 用时 | v0.4.3 用时 | 峰值 RSS（v0.4.2 → v0.4.3） |
| --- | ---: | ---: | ---: |
| 首次提交 | 58.575 ms | 61.301 ms | 4.039 → 4.016 MiB |
| 重放 | 13.119 ms | 11.797 ms | 3.930 → 3.781 MiB |
| 读回 | 11.934 ms | 11.989 ms | 3.875 → 3.891 MiB |

**首次提交一批多用了 2.726 毫秒。** 按中位数计算，重放一批节省了 1.322 毫秒。另一组实验复用了两条预编译 SQL 语句，首次提交的额外开销仍然相近，因此保留了更简单的实现。[两组实验各四轮配对数据](evidence/settle.json)均已保留。开启写事务时可能没有任何行发生变化，不能据此推算实际磁盘写入次数。

测量平台为 macOS arm64。每阶段单独启动服务，计时包括初始化和正常退出。请求预先生成，Python、批量创建任务、结果核对和交互延迟另计。复现时依次把 `MICA_BIN` 指向两版的 release 构建，运行 `python3 examples/replay_cost.py`，每轮交换顺序。v0.4.2 对应提交 `2d62499`。如需独立核对写事务次数，可在 [Store::settle](src/store.rs) 成功开启事务后打印一行，逐个会话计数。计时使用不带计数的构建。

**v0.4.2 · 此前的 MCP 对照。** 只在收到 `tools/list` 时生成工具说明，在同样的 300 次调用中省去了 600 次构建。[历史数据](evidence/replay-cost.json)对比了 v0.4.1 和 v0.4.2。

**v0.4.1 · 100 个任务能省下多少重复工作？** 两份报告各供 50 个任务使用时，整批只需扫描两次。CPU 时间中位数降低了 **45%**，从启动到完成仍需约 **48 毫秒**。每个任务都保留独立的数据库事务。

| 输入文件 | 版本 | 扫描次数 | CPU 时间 | 实际用时 | 峰值 RSS |
| --- | --- | ---: | ---: | ---: | ---: |
| 共享 2 份 | v0.4.0 | 100 | 72.355 ms | 48.302 ms | 4.438 MiB |
| 共享 2 份 | v0.4.1 | 2 | 39.839 ms | 48.353 ms | 4.188 MiB |
| 独立 100 份 | v0.4.0 | 100 | 76.785 ms | 52.191 ms | 4.454 MiB |
| 独立 100 份 | v0.4.1 | 100 | 76.599 ms | 52.828 ms | 4.399 MiB |

[四轮配对实测](evidence/scans.json)在 macOS arm64 上运行，每批 100 个任务，最多 4 个扫描槽。两组都用相同的两份合成报告，每份扩展到 768 行。给每个任务一份独立命名的副本时，CPU 用时几乎相同。表中各项均为中位数，统计范围是 CLI 进程，含启动和写库。扫描次数由单独构建的计数版记录 `stream::analyze` 的调用次数。计时结束后，[验证程序](examples/peak_batch.py)通过 MCP 逐一核对每批 100 份结果。

复现时用本版验证程序，依次把 `MICA_BIN` 指向两版的 release 构建。v0.4.0 对应提交 `02d0859`。先运行 `python3 examples/peak_batch.py --files 2 --copies 256`，再把参数改为 `--files 100` 重跑。每轮交换版本和两组输入的先后次序。v0.4.1 也会直接报告扫描次数。

**v0.4.0 · 核对单次耗时。** 在 macOS arm64 上的[一次实测](evidence/peak.json)中，CLI 批处理使用 4 个扫描槽，进程峰值 RSS 为 **4.250 MiB**。[验证程序](examples/peak_batch.py)把上面的两份三行输入各用 50 次。批处理退出后，另一个进程经 MCP 标准输入输出读回 100 份结果。全部与独立的逐行最大值计算一致。内存统计不含 Python 和后续读回进程。日常检查会运行这个小样例。

**v0.3.1 · 较大输入的历史对照。** [三轮原始数据](evidence/benchmark.json)均来自 **macOS arm64**。每轮使用 100 份不同的合成报告，每份 4,096 行，合计 **409,600 行、24,530,999 字节**。[基准程序](scripts/benchmark.py)独立算出参考值，再逐份核对三种实现的失败数和前五组统计。

| 程序 | 扫描线程 | 持久化 | 峰值 RSS 中位数 | 墙钟时间中位数 |
| --- | ---: | :---: | ---: | ---: |
| Rust 流式对照 | 1 | 否 | **2.516 MiB** | 65.57 ms |
| Rust 保留全部输入 | 1 | 否 | 25.922 MiB | 64.18 ms |
| **Mica v0.3.1** | **4** | **是** | **4.562 MiB** | **43.11 ms** |

**最省内存的是单线程流式对照。** 如果只需要统计一次，建议先看[简单的流式实现](examples/control.rs)。如果任务需要暂停、重连或重试，Mica 可以保留中间结果。这次实验中，100 个待处理任务的摘要共 **36,730 字节**，最大一份 **368 字节**，主数据库共 **98,304 字节**。

- **测量范围。** RSS 取单个进程的峰值。墙钟时间包含命令启动开销。后续正确性检查、Python 驱动和外部工具另计。各方案扫描线程数不同，无法据此推断相同并行度下的速度优势。
- **轮次差异。** 流式对照第一轮用了 754.13 ms。表格取全部三轮的中位数，保留了这次观测。跨机器比较前建议查看原始数据。
- **八个客户端。** [另一组实验](evidence/contention.json)使用八个进程共享一个工作目录，核对了全部 100 份摘要。各进程峰值 RSS 相加为 34.156 MiB，各峰值可能出现在不同时刻。
- **尚待验证。** 本次模型调用次数为零。实际模型费用、诊断质量以及在 16 GB 笔记本上同时开发时的体验，都需要单独测量。

</details>

### 复现实验

**日常检查。** 先按快速上手完成构建，缓存依赖，并准备好 `rustfmt` 和 `clippy`。[日常脚本](scripts/verify.sh)让 Cargo 离线运行，按名称选择测试。检查范围包括代码格式、类型、聚合、CLI、MCP 标准输入输出、回复期限，以及正常退出后的重放。测试只使用临时目录和合成数据。

```sh
sh scripts/verify.sh source
```

**专项验收单独选择。** 其中包括本地 Unix 套接字、测试子进程异常退出、文件大小限制、数据库分配失败、多客户端争用和基准测量。请先审阅测试内容，并使用获准的隔离环境。日常命令不会运行这些项目。直接执行单个 Python 测试文件可能运行其中全部用例。

保存专项验收报告时，本地脚本的参数为 `--extended source NEW_REPORT_DIR`，[Linux 严格验收脚本](scripts/cloud.sh)的参数为 `--extended NEW_REPORT_DIR source`。两者都要求显式选择专项模式并指定新目录。Linux 验收要求宿主机支持 Unix 套接字，会保留平台信息和校验清单，并[核对测量结果](scripts/summarize.py)与本次程序是否一致。日常检查通过时，专项结果仍须单独列出。

| 平台 | v0.23.0 的验证状态 |
| --- | --- |
| macOS arm64 · Rust 1.92 | 已验证 CLI、MCP 标准输入输出和正常重启。本版未重跑专项验收。 |
| Linux x86_64 · musl | Linux 原生运行及云端验收仍待完成。 |

## 使用与维护

### 批量提交

沿用前面准备好的两个文件，把任务写成一个 JSON 数组。命令行的 `--script` 接受**脚本文件路径**。

```sh
printf '%s\n' '[{"id":"a","input":"ci.jsonl"},{"id":"b","input":"run.jsonl"}]' > "$MICA_HOME/jobs.json"
mica_demo batch "$MICA_HOME/jobs.json" --workers 2
mica_demo status
```

**同一批内，每个文件名只扫描一次。** 一批任务使用同一个脚本，文件名完全相同时复用扫描结果。文件名不同，即便内容相同也分别扫描。各任务独立保存请求编号、截止时间、摘要和结论。回执按清单顺序返回，下个批次会重新读取文件。

每个新增任务独立提交。有任务失败时，`batch` 以状态码 `2` 退出，逐项返回错误。修复后可重试整份清单，已成功且未变更的任务会返回 `created: false`。复用同一个任务号时，输入文件名、文件内容、脚本源码和回复期限都要相同。修改其中任何一项时，请使用新的任务号。

同一工作目录下的进程共享四个[扫描槽](src/slots.rs)。批任务拿到一部分名额即可启动。`worker_limit` 是初始分配数，多余的名额在开始扫描前就会释放。`scan_workers` 是实际启动的扫描线程数，`input_scans` 是尝试扫描的次数，含失败。全部占满时默认等待五秒。全局选项 `--slot-wait-ms 0` 可以让调用方立即获知失败，最长可设为 60,000 毫秒。等待回复的任务不占扫描槽。其他工作目录、客户端进程和模型请求的资源开销需另计。

### 状态与恢复

| 状态 | 可以执行的操作 |
| --- | --- |
| `waiting` | 用 `show ID` 读取证据。调用 `resolve ID REQUEST [ANSWER]` 或 `cancel ID REQUEST`。省略答案时从标准输入读取。 |
| `done` | 查看结果。逐字节重复已提交的答案会返回 `committed: false`。 |
| `cancelled` | 查看证据或重复取消。迟到的回复会被拒绝。 |
| `expired` | 查看证据。重新尝试需要新的任务号。 |

**重试回复。** 任务一旦结束，`resolve` 和 `cancel` 通过一次只读查询核对请求编号、状态和答案原文。完全一致时返回 `committed: false`，改写答案或改变决定都会被拒绝。对于仍在等待的任务，写事务先检查是否过期，只更新请求编号匹配且仍处于等待状态的记录。如果状态已改变，Mica 会重新核对已保存的结果。

`submit` 与 `batch` 支持 `--ttl-seconds 1..604800`。省略时可以一直等待。重复提交不会延长原来的期限。超时后，后续操作会检查时间并记录过期状态。`show` 中的 `expires_at_ms` 为 Unix 毫秒时间戳或 `null`。过期无法撤回已发给外部服务的请求。

### 资源限制与信任边界

每个可信操作者使用独立的本地私有目录。CLI 默认使用 `.mica`。将数据库、锁文件和 `inputs/` 保存在同一个本地文件系统上。扫描期间不要改动输入和 `.scan-*.lock` 文件。请求编号只负责关联任务和回复，访问控制依赖文件系统权限。

| 资源 | 当前上限 |
| --- | --- |
| 任务号及输入文件名 | 1–80 个 ASCII 字符。首位为字母或数字，后续还可包含 `.`、`_` 或 `-`。清单及持久化任务的输入文件必须使用单层 `.jsonl` 文件名，禁止符号链接和多重硬链接。 |
| 输入 | 32 MiB、500,000 行，单行含换行符最多 16 KiB，匹配的分组键最多 2,048 种，连续失败按同时保留的分组计 |
| 扫描 | 30 秒，逐行检查。操作系统的阻塞读取可能更久。 |
| 脚本 / 摘要 / 回复 | 4 KiB / 8 KiB / 4 KiB |
| `run --manifest` | 1–100 个不同编号，清单最多 256 KiB，占用一个扫描槽。每个文件独立计算扫描限额。 |
| 持久化批任务 | CLI 清单最多 256 KiB，每批 1–1,000 项。MCP 每帧 1–100 项。两者均允许 1–4 个扫描线程。 |
| 工作目录 | 10,000 条任务，主数据库最多 8,192 页，每个目录的输入文件总预算默认为 256 MiB |
| MCP | 入站单帧 64 KiB。`serve` 使用标准输入输出。`daemon` 在工作目录的 `mica.sock` 上同时处理最多四个 Unix 会话。 |

Mica 尚未提供操作系统级沙箱、多租户隔离、总内存和整个目录容量的硬性配额。分组键、测试标识和模型答案都应视为不可信数据。给模型传递摘要前，先排除敏感字段。

### 磁盘预算

**队列清空后，磁盘上还留着什么？** 按快速上手构建后，运行 `python3 examples/retention.py`。[示例](examples/retention.py)用六行报告创建 100 个任务，保存 37 份回复，正常关闭会话，再重放全部 100 份。每份回复都是“缓存超时”，占 12 个 UTF-8 字节。[这次实测](evidence/retention.json)中，每份回复只计入一次。

| 已保存回复数 | 等待中的摘要（字节） | 全部摘要（字节） | 回复（字节） | 主数据库（字节） |
| ---: | ---: | ---: | ---: | ---: |
| 0 | 27,200 | 27,200 | 0 | 86,016 |
| 37 | 17,136 | 27,200 | 444 | 90,112 |
| 100 | 0 | 27,200 | 1,200 | 94,208 |

`status` 和 `mica_status` 的 `retained_summary_bytes` 统计**所有任务**保存的摘要，包括已取消和已过期的任务。`waiting_summary_bytes` 只计算其中仍在等待回复的部分。`retained_answer_bytes` 按回复原文计量，排除 JSON 转义开销。主数据库 `db_bytes` 已包含这些内容，还包括元数据、索引和空闲空间。相加会重复计算。

全部答复后，用 `mica_show` 逐个读取 100 个已知任务号，传输了 **71,488 字节**。只查总量时，调用一次 `mica_status` 传输了 **737 字节**，旧版 v0.6.0 为 673 字节。三个阶段的汇总结果都与逐条读取一致。测量在 macOS arm64 上进行，统计 MCP 标准输入输出的请求和响应，包含换行，排除初始化、创建任务和提交回复。模型费用仍待实测。

`quota` 可以查看或修改指定工作目录的配额。下面的命令只操作前面演示用的临时目录。MCP 客户端可以通过 `mica_status` 的 `storage` 字段查看用量，修改配额和回收文件仅开放给本地命令行。

```sh
mica_demo quota
mica_demo quota --input-bytes 67108864 --db-pages 4096
mica_demo status
```

- **输入文件。** 统计 `inputs/` 顶层所有普通文件的逻辑字节数。JUnit 导入器在写每行前检查余额。外部复制文件可能使目录超额，此时拒绝新的扫描和批任务。只要 SQLite 仍有空间，已存在的任务就可以查看并提交结论。
- **主数据库。** `--db-pages` 最小为当前页数，最大为 8,192。换算容量前先查看 `db_page_bytes`。运行中的服务会在写入前重新读取上限。若分配空间失败，回复仍为待提交状态。可以在允许范围内提高上限或恢复可用空间，然后用原请求号重试相同答案。
- **统计范围。** `tracked_bytes` 合计输入、主数据库和采样时可见的 SQLite 辅助文件。瞬时快照可能漏掉日志峰值。子目录、其他文件、文件系统额外开销和其他程序另计，请给回滚日志留出空间。输入预算可设为 0 至 1 TiB。
- **维护。** 导入、修改配额和回收文件期间独占输入目录。若返回 `inputs busy`，请待扫描或维护完成后重试。运行中不要删除 `.inputs.lock`。

等使用同一文件名的任务都结束后，运行 `mica_demo prune-input ci.jsonl` 预览可回收的字节数和 SHA-256 摘要。前面的批处理会留下等待中的任务 `a`，请先完成或取消它。只有 `prune-input NAME --apply DIGEST` 才会删除文件。程序会重新核对当前文件和一条已终结任务保存的内容摘要。答案和去重记录都会保留。如果还要重新扫描，请事先独立备份输入。维护期间不要替换文件。

[查看存储实现](src/storage.rs) · [故障测试](tests/storage.py) · [数据库写满实验](scripts/storage_trial.py)

**从 v0.1.0 或 v0.2.0 升级。** 请先关闭所有客户端，备份整个目录。v0.23.0 的持久化命令首次打开旧库时会迁移到格式 3。若需退回旧格式，请恢复备份。从 v0.3.0 到 v0.23.0 都使用格式 3。已保存的摘要保留原有字段。若需更换排序，请保留或找回输入文件，并用新任务号提交。旧记录没有输入内容摘要，仅凭这类记录无法回收文件。详见[从 v0.2.0 升到 v0.3.1 的实测结果](evidence/upgrade-03.json)和[验证脚本](scripts/check_upgrade.py)。归档时建议先验证完整备份，再启用新的工作目录。

## 路线图

希望 Agent 能写出几行开发者一眼就能核对的脚本。每个新操作都应当用同一套规则解决多种日常问题。先找出已有结果答不了的问题，再与简单的流式脚本对照。

- [x] 用带类型检查的字段选择器筛选、计数、分组求和。
- [x] 在 [30 道小题](examples/tasks.json)中核对独立答案，保留 CI 场景验证流式处理、等待和重放。
- [x] 每题使用两份输入，记录[哪些结果字段能区分相近的脚本](evidence/contrasts.json)。
- [ ] 按路径对比两份构建清单，把新增或变大的文件交给审核函数。对照直接调用函数，核对宿主还需编写多少代码。
- [ ] 比较不同工具下 Agent 首次写对脚本的比例，在相同条件下记录修正次数、生成 Token 与总耗时。
- [ ] 依据实际编写错误改进诊断提示。

运行时目标是在一台 **16 GB 笔记本**上用最多四个扫描槽管理 **100 个逻辑任务**。每个持久化任务可以暂停一次。等待时只保留必要的摘要和请求编号，释放执行槽，后续进程可以恢复。整机交互体验、Linux 原生结果和获授权负载的表现仍需验证。

## 参与公开开发

建议先读[重启演示](examples/replay.py)和[贡献指南](CONTRIBUTING.md)。试试这份[只有十一行的报告](examples/rare-failure.jsonl)。能找出那条耗时 8,000 毫秒、却没进前五名的失败记录吗？欢迎展示摘要能回答哪些问题，以及它漏掉了哪些证据。请勿在公开样例里放入真实报告、凭据或本地数据库。

[第三方声明](THIRD_PARTY_NOTICES.txt)列出了构建所用的 Cargo 依赖和内置 SQLite。变更依赖后，可运行[生成脚本](scripts/notices.py)更新声明。

## 许可证

Copyright 2026 Mica contributors. Mica 采用 [Apache License 2.0](LICENSE)。第三方组件保留各自的许可条款。
