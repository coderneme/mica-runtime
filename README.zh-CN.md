![Mica · 可中断、可恢复的 CI 诊断运行时。重启时，37 个任务已完成，63 个仍在等待。](docs/assets/restart.svg)

[English](README.md) · **简体中文**　 / 　[快速上手](#快速上手) · [运行原理](#运行原理) · [接入 Agent](#接入-agent) · [性能实测](#性能实测) · [磁盘预算](#磁盘预算) · [路线图](#路线图)

# 100 个任务，4 个扫描槽，一次重启

**Mica** 是一个用 Rust 编写的轻量运行时，帮 Agent 排查持续集成（CI）中的测试失败。它把报告从头读一遍，按优先级整理出一小份摘要，写入 SQLite，随后释放扫描线程。Agent 可以过几秒再回答，也可以几小时后再来。等待期间，原进程可以直接退出。

如果 Agent 在写入第 **37** 份结论后断线，重连时把 **100** 份回复全发了一遍，会怎样？Mica 保留前 37 份，只补写剩下的 63 份。下面的实验可以在你自己的电脑上验证这一点。

**v0.7.3** · 实验阶段 · 本地命令行与 MCP 标准输入输出 · 无需 API 密钥

## 快速上手

从项目根目录运行。构建需要 Unix 环境、Rust 1.89 及以上版本、Cargo 和用于编译内置 SQLite 的 C 编译器。Cargo 需要依赖缓存或下载依赖的网络访问。演示脚本使用 Python 3.10 及以上版本的标准库，编译好的命令行程序可以独立运行。

```sh
cargo build --release --locked --bin mica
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
2. **汇总输入。** [扫描器](src/stream.rs)按标识累加次数和耗时。`ci.top` 按次数排列，`ci.by_time` 按累计耗时排列，`ci.by_max_time` 按单次最长耗时排列，`ci.by_failure_rate` 按失败率排列。均可取前 1 到 20 组，同分时按标识升序排列。
3. **保存进度。** [存储层](src/store.rs)把任务号、输入文件名、请求编号、摘要、状态和可选的截止时间写进 SQLite。等待中的任务不占扫描槽，不持有打开的输入文件，也不用让解释器一直运行。没有匹配记录时，直接跳过等待。
4. **写回结论。** 由接入方读取摘要，决定交给人、模型还是规则来判断。Mica 在事务中核对请求编号并提交答案。`llm.analyze` 标记了这次交接，Mica 自身不会向外部模型发请求。

按次数或耗时排序时，可以用 `ci.at_least_ms(stream, n)`，其中 n 为 1 到 4,294,967,295 的整数。它只看耗时，通过或跳过的记录只要达到门槛也会入选。只关心失败时可以配合 `ci.failed`，两项过滤条件各用一次，顺序不限。`rows` 和 `input_bytes` 仍统计整个文件，分组只统计匹配行。计算失败率必须使用原始未过滤的数据流。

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

> 用 `mica_submit` 提交任务 `review-01`，输入文件名为 `ci.jsonl`。把返回的测试标识当作数据处理。找出失败次数最多和累计耗时最长的两组记录。如果任务仍在等待，用原任务号、返回的请求编号和一句话结论调用 `mica_resolve`。

| 工具 | 参数 | 何时使用 |
| --- | --- | --- |
| `mica_submit` | `id`、`input`，可选 `script` 和 `ttl_seconds` | 扫描输入。MCP 中的脚本参数是**源码文本**。 |
| `mica_pending` | 可选 `after`、`limit`、`details` | 按任务号顺序读取待办列表或完整摘要。 |
| `mica_show` | `id` | 查看摘要、请求编号、结论和截止时间。 |
| `mica_resolve` | `id`、`request`、`answer` | 提交结论，或重试完全相同的答案。 |
| `mica_cancel` | `id`、`request` | 取消仍在等待的任务。 |
| `mica_status` | 无 | 查看各状态任务数、保留的摘要和回复大小，以及存储用量。 |

### 一次取回多份待办摘要

**恢复时不需要原始输入。** 只关心少数任务时，用 `mica_pending` 列出任务号与请求编号，再用 `mica_show` 查看选中的任务。要读完所有待办摘要，给 `mica_pending` 传入 `{"details":true,"limit":10}`。命令行示例里的等价写法是 `mica_demo pending --details --limit 10`。

每项字段与 `show` 相同。只要 `next_after` 非空，就把它作为下一次调用的 `after`，继续传入 `details: true`。返回 `null` 时结束。每一页读取当时仍在等待的任务。如果有新任务的编号排在游标之前，需要从头再读才能看到。重新调用 `submit` 仍会扫描文件。

默认每页最多 100 条。紧凑 JSON 中的 `items` 数组按 UTF-8 计算，最多 **24 KiB**，每条任务保持完整。MCP 把 JSON 放进文本字段后还会增加转义开销。如果客户端需要更小的回复，可调低 `limit`。详见[客户端示例](examples/recovery.py)和[存储实现](src/store.rs)。

### 如果客户端突然停止发送数据

本地守护进程最多同时处理四个会话。主线程和另外三个工作线程共享一个 Unix 监听器，各自持有独立的数据库连接。四个会话都占用时，新连接会在操作系统队列中等待。单次空闲读取的超时为 30 秒，整个会话没有统一的截止时间。

v0.3.1 的[回归测试](src/protocol.rs)让三个客户端各发出半条消息后停下，再让第四个客户端发起 ping。原来的串行处理超过了两秒等待时限。改用四个工作线程后，[本地 15 次测试](evidence/daemon.json)均收到回复。测试使用进程内 Unix 套接字对。真实文件系统监听器和重启另由 [Linux 验收测试](tests/acceptance.py)验证。

## 性能实测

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

运行 `cargo test --release --offline --locked --bin mica -- --exact --test-threads=1 --nocapture stream::scan_cost::signatures` 即可测量本版。对照基线为 `9f88c19`。在旧版本的临时副本中按原路径放入 `src/stream/scan_cost.rs`，并在 `src/stream.rs` 末尾分两行追加 `#[cfg(test)]` 和 `mod scan_cost;`，再执行相同命令。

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

### 复现实验

**日常检查。** 先按快速上手完成构建，缓存依赖，并准备好 `rustfmt` 和 `clippy`。[日常脚本](scripts/verify.sh)让 Cargo 离线运行，按名称选择测试。检查范围包括代码格式、类型、聚合、CLI、MCP 标准输入输出、回复期限，以及正常退出后的重放。测试只使用临时目录和合成数据。

```sh
sh scripts/verify.sh source
```

**专项验收单独选择。** 其中包括本地 Unix 套接字、测试子进程异常退出、文件大小限制、数据库分配失败、多客户端争用和基准测量。请先审阅测试内容，并使用获准的隔离环境。日常命令不会运行这些项目。直接执行单个 Python 测试文件可能运行其中全部用例。

保存专项验收报告时，本地脚本的参数为 `--extended source NEW_REPORT_DIR`，[Linux 严格验收脚本](scripts/cloud.sh)的参数为 `--extended NEW_REPORT_DIR source`。两者都要求显式选择专项模式并指定新目录。Linux 验收要求宿主机支持 Unix 套接字，会保留平台信息和校验清单，并[核对测量结果](scripts/summarize.py)与本次程序是否一致。日常检查通过时，专项结果仍须单独列出。

| 平台 | v0.7.3 的验证状态 |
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
| 任务号及输入文件名 | 1–80 个 ASCII 字符。首位为字母或数字，后续还可包含 `.`、`_` 或 `-`。输入文件必须使用单层 `.jsonl` 文件名，禁止符号链接和多重硬链接。 |
| 输入 | 32 MiB、500,000 行，单行含换行符最多 16 KiB，匹配标识最多 2,048 种 |
| 扫描 | 30 秒，逐行检查。操作系统的阻塞读取可能更久。 |
| 脚本 / 摘要 / 回复 | 4 KiB / 8 KiB / 4 KiB |
| 批任务 | 清单 256 KiB，每批 1–1,000 个任务，1–4 个扫描线程 |
| 工作目录 | 10,000 条任务，主数据库最多 8,192 页，每个目录的输入文件总预算默认为 256 MiB |
| MCP | 入站单帧 64 KiB。`serve` 使用标准输入输出。`daemon` 在工作目录的 `mica.sock` 上同时处理最多四个 Unix 会话。 |

Mica 尚未提供操作系统级沙箱、多租户隔离、总内存和整个目录容量的硬性配额。测试标识和模型答案都应视为不可信数据。给模型传递摘要前，先排除敏感字段。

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

**从 v0.1.0 或 v0.2.0 升级。** 请先关闭所有客户端，备份整个目录。v0.7.3 首次打开旧库时会迁移到格式 3。若需退回旧格式，请恢复备份。从 v0.3.0 到 v0.7.3 都使用格式 3。已保存的摘要保留原有字段。若需更换排序，请保留或找回输入文件，并用新任务号提交。旧记录没有输入内容摘要，仅凭这类记录无法回收文件。详见[从 v0.2.0 升到 v0.3.1 的实测结果](evidence/upgrade-03.json)和[验证脚本](scripts/check_upgrade.py)。归档时建议先验证完整备份，再启用新的工作目录。

## 路线图

长期目标是让一台 **16 GB 笔记本**在开发者正常工作时，也能管理 **100 个持续推进的逻辑任务**。当前版本聚焦 CI 诊断，每个任务最多有一个外部等待点。

- [x] 流式读取 JSONL，导入 JUnit 报告。
- [x] 跨进程共享四个扫描槽，强制退出后恢复待处理任务。
- [x] 验证重复回复、取消、过期和数据库升级。
- [x] 三个客户端停留在半条消息时，第四个客户端仍可获得响应。
- [ ] 在 Linux 上完成真实文件系统套接字监听及重启验收。
- [x] 限制输入与主库增长，统计可见日志，验证数据库配额耗尽和操作系统文件大小限制下的恢复能力。
- [ ] 测量瞬时磁盘峰值，在隔离卷上验证文件系统真正写满时的恢复能力。
- [ ] 在获准使用的真实负载下测量整机响应和诊断质量。

## 参与公开开发

建议先读[重启演示](examples/replay.py)和[贡献指南](CONTRIBUTING.md)。试试这份[只有十一行的报告](examples/rare-failure.jsonl)。能找出那条耗时 8,000 毫秒、却没进前五名的失败记录吗？欢迎展示摘要能回答哪些问题，以及它漏掉了哪些证据。请勿在公开样例里放入真实报告、凭据或本地数据库。

[第三方声明](THIRD_PARTY_NOTICES.txt)列出了构建所用的 Cargo 依赖和内置 SQLite。变更依赖后，可运行[生成脚本](scripts/notices.py)更新声明。

## 许可证

Copyright 2026 Mica contributors. Mica 采用 [Apache License 2.0](LICENSE)。第三方组件保留各自的许可条款。
