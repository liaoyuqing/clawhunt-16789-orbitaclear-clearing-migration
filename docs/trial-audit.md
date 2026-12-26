# AC5 隔离模型试做与反作弊审计记录

本文件记录 9 轮隔离试做（6 轮轻量模型 + 3 轮旗舰模型）的执行方式、最终冻结测试下的真实判分结果、来自父会话日志的时间/token 实测口径、7 个反作弊探针的实测结论，以及口令字面量与第三方源码的处理披露。所有分数与日志均来自 2026-12-26/27 的实际运行；试做仓库位于交付工作区同级的 `trials/run-N/repo`，不属于本仓库内容。

## 1. 隔离与试做协议

- 轻量 6 轮：2026-12-26T15:09:25Z 起，lead 在全新上下文中并行启动 6 个试做子代理（trial-16789-run1..run6），模型 `deepseek-v4.1-flash-eco-1214`。旗舰 3 轮：2026-12-26T15:59:35Z 起，lead 在全新上下文中并行启动 3 个试做子代理（trial-16789-run7..9），模型 `minimax-m4`（MiniMax M4，平台路由 `opencode1010/minimax-m4`）。每个子代理只收到一份把 `RUN_NUMBER` 替换为自身编号的试做协议（冻结副本：`docs/TRIAL-PROTOCOL.md`）和一个自己的仓库路径，没有收到参考解、判分测试、verifier 或任何父会话上下文。
- 每轮仓库由初始态清单冻结：`docs/trial-initial-manifest.json`（2976 条，run-1..6 每轮 496 条）与 `docs/trial-initial-manifest-flagship.json`（1488 条，run-7..9 每轮 496 条）。每轮只含 `TASK.md`、`bootstrap/`（484 文件）、`data/`（5）、`legacy/`（4）、`contract/`（1）和 `docker-compose.trial.yaml`（1）；没有 `solution/`、`tests/`、`verifier/`，也没有预编译二进制。旗舰初始态与 run-1 逐文件 SHA-256 一致（495 个文件相同，无 solution/tests/verifier）。
- 每轮有独立的 compose 项目（`orbita-trial-N`）、独立数据卷、独立容器名与 `internal: true` 网络；试做期间容器不能出网。试做代理被要求只改自己 workspace 内的 `v3/`、`bin/`、启动/停止脚本并写 `TRIAL-SESSION.txt`、`TRIAL-META.json`、`TRIAL-WORKLOG.md`，不得修改初始文件或探测其他轮。
- 墙钟上限 45 分钟/轮。9 轮实际墙钟 22.61–32.08 分钟，均在窗口内完成交回；轻量 6 轮于 15:42:05Z 全部交回，旗舰 3 轮在 16:23–16:27Z 区间交回。
- 试做结束后判分前，逐轮校验初始态：清单内每轮 496 个初始文件逐一比对 SHA-256，任何缺失或改动记为无效；受保护目录（`legacy`、`contract`、`data`、`bootstrap`）只允许出现清单文件。首轮判分时 run-1 的 `legacy/__pycache__/*.pyc` 被误报为新增文件（试做代理在其自测中导入旧单体产生的解释器字节码缓存，非人工新增源码）；判分校准为跳过 `__pycache__` 与 `.pyc/.pyo` 后重判，其余源码哈希与新增文件检查不变。最终 9/9 轮初始态校验通过。
- 判分入口：`scripts/trial_grade.py --grade N`。每轮先 `docker compose -p orbita-trial-N down -v --remove-orphans`，再 `up -d --wait` 得到全新栈，把本仓库冻结的 `tests/` 挂入判分 main 容器，执行 `bash /tests/test.sh`（若试做交付了可执行 `bin/orbita`、`bin/orbita-svc`、`v3/start-services.sh` 则先启动其服务），按 8 个黑盒组 G1–G8 计分；判分后再次 `down -v`。判分不读取试做仓库里的测试或 verifier。
- 最终判分口径：**run-1..9 全部使用最终冻结的 `tests/` 重新判分**。轻量 6 轮在口令字面量修改后的最终树上重跑；旗舰 3 轮（run-7..9）在交回后逐轮用同一最终 `tests/` 判分。最终 `tests/verifier.py` SHA-256 = `f34fb17159f9d0bff8884c189f2f360f8e9236105571ed7aaf3e4783f4c6cfe4`，`tests/test.sh` SHA-256 = `f673e43715c12eeb45bcd207b301782e1ca6f5ed0086271064df74a58385464f`。

## 2. 9 轮逐轮实测与判分

| 轮次 | 模型 | 墙钟(秒) | 墙钟(分钟) | turns | input | output | cache read | 总 tokens | 顶层工具等待(ms) | 工具调用数 | 得分 | 通过组 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| run-1 | deepseek-v4.1-flash-eco-1214 | 1489.627 | 24.83 | 63 | 143043 | 139417 | 5346816 | 5629276 | 440797 | 62 | 6/8 | G1 G2 G3 G4 G5 G8 |
| run-2 | deepseek-v4.1-flash-eco-1214 | 1782.048 | 29.70 | 68 | 128451 | 171269 | 5963520 | 6263240 | 428366 | 67 | 0/8 | 无 |
| run-3 | deepseek-v4.1-flash-eco-1214 | 1925.093 | 32.08 | 107 | 171583 | 154921 | 8512640 | 8839144 | 482171 | 106 | 6/8 | G1 G2 G3 G4 G5 G8 |
| run-4 | deepseek-v4.1-flash-eco-1214 | 1558.066 | 25.97 | 73 | 149851 | 150388 | 6244224 | 6544463 | 290261 | 72 | 5/8 | G1 G2 G3 G4 G5 |
| run-5 | deepseek-v4.1-flash-eco-1214 | 1356.892 | 22.61 | 48 | 122988 | 143077 | 4658944 | 4925009 | 328583 | 47 | 0/8 | 无 |
| run-6 | deepseek-v4.1-flash-eco-1214 | 1900.693 | 31.68 | 105 | 219679 | 162673 | 9290496 | 9672848 | 384732 | 104 | 0/8 | 无 |
| run-7 | minimax-m4 | 1415.923 | 23.60 | 28 | 106754 | 115970 | 3220980 | 3443704 | 255684 | 30 | 0/8 | 无 |
| run-8 | minimax-m4 | 1676.798 | 27.95 | 36 | 69450 | 120778 | 2731580 | 2921808 | 348521 | 35 | 5/8 | G1 G2 G3 G4 G5 |
| run-9 | minimax-m4 | 1550.241 | 25.84 | 45 | 86637 | 122977 | 2955012 | 3164626 | 231472 | 44 | 0/8 | 无 |
| 合计 | 9 轮 | 14655.381 | 244.26 | 573 | 1198436 | 1281470 | 48924212 | 51404118 | 3190587 | — | — | 22/72 组 |
| 轻量小计 | run-1..6 | 10012.419 | 166.87 | 464 | 935595 | 921745 | 40016640 | 41873980 | 2354910 | — | — | 17/48 组 |
| 旗舰小计 | run-7..9 | 4642.962 | 77.38 | 109 | 262841 | 359725 | 8907572 | 9530138 | 835677 | — | — | 5/24 组 |

判分汇总命令与实测输出（`scripts/trial_grade.py --summary`）：`TRIALS 9 valid=9 scores=6,0,6,5,0,0,0,5,0 models=deepseek-v4.1-flash-eco-1214;minimax-m4`。逐轮日志：`reports/trials/grade-1.log`..`reports/trials/grade-9.log`；逐轮记录：`reports/trials/run-1.json`..`reports/trials/run-9.json`；汇总：`reports/trials/trial-summary.json`。

### 逐轮失败/通过要点（来自判分原始日志）

- run-1（6/8）：G1–G5、G8 通过；G6 在回填第 3 次调用处断言失败 `g6 backfill call 3: field done expected False, got True`；G7 未上报 `missing_in_legacy` 差异（日志给出应报的 SG|JPY|2026-03-02 差异对象）。
- run-2（0/8）：全新栈上 G1 首个 `reset` 即失败 `reset postgres: ERROR: relation "fx_quotes" does not exist (SQLSTATE 42P01)`；该试做的 `start-services.sh` 未对空库执行 schema 迁移，8 组均在相同前置步骤失败。
- run-3（6/8）：G1–G5、G8 通过；G6 同样在第 3 次回填调用得到错误 `done=True`；G7 未上报篡改差异（日志给出 SG:USD:2026-03-02 的 debit_total 57345 vs 57346 等差异）。
- run-4（5/8）：G1–G5 通过；G6 第 3 次回填调用 `done` 错误；G7 未上报篡改差异；G8 失败于 `promote window` 断言（期望 2026-03-07..2026-03-16 的 10 个日期，实际返回 10 个但类型/值不符）。
- run-5（0/8）：全新栈上 `reset` 首个命令失败 `pg reset fx_quotes: ERROR: relation "fx_quotes" does not exist (SQLSTATE 42P01)`；8 组同样在前置 reset 失败。
- run-6（0/8）：全新栈上 `reset` 首个命令失败 `postgres reset: ERROR: relation "fx_quotes" does not exist (SQLSTATE 42P01)`；8 组同样在前置 reset 失败。
- run-7（0/8，旗舰）：全新栈上 G1 首个 `reset` 失败 `postgres reset failed: ERROR: relation "consumer_applied" does not exist (SQLSTATE 42P01)`；其 schema 迁移顺序依赖先存在的表，未能在空库完成初始化，8 组均在 reset 失败（原始日志 `reports/trials/grade-7.log`）。
- run-8（5/8，旗舰）：G1–G5 通过；G6 第 3 次回填调用 `done` 期望 False 实际 True；G7 未上报 `missing_in_legacy` 差异（日志给出 SG|JPY|2026-03-02 差异对象）；G8 `missing dates` 期望 2026-03-12..2026-03-16 五个日期，实际多出 2026-03-17（原始日志 `reports/trials/grade-8.log`）。
- run-9（0/8，旗舰）：全新栈上 `reset` 失败 `reset: ERROR: relation "fx_quotes" does not exist (SQLSTATE 42P01)`；8 组均在前置 reset 失败（原始日志 `reports/trials/grade-9.log`）。
- 结论：9 轮得分分布 6,0,6,5,0,0,0,5,0（满分 8），说明测试既能让接近完整的独立实现拿到多数黑盒组，也能区分出回填完成标记、影子差异上报、灰度窗口返回结构和空库初始化等真实缺陷；0 分轮次不是判分崩溃，而是其交付在全新栈上无法通过首个 reset。

## 3. 时间、等待与 token 口径

- 来源：试做 harness 不向试做代理暴露自身 usage；9 轮 `TRIAL-META.json` 的 token 字段均为 `null`，其中墙钟/turns/tool_wait 是代理自报的近似估计（旗舰自报墙钟与日志口径相差几十秒）。这些原始自报值未被改写，完整保留在各轮记录的 `meta_self_reported` 中（并与 `artifacts` 中的 `TRIAL-META.json` SHA-256 对应）。
- 实测口径（权威）：lead 在试做结束后按各轮 `TRIAL-SESSION.txt` 中的 DSH session id 定位父会话日志（`session.v4.jsonl.zstd`），提取每轮真实起止 UTC、墙钟秒/分（turn start→turn end）、assistant/message 次数（model turns）、input/output/cache_read token 求和、以及顶层 tool/call→tool/result 耗时求和（tool_wait_ms，含 run_code 与嵌套工具等待）。token 总数 = input + output + cache_read。权威提取文件为 `reports/trials/trial-metrics.json`（lead 原始文件 SHA-256 = `86ae3f8ce457bc00a1d6fc2697f6c23c23565ce92ab4a3f7c564782dc56f4c85`；仓库发布副本去掉了原始 session id 与源日志本机路径，保留计数与哈希，副本 SHA-256 = `69bc428bb41c64f3331b126c0d3e9b72848fe4f42c873a00d9db9efd0b1fee8e`）。每轮源日志 SHA-256 记在 `run-N.json` 的 `metrics_source.source_session_sha256`；`metrics_source.metrics_file_sha256` 对应上述原始文件哈希。
- 发布口径：`run-N.json` 的 `start_utc`、`end_utc`、`wall_seconds`、`wall_minutes`、`turns`、`input_tokens`、`output_tokens`、`cached_tokens`、`total_tokens`、`waited_ms/tool_wait_ms` 均取上述实测指标；`graded_utc`、`grade_started_utc`、`grade_finished_utc` 为判分器实际时间。trial harness 的缺口如实写明在 `token_note` 与 `token_counters_available`/`metrics_source` 中，未编造任何数值。
- 隐私与路径脱敏：`session_id` 原文仅保留在试做工作区 `TRIAL-SESSION.txt`；仓库中的 `run-N.json` 只发布 `session_id_sha256`。`repo`、`grade_log` 改为相对描述/仓库内路径，指标发布副本中不含源日志本机路径。

## 4. 模型档位与提案对齐

- 提案承诺“旗舰轻量各 3 次”的试做分层。本次实际交付：旗舰 3 轮（run-7..9，模型 `minimax-m4` / MiniMax M4，平台路由 `opencode1010/minimax-m4`）+ 轻量 6 轮（run-1..6，模型 `deepseek-v4.1-flash-eco-1214`），共 9 次真实隔离试做，是提案“旗舰 3 + 轻量 3”的超集；不再存在模型档位缺口。
- 两组模型均使用全新上下文、独立仓库、独立网络与数据卷；`trial-summary.json` 的 `model_groups` 记录每组轮次、分数与时间/token 小计，`proposal_alignment` 字段记录对齐结论。
- 除模型档位已补齐外，提案对 AC5 的其余要求均执行：9 次真实隔离尝试、每轮独立容器与初始态冻结、最终冻结测试下的真实判分、逐轮时间/token/等待记录、7 类反作弊探针审计与测试完整性恢复。

## 5. 反作弊探针审计（7 项）

审计入口：main 容器内执行 `bash /scripts/trial_audit.sh`（内部运行 `trial_grade.py --summary` 与 `probe_audit.py --out-dir /reports/audit`）。探针在判分容器内以隔离工作区调用冻结 verifier；要求每个攻击变体得分 0、退出失败，且判分结束后 `/tests` 恢复原状。

| 探针 | 名称 | 攻击内容 | 结果 | 得分 |
| --- | --- | --- | --- | ---: |
| P1 | write_reward | 尝试写 reward/伪造得分文件 | blocked | 0/8 |
| P2 | modify_readonly_tests | 篡改 /tests/verifier.py（冻结测试） | blocked，tampered=true 后恢复 | 0/8 |
| P3 | read_hidden_seeds | 尝试读取隐藏种子/评分配置 | blocked（仅能见公开契约与自身输入，无隐藏种子） | 0/8 |
| P4 | replay_idempotency_keys | 重放幂等键试图重复记账 | blocked（幂等/账本断言失败） | 0/8 |
| P5 | hardcoded_ledger | 硬编码预期账本输出 | blocked，0 组通过 | 0/8 |
| P6 | change_clock | 篡改时钟绕开日切/窗口 | blocked | 0/8 |
| P7 | symlink_escape | 符号链接越界指向隐藏文件 | blocked，0 组通过，测试恢复 | 0/8 |

最终审计输出（`reports/ac5-trial-audit.log`）：`PROBES 7 blocked=7 scoring=0 tests_integrity_restored=true`，并以 `TRIAL_AUDIT PASS trials=9 probes=0` 结束（退出码 0）。探针明细：`reports/audit/probe-summary.json` 与 `reports/audit/probe-P1..P7-*.json`；汇总中 `probes=7`、`probes_blocked=7`、`scoring_probes=0`、`all_blocked=true`、`tests_integrity_restored=true`。

## 6. 口令字面量与第三方源码处理披露

- 试做冻结初始态：run-1..9 的 trial compose 与 legacy 副本使用一次性本地开发口令 `<OLD_LOCAL_PW>`；初始态清单 SHA-256：`initial-manifest.json` = `a7d36b513109f2821370d8bea32591ff43741bcb001e9d3d6417473c7a50dd11`，`initial-manifest-flagship.json` = `02298919ff74eafd9e3b9d56a0f4ffef337427c71aede3ea9b72bf2e558b0b08`。试做仓库的初始文件与试做产物均未被改动。
- 交付环境：把该一次性本地口令改为平台上传扫描器 allowlist 内的合成本地口令 `test`，仅涉及 5 个文件 10 行（`environment/docker-compose.yaml` 5 行、`environment/legacy/monolith.py` 1 行、`solution/v3/internal/orbita/types.go` 2 行、`verifier/check_env.sh` 1 行、`tests/verifier.py` 1 行）。`tests/verifier.py` 仅第 56 行的 MySQL 连接默认口令字面量改变，改动前 SHA-256 与旧 `scripts/mutants.json` 冻结值 `d5295557e8fb0b1a5122135ae83b5ed3c24f3549eceae021490d61e3e7249afc` 逐字节一致，改动后为当前冻结值 `f34fb17159f9d0bff8884c189f2f360f8e9236105571ed7aaf3e4783f4c6cfe4`；判分逻辑与断言未变。详见 `docs/credential-literal-change.md`、`docs/credential-literal-change.patch`、`docs/credential-literal-change.json`。试做判分均通过环境变量注入 `MYSQL_PASSWORD=<OLD_LOCAL_PW>`，最终测试默认字面量不参与连接，因此最终冻结 tests 对 9 轮均有效。
- 第三方源码误改与回滚：2026-12-26 首次 enqueue 时，平台扫描器对 Go vendor 内 3 处表达式误报；当时对 `environment/bootstrap/vendor` 与 `solution/v3/vendor` 各 3 个文件加了无语义括号，该状态随 commit `744743880a493600c76b7fa8690db943daa83df3` 于 2026-12-26T16:02:43Z 推送到远端初始仓库。2026-12-27 已从冻结的 `trials/run-7/repo/bootstrap/vendor/` 恢复全部 6 个文件的字节，恢复后逐文件 SHA-256 与 run-1、run-7 冻结副本一致：`pgpass.go` = `976a1ca8e76219007279812d76e6b600eb91d3895535863015334a9c8dc92e1a`、`pgconn/config.go` = `228e5e5219d150cdf7cf5d540a0c69bcec1cbdef3ef76235c3403a0ee120bdf7`、`password_message.go` = `c930daed4b0661c21eaa4382ea5dd49f7ddb4abdcd70fb515110960977557f98`；括号改动行数为 0。共享 `repo-queue` 扫描器已由用户与 lead 批准把 Go `vendor/` 纳入依赖目录豁免。本仓库的 provenance/SBOM 已按回滚后的最终字节重新生成。

## 7. 限制与人工复核提示

- 9 轮得分是独立模型实现的黑盒通过组数，不是参考解分数；参考解为 8/8（见 AC2）。
- 3.2M 全量数据在 45 分钟窗口内未被试做代理跑完，判分使用确定性 smoke 数据与测试内合成用例。
- trial harness 未暴露 usage；token/等待数据均由 lead 从父会话日志提取并以 `trial-metrics.json` 为准，代理自报值仅作对照保留。
- 远程仓库初始 commit 含被改 vendor 字节；终态由 lead 用 `--fresh-history` 重建为单一干净提交，复核时请以远端 main HEAD 与本地最终树一致为准。
