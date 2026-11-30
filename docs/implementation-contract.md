# 实现契约（Implementation Contract）

> 本文件由 PRD v0.5 附录 C 迁出（v0.6 修订），编号 C.1–C.9 保持不变，供
> [`prd-mapping.md`](prd-mapping.md) 逐条追溯。产品定义见 [`../PRD-v0.6.md`](../PRD-v0.6.md)；
> 实现状态与证据见 [`prd-mapping.md`](prd-mapping.md) 与 [`verification.md`](verification.md)。
> 若与现有代码不一致，以本契约与 PRD 为准；现有代码仅作参考实现。
> v0.6 变化：便携 exe 为主桌面交付、NSIS 安装版降为可选；构建命令对齐仓库实际（Windows venv + npm）。
> **v0.6 修订 2（2026-11-18）**，逐项修订（安全要求一律未放宽，其余条款保持 binding）：
> ① C.4.6 preload 白名单加入 `pickFolder(kind)` 与 `morphd:pick-folder` 通道（C.4.3 原生文件夹
> 选择器所需，主进程校验 sender+kind）；② C.4.2 ProviderProfile 示例 `key_ref` 对齐实际存储格式
> `keychain:morphd:provider:<id>`（仅文档示例变更，不改写已存 ref）；③ C.4.3 明确版本注入约定
> （对象响应带信封 `version`，集合响应带每条记录 `version`）、幂等实现方式（`Idempotency-Key`
> 可选且不以重放实现，危险写重复由状态机 409 拒绝）并把 `423 VAULT_LOCKED` / `502
> PROVIDER_UNAVAILABLE` 纳入状态码集合（`EGRESS_BLOCKED` 保留给企业容器路径）；④ C.4.4 明确消费级
> 提案轮次日志（round-journal）恢复即满足“恢复不重放、不重复计费”。追溯 ADR：0005/0008/0014 及
> `docs/prd-mapping.md` 偏差清单。

## C.1 交付物与仓库结构

**必须交付**：

| 交付物 | 内容 |
|---|---|
| 引擎 | Python 包；任务契约、回放、指标、预算、安全、评测、晋升、回滚 |
| 宿主桥 | dsh 插件（beta）/包装器、Claude Code hook/包装器、Codex 包装器 |
| Web UI | 本地 Web 应用；所有设置、历史、候选、隐私、诊断页面 |
| 桌面 | **便携版 `harness2-morphd-portable.exe`（必交付）**；NSIS 安装版可选；托盘、窗口、原生文件夹选择器 |
| 安装器 | 宿主发现、版本校验、备份/注册/回滚、手动文件夹、卸载 |
| NPM 包 | `@harness2-morphd/cli`、`@harness2-morphd/tray`、`@harness2-morphd/win32-x64` |
| 文档 | 用户帮助、隐私政策、服务条款、诊断说明、发布说明 |
| 测试 | 引擎单测、消费层单测、假 CLI E2E、安装器/Electron/视觉回归 |
| 发布物 | npm tarball、Windows 便携 exe（可选 NSIS）、校验和、SBOM、provenance |

**仓库结构**（以实际仓库为准）：

```
PRD-v0.6.md
morphd/                  # Python 引擎 + 消费层（morphd/consumer/）
tests/                   # pytest + fakes（tests/fakes/）
consumer/web/            # React/Vite 本地 Web UI（构建进 morphd/consumer/webui/）
consumer/electron/       # Electron main/preload/tray
packages/cli/            # @harness2-morphd/cli
packages/platform/       # win32-x64 平台二进制输出
docs/                    # 帮助/隐私/条款/发布说明/本契约
docs/decisions/          # 歧义处理 ADR（C.9）
scripts/                 # Windows PowerShell 构建/发布
vendor/harness2-src/     # pinned Harness²（不修改）
```

目录可以按实现调整，但必须满足模块边界与交付物；不得把 UI、宿主桥、引擎耦合进一个不可测试的单体。CLI 保留为诊断/企业入口，不作为消费级 UI 的依赖。

## C.2 技术栈、版本与构建

| 层 | 技术/版本 | 要求 |
|---|---|---|
| 引擎 | Python 3.12/3.13 | `morphd/`；PyYAML、jsonschema、zstandard；假 CLI 测试 |
| 上游 | Harness² `1cfe254e8d25` | 不修改、不 fork；vendored 副本或 `MORPHD_HARNESS2_SRC`（仅严格引擎路径；消费级不暴露该变量） |
| 宿主桥 | TypeScript + Node | Node `>=20`；dsh 自身要求 `^22.19.0` 或 `>=24.0.0` |
| Web UI | React + Vite + TypeScript | 离线资源；无外部 CDN；严格 CSP；构建进 `morphd/consumer/webui/` |
| 桌面 | Electron + electron-builder | Windows 10/11 x64；portable 必交付，NSIS 可选 |
| Tray helper | 轻量 helper（`@harness2-morphd/tray` / `morphd tray`） | 无引擎/无 UI；随宿主启停；可关；无桌面降级 |
| 平台二进制 | PyInstaller | 不在用户机器上编译；校验和；签名待补 |
| 测试 | pytest、Vitest、Playwright、axe-core | 视觉回归 100%/125%/150% DPI |
| CI | Windows 矩阵 | 引擎/消费层/安装器/视觉 |
| 包管理 | npm（consumer/packages）、pip（engine） | 锁定依赖；npm provenance |

**构建命令**（Windows venv， never WSL；与 CLAUDE.md 一致）：

```sh
./.venv-win/Scripts/python.exe -X utf8 -m pytest -q      # Python 测试
./.venv-win/Scripts/ruff.exe check morphd tests          # Python lint
npm test                                                 # 全量验证
npm --prefix consumer/web run lint / run build / test    # Web UI
npm run web:visual                                       # 视觉/a11y/键盘矩阵
npm run verify:vendor                                    # 上游 SHA256 校验
npm run engine:build                                     # PyInstaller → dist/morphd-engine.exe
npm run package:win                                      # packages/platform/win32-x64/bin
npm run release                                          # tarballs + Electron NSIS/portable + checksums
```

**发布要求**：npm provenance、2FA、锁定依赖；Authenticode（当前未签名，已知限制）；平台二进制校验和；SBOM；发布说明标注 Windows 10/11 x64 支持矩阵与已知限制。用户端不需要 Python/编译器；NPM 安装器需要 Node >=20；便携 exe 不需要 Node。

## C.3 引擎契约

### C.3.1 `task_contract: 1` 与 checks

```json
{
  "task_contract": 1,
  "task_ref": "dsh-session-abc",
  "instruction": "Fix the report generator and write out/report.md.",
  "workspace": {"dir": "workspace", "sha256": "<64-hex>"},
  "criteria": {
    "checks": [
      {"type": "file_exists", "path": "out/report.md"},
      {"type": "file_contains", "path": "out/report.md", "text": "Summary"},
      {"type": "json_equals", "path": "out/meta.json", "pointer": "/ok", "value": true}
    ]
  },
  "user_turns": [
    {"text": "Fix the report generator and write out/report.md.", "corrective": false},
    {"text": "The totals are still wrong; use the daily table.", "corrective": true}
  ],
  "expected_deliverables": ["out/report.md"],
  "domain": "reporting",
  "source_runtime": "dsh",
  "created_at": "2026-10-21T00:00:00+00:00",
  "provenance": {}
}
```

| 字段 | 约束 |
|---|---|
| `task_contract` | 必须为 `1` |
| `task_ref` | `^[A-Za-z0-9][A-Za-z0-9._-]*$`；全局唯一；无 `/` |
| `instruction` | 非空；等于 `user_turns[0].text` |
| `workspace` | `dir` 固定 `"workspace"`；`sha256` 为脱敏后整树哈希 |
| `criteria.checks` | 离线确定性 check 列表；可空 |
| `user_turns` | 至少 U1；每项 `{text, corrective}`；文本非空 |
| `expected_deliverables` | 相对路径/glob；用于产物存在性 |
| `domain` | 非空；用于分组/经验库 |
| `source_runtime` | `dsh` / `codex` / `claude-code` / `manual` |
| `created_at` | ISO 时间 |
| `provenance` | 任意 JSON；不进入执行 prompt |

- Schema 拒绝未知字段（`additionalProperties: false`）；不得出现运行时专有字段；
- workspace 哈希在脱敏后计算；三宿主共用同一任务契约与 workspace 字节；
- 哈希忽略：`.git/.hg/.svn/.venv/venv/node_modules/__pycache__/.mypy_cache/.pytest_cache/.ruff_cache/.morphd` 及 `.pyc/.pyo/.swp/.tmp`；跳过 symlink；记录可执行位；
- criteria 存放在 workspace 之外，永不进入 prompt/workspace/轨迹。

**Check 类型**：

| type | 字段 | 语义 |
|---|---|---|
| `file_exists` / `file_not_exists` | `path` | 文件存在/不存在 |
| `file_contains` | `path`, `text`, `case_sensitive?` | 文本包含 |
| `file_regex` | `path`, `pattern` | 正则匹配；pattern ≤1000 字符 |
| `files_glob` | `glob`, `min_count` | 匹配文件数 ≥ min_count |
| `file_sha256` | `path`, `sha256` | 文件哈希 |
| `json_equals` | `path`, `pointer`, `value` | JSON Pointer 取值相等 |

所有 check 可带 `hidden: true`；高信号答案进入 `hidden_terms`，不得出现在 instruction、workspace 或轨迹中（v0.6 修订 2，见 ADR-0008）：标记 `hidden: true` 的文本/正则恒进入；`file_sha256` 的 hash 恒进入；`json_equals` 的值仅在高信号（字符串 ≥8 字符、数字 ≥6 位有效数字）或该 check 显式 `hidden: true` 时进入——布尔/平凡值不是高信号答案，否则契约示例 `json_equals /ok true` 的合法通过会被误判泄漏。泄漏断言的 workspace 扫描对象是**脱敏后的原始输入 workspace**（任务库 pristine 树），不是回放后被模型修改的产物树；instruction 与轨迹扫描保持全量 hidden_terms。所有路径必须是 workspace 内相对路径，禁止绝对路径（含 Windows 盘符 `C:/…` 与 UNC）、`..`、NUL、符号链接逃逸。

**任务库与 splits**：

```
<tasks>/<task_ref>/contract.json
<tasks>/<task_ref>/workspace/...
<tasks>/splits.json
```

- `splits.json` 的 `assignments` 必须覆盖全部 task；split 名为 `train/test/holdout`；
- 默认 holdout 20%，剩余按 50/50 切 train/test；按 `hash(seed:task_ref)` 稳定排序；
- split 文件默认不可变；替换必须显式 `--force`；
- workspace 必须可复算哈希；不匹配则拒绝运行。

**任务导入（dsh 会话）**：

- 读取 `session.vN.jsonl(.zstd)`；首个物理行是 session header；
- 失败信号：`turn/end.reason.kind ∈ {error,blocked,max-tokens,aborted}`；审批拒绝 ≥3；工具错误循环 ≥1；用户纠正；无用户指令；
- `U1..Um` 从 `user/message` 提取；U1=任务；后续按失败上一轮或纠正线索标 `corrective`；
- 纠正线索（不区分大小写）：`no,`、`nope`、`wrong`、`not what`、`instead`、`actually`、`try again`、`retry`、`fix `、`still `、`没`、`不对`、`错了`、`还是`、`重试`、`重新`、`不要`、`改为`；上一轮 `turn/end` 失败也标 corrective；
- 判据从 `<criteria-dir>/<session-id>.json` 读取，支持 `{checks, expected_deliverables, domain}` 或 check 数组；
- 导入前脱敏；脱敏后计算 workspace hash；写入任务库；
- 脱敏上限：20,000 文件 / 250MB；跳过 symlink/凭据文件/泄漏目录；记录 `skipped_*` 与 `redacted_files`。

### C.3.2 运行目录与证据

```
<runs>/<host>/rollouts/<task>/<run-id>/
  meta.json  facts.json  metrics.json  replay.json
  score.json                 # 有判据时
  deliverables/files.json  deliverables/summary.json
  events/                    # 原始/归一化事件、session 日志、stderr
  workspace/                 # 任务 workspace + harness overlay
  runtime_home/              # 该变体独立的 DSH_HOME/CODEX_HOME/Claude home
  approvals.jsonl            # dsh 受控 answerer 审计
  .morphd-complete           # 幂等标记
```

| 文件 | 必需字段 |
|---|---|
| `meta.json` | `run_id`, `task_ref`, `domain`, `runtime`, `model`, `runtime_version`, `harness_hash`, `task_hash`, `workspace_sha256`, `status`, `started_at`, `finished_at`, `controls_hash`, `budget`, `security`, `approvals`, `replay`, `cost_usd`, `usage`, `delivered`, `achieved`, `bucket`, `reason` |
| `facts.json` | `achieved`, `reason`, `bucket`, `turns`, `usage`, `usage_present`, `cost_usd`, `delivered`, `convergence_turns`, `correction_messages`, `tool_error_loops`, `final_text` |
| `metrics.json` | `achieved`, `bucket`, `reason`, `delivered`, `convergence_turns`, `correction_messages`, `tool_error_loop`, `turns`, `cost_usd`, `usage_present` |
| `replay.json` | `runtime`, `task_ref`, `turns`, `injected[]`, `completion_index`, `convergence_turns`, `not_converged`, `replay_aborted`, `correction_messages` |
| `deliverables/summary.json` | `changed`, `n_changed`, `delivered`, `expected` |
| `deliverables/files.json` | `files{rel: {sha256,size,executable,text,binary}}`, `n_files` |
| `score.json` | `n_passed`, `n_criteria`, `all_pass`, `checks[]`, `frac`；无 checks 时为 `None`，不得写 0 |
| `approvals.jsonl` | `ts`, `tool`, `reason`, `call_id`, `command`, `decision`, `rule` |

- `status ∈ {running,done,failed,security-failed,interrupted}`；
- 幂等键：`run_id + harness_hash + task_hash + runtime + model + runtime_version`；文件锁保护；已完成不重复计费；
- 恢复从最后完成阶段继续；不重放已计费调用。

### C.3.3 指标定义与统计

| 指标 | 定义 | 缺失处理 |
|---|---|---|
| `achieved` | 运行时完成信号为真；per-host 映射见 C.3.7 | 未知 → `null`/`n/a`，不得填 0 |
| `delivered` | `expected_deliverables` 均存在且 workspace 相对基线有变化；无 expected 时任一变化 | 失败 run → `null` |
| `convergence_turns` | 完成时已注入的用户消息数；未完成 → `null` | 统计按 `m+1` 作收敛成本，原始值保留 `null` |
| `correction_messages` | 回放中 `corrective=true` 的注入消息数 | 失败 run → `null` |
| `tool_error_loop` | 同一工具 + 同一错误签名连续 ≥3 次 | 无工具事件 → false |
| `turns` | 运行时 step/turn 数 | 无 → 0 并标明不可用 |
| `cost_usd` | 价格表 × usage；usage 缺失用估算并标 `estimated` | 无价格 → 阻止运行 |
| `bucket` | `completed/error/blocked/max-tokens/aborted/interrupted/forked/other/unavailable` | 未知原因 → `other` + 告警 |

**聚合**：`achievement_rate`、`delivered_rate`、`convergence_mean`、`correction_mean`、`tool_error_loop_rate`、`turn_efficiency_mean`、`cost_usd_sum`、`buckets`。

**配对统计**：base/candidate 逐 task 对齐；只对有已知值的对计算 delta；bootstrap 95% CI 默认 2000 次重采样；二元指标可附 Cohen's h；缺失对不补 0。**禁止跨运行时绝对排名**。

### C.3.4 成本双闸与价格表

**估算公式**（保守，按最坏回放轮数）：

```
rollout_calls = 4 × k × Σ max(1, task.max_turns)
session_calls = 3 × k × task_count
evaluation_calls = 2 × Σ max(1, task.max_turns)
estimated_usd = rollout_calls × estimate_call_usd(runtime)
              + session_calls × estimate_proposer_usd(provider_or_legacy_channel)
```

消费级按用户 ProviderProfile 价格估算 proposer 成本；`opencode/claude_cli` 价格仅供企业/旧通道兼容。

**价格表**（YAML；`version: 1`）：

```yaml
version: 1
confirmed: false
currency: USD
updated: "2026-10-21"
runtimes:
  dsh:
    input_per_million: 0.28
    cached_input_per_million: 0.028
    cache_write_per_million: 0.28
    output_per_million: 0.42
    reasoning_per_million: 0.42
    per_call_usd: 0.0
    estimate: {input_tokens: 12000, output_tokens: 1500}
  codex: { ... }
  claude-code: { ... }
proposer:   # 企业/旧通道；消费级按 ProviderProfile 价格
  estimate: {input_tokens: 20000, output_tokens: 4000}
  channels:
    opencode: { ... }
    claude_cli: { ... }
unknown_usage_usd: 0.25
```

**默认参考价**（USD / 百万 tokens；发布前复核；`confirmed: false` 时为占位）：

| runtime | input | cached | cache-write | output | reasoning | per-call | est in/out |
|---|---:|---:|---:|---:|---:|---:|---|
| dsh | 0.28 | 0.028 | 0.28 | 0.42 | 0.42 | 0 | 12,000 / 1,500 |
| codex | 1.25 | 0.125 | 1.25 | 10.00 | 10.00 | 0 | 15,000 / 2,000 |
| claude-code | 3.00 | 0.30 | 3.75 | 15.00 | 15.00 | 0 | 15,000 / 2,000 |
| proposer est | — | — | — | — | — | — | 20,000 / 4,000 |
| unknown usage | — | — | — | — | — | — | $0.25/次 |

- `confirmed: false` 时拒绝真实运行；`--dry-run` 不受影响；
- usage 归一化：`input/cached/cache_write/output/reasoning/total_cost_usd`；缺失 usage 用 `unknown_usage_usd` 或单次估算，不按 0；
- 运行前 `reserve` 一次调用，运行后按 usage `charge`；预算 journal 落 `_budget/<namespace>.jsonl`；事件至少 `{at,event:"reserve|release|charge",kind,label,usd?,estimated?,pricing}`；达 USD/call 上限后在下一次调用前停止；
- 支持 per-runtime 或共享预算；`interrupted` 必须保留记录与 journal；重跑同一命令恢复已花费额度；
- 消费级新增月度/单会话/单任务三层预算；企业严格模式保留共享预算。

### C.3.5 评测、晋升与回滚

**消费级默认：建议 + 试用**：

- 候选生成后默认不写入；用户点击应用才写入；
- 自动应用仅在显式开启且候选通过安全扫描时；
- 自动应用进入试用：默认 3 次会话；每次会话后更新回归信号；任一硬回归（安全失败、产物缺失、连续工具错误、用户"不好用"）立即回滚；
- 试用期结束无回归且有改善 → 保留；否则回滚并记录；
- 所有应用前快照；撤销 ≤1 分钟；保留最近 10 份快照/项目。

**企业严格模式（可选）**：

- 严格模式要求任务库（C.3.1）与 train/test/holdout 划分；自动会话任务不自动视为评测集；
- 影子评测：base vs candidate 同任务；`test + holdout`；
- M1：n≥20；配对 `achieved` delta>0；产品/安全门禁通过；CI 含 0 只告警并强制人工复核；
- M2：n≥50；相对提升 ≥20%；CI 下界 >0；
- 任一 domain 回退 >5pp → 失败；`delivered` delta<0 → 失败；dsh 审批 allow-rate 漂移 >10pp 且两边 n≥10 → 失败；已知完成信号对 ≥80%；
- candidate hash、model、permissions hash、controls hash 必须与评测一致；
- 晋升需两个不同具名审批人（P2/P3）；快照目标与基线；写入后 dsh 用 `--dump-config` 归一化校验；失败自动恢复；
- 回滚先快照当前状态，再恢复指定快照；dsh 校验归一化 dump 与快照一致；
- 评测报告至少含：`report_contract`, `runtime`, `status`, `candidate_hash`, `controls_hash`, `permissions_hash`, `model`, `splits`, `n_tasks`, `base`, `candidate_metrics`, `deltas`, `domains`, `approvals`, `budget`, `rows`。

**dsh dump 归一化**：`!!js` 行转为带引号标量后 YAML 解析；按 `id` 排序；记录 `(id,name,config,disabled)` 的 canonical hash；不跨 home/机器逐字节比较。

### C.3.6 安全、脱敏与静态扫描

**导入/快照脱敏**：

- 删除/跳过：`.env*`、`.credentials*`、`credentials.json`、`auth.json`、`.netrc`、`.npmrc`、`.pypirc`、私钥文件、`*.pem/*.key/*.p12/*.pfx`、`.git-credentials`；目录 `.ssh/.aws/.gnupg/.kube/.docker/.password-store`；
- 去掉顶层泄漏路径：`rubrics/ expected/ reference/ solution/ criteria/ RUBRICS.json task.json criteria.json`；
- 文本脱敏：PEM 私钥、`sk-*`、`sk-ant-*`、AWS key、GitHub token、Bearer、password/api_key/token 赋值、Slack token；
- 脱敏在 workspace hash 之前完成；三宿主拿到同一份字节。

**候选 harness 扫描**：

- 只允许声明的 surface；拒绝 `sub_agents`（dsh v1）、hooks/plugins/settings/MCP、权限/沙箱；
- Python AST 拒绝网络/子进程/ctypes/动态 import/eval/exec/编译、模块级写文件/副作用。至少包括：
  - imports：`aiohttp`、`ctypes`、`ftplib`、`http`、`httpx`、`paramiko`、`pty`、`requests`、`socket`、`subprocess`、`telnetlib`、`urllib`、`websockets`；
  - calls：`eval`、`exec`、`compile`、`__import__`、`os.system`、`os.popen`、`os.exec*`、`os.spawn*`、`os.remove/unlink/rmdir`、`shutil.rmtree`、`importlib.import_module`、`socket.*`、`requests.*`、`httpx.*`、`urllib.*`、`http.*`；
  - 模块作用域写文件/执行副作用；顶层未知函数调用；
  - 引用 `danger-full-access`、`bypass-approvals`、`approval/policy`、`sandbox/mode`、`settings.json`、`hooks.json`、`cordis.patch.yml` 等受控面；
- 拒绝危险命令/路径穿越/符号链接逃逸；
- 密钥形状扫描；always-on 大小上限（dsh 65,536B；Codex/Claude 32,768B）；
- 候选不得读取凭据、`.env`、私钥；不得修改 workspace 外路径；
- 失败必须零写入/回滚。

**dsh answerer**：只允许 allowlist 工具；deny 命令模式（`rm -rf /`、`sudo`、`dd if=`、`git push`、`curl/wget/ssh/scp`、`/etc/`、`~/.ssh` 等）；默认拒绝网络；每次决策写 `approvals.jsonl`；线上 profile 不加载 answerer。

**沙箱**：消费级用宿主原生沙箱（dsh workspace-write+ask；Claude permission mode + allow/deny + project settings；Codex 原生 sandbox/approval，**不得默认 bypass**）；企业严格模式容器 + egress allowlist。Codex 无非 bypass 能力时标 beta/不支持，不降低安全标准。

### C.3.7 运行时适配矩阵

| 维度 | dsh | Claude Code | Codex |
|---|---|---|---|
| Surface | `AGENTS.md` 65,536B；`skills/<n>/SKILL.md`（kebab）；`scripts/*.py` | `CLAUDE.md` 32,768B；`.claude/skills/<n>/SKILL.md`；`sub_agents/<n>/AGENT.md` → `.claude/agents/<n>.md`；`scripts` | `AGENTS.md` 32,768B 硬上限/8,000B surface；`.agents/skills`；`scripts`；`sub_agents/<n>/AGENT.md`（CLI 发现规则待真机复核）；`.codex` 为 hooks 占位（v1 关闭） |
| 入口 | `dsh --profile <id> --json [--session-id] -- "<Uj>"` | `claude -p --output-format stream-json --verbose ...` | `codex exec ... --json -C <ws> --add-dir <ws>` |
| 续跑 | `--session-id` | 首轮 `--session-id <uuid>`，后续 `--resume` | `exec resume`/`resume` 能力探测；不可用则单轮 |
| 完成 | `turn/end.reason.kind` | `result.subtype` + `is_error` + exit code | `turn.completed` / `turn.failed` + exit code |
| usage | `assistant/message.data.usage` | `result.usage` + `total_cost_usd` | `turn.completed.usage` |
| 工具事件 | `tool/call` + `tool/result` | `tool_use` + `tool_result` | `command_execution` item |
| 会话日志 | `$DSH_HOME/sessions/.../session.vN.jsonl(.zstd)` | `--output-format stream-json` 事件流 | `--json` item 流；`~/.codex/sessions` 备用 |
| 未知事件 | 未知 `turn/end` → `other`/`n/a` | 未知顶层事件 → fail closed | 未知 item → 记录并降级 |
| 沙箱 | workspace-write + ask | acceptEdits + allow/deny + project settings | 原生 sandbox/approval；不得 bypass |

**已知事件词汇**：

- dsh：`session`、`user/message`、`assistant/message`、`tool/call`、`tool/result`、`turn/end`、`approval/decided`、`step/end`；
- Claude Code：`system`、`assistant`、`user`、`result`、`error`、`stream_event`、`rate_limit_event`、`tool_progress`、`auth_status`、`control_request`、`control_response`；
- Codex：`turn.completed`、`turn.failed`、`error`、`item`（至少 `command_execution`、`agent_message`）；按 `item.id` 去重，后状态覆盖、保留首次位置；
- 未知事件不得静默当成空轨迹；Claude 直接 fail closed，dsh/Codex 记录并降级为 `other`/`n/a`。

**宿主发现身份标记**：

- dsh：`dsh --version` 可读；包名 `@deepseek-ai/dsh`；`DSH_HOME/profiles` 结构；不得仅凭 `~/.dsh` 目录名判定；
- Claude Code：`claude --version` 含 Claude Code；`~/.claude` 或 `%USERPROFILE%\.claude` 存在；配置文件可写；
- Codex：`codex --version`；`~/.codex`/`%USERPROFILE%\.codex` 存在；`CODEX_HOME` 可写；
- 版本不在兼容矩阵 → 只展示不写入；多版本由用户选择。

**轨迹统一语法**：`[USER]`、`[ASSISTANT]`、`[ACTION]`、`[OBSERVATION]`、`[OBSERVATION ERROR]`、`[HARNESS]`、`[ERROR]`；`obs_trunc` 默认 50,000、最小 10,000；`args_trunc` 默认 400；截断必须显式标注。

**Preflight 必须验证**：

- dsh：版本 pin、Node 范围、`DSH_HOME` 非默认/非第三方目录、凭据只经 env、profile 同时含 base+headless bundle、`--dump-config` 可运行；
- Claude Code：`--print`、`--output-format stream-json`、`--permission-mode`、`--allowedTools`、`--disallowedTools`、`--setting-sources`、`--session-id`、`--resume`、`--strict-mcp-config` 可用；
- Codex：`exec --json`、非 bypass 沙箱/approval 参数可用；`resume`/`exec resume` 能力探测；
- 任一失败：零模型调用、零写入、给出修复动作。

### C.3.8 脚本化回放

1. 注入 U1；读取运行时 session id；
2. 未完成且 j≤m → 注入 Uj；dsh 用 `--session-id`，Claude 用 `--resume`，Codex 用检测到的 resume；
3. 完成信号 / 消息耗尽 / m 上限 → 停止；
4. `completion_index` = 完成时注入数；`correction_messages` = 注入中 corrective 数；
5. 运行时无法续跑 → 单轮并记 `convergence_turns=null`；不得伪造多轮；
6. `replay.json` 记录每步 prompt hash、session id、usage、cost、estimated 标志。

### C.3.9 Harness² 集成与 BYOK Proposer

**Adapter / Substrate 接入**：

- 每个 host 实现 `BenchmarkAdapter`：`tasks(split)`, `domain_of(task_id)`, `task_prompt(task_id)`, `task_files(task_id)`；`execute(task_id, harness_dir, run_id, timeout)`（幂等）；`delivered(run_dir)`, `trajectory(run_dir, obs_trunc)`, `deliverable_files(run_dir)`, `deliverable_text(run_dir)`；`base_harness()`, `validate_tree(tree)`, `score(run_dir, task_id)`；`spec` + `substrate` 属性。
- 每个 host 实现 `Substrate`：`name`, `surface()`, `materialise(tree_dir, spec, ctx)`, `execute(...)`, `read_trajectory(...)`, `preflight()`。
- 使用上游 `harness2.core.schedule.run_sweep`；参数至少 `k`, `adapter`, `prop`, `runs_root`, `library_root`, `split`, `modes`, `seed`, `tag`, `domain_parallel`, `pool_policy="finals"`。
- `BenchSpec` 至少：`name`、`runs_root`、`install_mode`、`prompts`、`channels`、`domain_word`、`leak_globs`、`allow_subagents`、`reserved_scripts`、`proposer_deliverables`、`state_deliverable`、`obs_trunc`；`leak_globs` 必须覆盖判据/答案路径；`obs_trunc >= 10000`；
- `channels` 用上游合法占位 `ChannelSpec`（如 `claude_cli`）满足枚举校验；实际 BYOK Proposer 作为 `prop` 传给 `run_sweep`，不修改上游枚举；
- `install_mode`：dsh/Claude 用合法占位 `workspace_agents_md`；Codex 必须 `codex_root`；真实落点由 substrate 决定。
- `BenchPrompts` 至少：`work`、`domain_word`、`inv_levers`（指令/工具指导/技能/脚本）、`dom_levers`（领域约定/验证/失败恢复）、`yardstick`（产物存在、正常终止、无需纠正）、`deliverable_word`、`domain_guidance`、`selection_checks`（拒绝"少动手变快"）、`selection_lead`、`selection_conformance`、`prompt_pack="adapt"`。

**BYOK Proposer 协议**：

- 与上游 `Proposer.call(mission, context_dir, label, system=..., timeout=..., max_attempts=..., harvest=...)` 相同调用形状，返回 `{text, ok, cost_usd, attempts, cached, workspace}`；
- 每次调用创建临时 context workspace，复制 `context_dir`；模型只能通过受控工具/补丁修改该临时树；
- 两种模式（UI 连接测试判定）：
  1. **工具模式**（优先）：provider 支持 function calling；工具仅 `list_dir/read_file/write_file/apply_patch`，根目录锁定临时 workspace；禁止网络/子进程；
  2. **补丁模式**（兜底）：单次 completion 返回 JSON：
     ```json
     {"files":[{"path":"AGENTS.md","content":"..."}],"summary":"...","notes":"..."}
     ```
     只允许完整文件内容，不支持二进制/超大文件；校验 surface/大小/密钥后写入临时树；
- `harvest` 必须把编辑后的树复制回来；无改变或安全校验失败 → `ok=false`，不得把空回复当成功；
- 重试/超时/并发/成本/缓存键（mission+system+context hash+model+provider）与上游语义一致；缓存命中 `cached=true`，不重复计费；
- `GuardedProposer` 包装 BYOK Proposer，`reserve`/`charge`/`release` 与现有预算一致；
- 模型不支持工具/JSON/足够上下文 → UI 标"不适合递归"，不回退到静默聊天；
- `judge` 可选；默认确定性 checks，不依赖 LLM 判分；
- **工具模式最小工具集**（根目录锁定临时 workspace）：
  - `list_dir({path})` → `{entries[]}`（最大 2,000）；
  - `read_file({path, max_bytes?})` → `{content}`（默认 200KB；拒绝二进制/敏感文件）；
  - `write_file({path, content})` → `{ok}`（最多 10 文件/1MB；原子替换）；
  - `apply_patch({path, patch})` → `{ok}`（unified diff；仅临时树；上下文不匹配整批失败回滚）；
  - 所有 path 必须相对；拒绝 `..`、绝对路径、symlink、workspace 外路径；
- **补丁模式校验**：`files` 必须是数组；每项 `{path, content}`；拒绝二进制/超大内容；写入前 surface/大小/密钥扫描；失败整批拒绝，不部分应用；
- **上下文策略**：`obs_trunc` 截断轨迹；附文件清单；超上下文按相关文件选择/裁剪；仍超限 fail closed，不静默截断判据（判据本不进入上下文）；
- **工具循环上限**：默认最多 8 轮；超时/超轮次/无有效编辑 → fail closed，记录原因，不产生候选；
- **Provider client**：直接 HTTPS 调用用户端点；OpenAI-compatible/Anthropic/Gemini；超时、429/5xx 退避重试、4xx 不重试；提取 usage/cost；Key 只从 Keychain 读取，不写日志；
- 递归提案上下文仍由 Harness² prompts 生成；BYOK Proposer 只替换"执行提案会话"的模型通道，不改变 Propose–Probe–Compose 语义。

### C.3.10 经验库、报告与诊断

- **经验库**：按 `host + domain` 隔离；条目记录采纳的 harness、证据、runtime/fingerprint/run_id；上游 library 负责索引/检索；
- **过期**：`controls_hash`/runtime 版本指纹变化时旧条目录入 `_stale/`，不自动删除；UI 可显示"上次学习"；
- **不共享**：不同 host/项目/设备不共享条目；禁止把 A 项目候选注入 B 项目；
- **报告/判分**：引擎保留 `judge/report/parity/online` 作为诊断与企业功能；消费级不要求全部 UI 化，但数据必须可导出；
- **隐私**：条目不得含判据原文、API Key、用户会话原文；只保留脱敏证据/摘要；
- **清理**：用户可删除项目/全部经验；不可恢复；保留期限遵循 Settings。

## C.4 消费层契约

### C.4.1 HostAdapter 接口

宿主桥实现统一接口（TypeScript 伪代码；字段名可调整，语义不可变；现有实现为 Python 等价接口）：

```ts
type HostKind = "dsh" | "claude-code" | "codex";
type SessionEndReason =
  | "completed" | "error" | "blocked" | "max-tokens"
  | "aborted" | "interrupted" | "forked" | "unknown";

interface HostCandidate {
  kind: HostKind;
  version: string;
  executable: string;
  installDir: string;
  configDir: string;
  identity: "dsh" | "claude-code" | "codex";
  compatible: boolean;
  reason?: string;
}

interface InstallRecord {
  id: string;
  host: HostKind;
  version: string;
  executable: string;
  installDir: string;
  configDir: string;
  adapterVersion: string;
  backups: { path: string; backupPath: string; sha256: string }[];
  status: "adapted" | "beta" | "failed" | "unsupported";
  installedAt: string;
}

interface AdaptOptions {
  manualInstallDir?: string;
  manualConfigDir?: string;
  projectRoot?: string;
  beta?: boolean;
}

interface SessionContext {
  sessionId: string;
  host: HostKind;
  projectRoot: string;
  workspace: string;
  eventsPath: string;
  startedAt: string;
  endedAt: string;
  endReason: SessionEndReason;
  userTurns: { text: string; corrective: boolean }[];
  approvals?: { allowed: number; rejected: number };
}

interface HostAdapter {
  readonly kind: HostKind;
  detect(): Promise<HostCandidate[]>;
  validate(candidate: HostCandidate): Promise<{ ok: boolean; reason?: string }>;
  adapt(candidate: HostCandidate, opts: AdaptOptions): Promise<InstallRecord>;
  uninstall(record: InstallRecord): Promise<void>;
  onSessionEnd(cb: (session: SessionContext) => void): () => void;
  readSession(sessionId: string): Promise<SessionContext>;
  snapshot(projectRoot: string, reason: string): Promise<SnapshotRecord>;
  applyCandidate(candidate: CandidateRecord): Promise<void>;
  revertCandidate(candidate: CandidateRecord): Promise<void>;
  openUi(): Promise<void>;
  focusHost(): Promise<void>;   // 不支持时可 no-op
}
```

**会话结束事件**：

- 每个 adapter 必须**恰好一次**发出会话结束；重复调用幂等；
- dsh：会话关闭为主信号；无显式事件用末次 `turn/end` + 空闲/宿主退出兜底；
- Claude Code：`SessionEnd` hook 为主；无 hook 时包装器进程退出；
- Codex：会话结束/进程退出；`exec` 一次即一任务；
- 兜底必须保守；无法可靠判定时延迟到下次启动，不得把会话中间当结束；
- 宿主在分析完成前退出：任务写检查点并暂停，下次启动恢复；
- 消费级任务构造只依赖 `SessionContext`；dsh zstd 解析是 adapter 内部细节；没有 workspace/user_turns 的会话标 unsupported/no-op。

**适配规则**：

1. 识别身份标记，不只凭目录名；
2. 版本不在兼容矩阵 → 零写入；
3. 备份配置/插件目录；
4. 写入插件/hook/包装器；
5. 无模型 dry-run 探针（加载/版本/UI）；
6. 失败回滚；成功写 InstallRecord；
7. 不自动安装/升级宿主；不修改宿主权限与用户数据；
8. 手动文件夹支持安装目录/可执行文件、配置目录、可选项目目录；错误目录零写入；
9. 宿主运行中：提示关闭或重启后生效；不得热改正在使用的 profile。

**各宿主适配落点**：

| 宿主 | 写入内容 | 备份 | 禁忌 |
|---|---|---|---|
| dsh | 用户选择目标 profile（默认当前活跃）；profile `package.json`（base+headless bundle）+ `cordis.patch.yml` 插入 morphd 插件；skills/模板按 profile 安装 | 整个目标 profile 目录 | 不写 `.credentials.yaml`；不写身份未确认的 `~/.dsh`；只改身份验证通过且用户确认的 profile |
| Claude Code | `SessionEnd` hook（`morphd host event`）或包装器；必要时 helper 到项目/用户配置 | `.claude/settings*.json`、hook 目录 | 不用用户级 settings 作执行来源；不改权限 |
| Codex | 包装器/别名（`morphd host codex -- ...`）或可用 hook；记录 CODEX_HOME | wrapper/alias/config | 不用 `--dangerously-bypass-*` 作消费级默认；不改用户全局配置 |

原生 hook/插件不可用时：包装器由安装器注册；用户直接启动未包装宿主时，UI 明确显示"未连接，自动触发不可用"，不得伪造。

### C.4.2 本地数据结构

所有文件 UTF-8 JSON；原子写；顶层 `version`；未知字段忽略但保留；迁移幂等。数据目录权限 `0700`、文件 `0600`；默认仅当前用户可读。数据根默认 `%USERPROFILE%\.morphd`，`MORPHD_HOME` 可覆盖（便携模式可指向 exe 同目录）。

**Settings**（`config.json`）：

```json
{
  "version": 1,
  "enabled": true,
  "trust_level": "advisor",
  "change_appetite": "conservative",
  "auto_apply": false,
  "auto_apply_window": "any",
  "auto_rollback": true,
  "trial_sessions": 3,
  "undo_days": 7,
  "budget": {"monthly_usd": 5, "per_session_usd": 0.5, "per_job_usd": 1.0, "alert_ratio": 0.8},
  "cadence": {
    "focus_mode": true,
    "quiet_hours": ["22:00", "08:00"],
    "weekly_cap": 2,
    "digest": "weekly",
    "system_notifications": false,
    "start_minimized": false,
    "suggestion_badge": false
  },
  "privacy": {
    "telemetry": false,
    "retention_days": 30,
    "excluded_globs": [],
    "local_only": false
  },
  "ui": {
    "theme": "system",
    "language": "system",
    "font_size": "medium",
    "contrast": "normal",
    "reduced_motion": "system",
    "style": "concise",
    "beginner": true
  },
  "models": {
    "preset": "balanced",
    "proposer": "provider/model",
    "composer": "provider/model",
    "judge": null,
    "fallbacks": []
  }
}
```

**ProjectSettings**（`projects/<id>.json`；项目级覆盖全局，预算只能收紧）：

```json
{
  "version": 1,
  "id": "proj_01",
  "root": "/path/to/project",
  "enabled": true,
  "sensitive": false,
  "local_only": false,
  "domain": "general",
  "excluded_globs": ["secrets/**", "customer-data/**"],
  "retention_days": 30,
  "budget": {"monthly_usd": 5, "per_session_usd": 0.5, "per_job_usd": 1.0},
  "cadence": {"weekly_cap": 2, "quiet_hours": ["22:00", "08:00"]},
  "trust_level": "advisor",
  "change_appetite": "conservative"
}
```

**ProviderProfile**（`providers.json`；禁止明文 key）：

```json
{
  "version": 1,
  "providers": [
    {
      "id": "p_01",
      "label": "OpenAI-compatible",
      "protocol": "openai-compatible",
      "base_url": "https://api.example.com/v1",
      "model": "example-model",
      "key_ref": "keychain:morphd:provider:p_01",
      "context_window": 128000,
      "max_output": 8192,
      "supports_tools": true,
      "supports_json": true,
      "price": {
        "input_per_million": 0,
        "cached_input_per_million": 0,
        "cache_write_per_million": 0,
        "output_per_million": 0,
        "reasoning_per_million": 0,
        "per_call_usd": 0
      },
      "data_policy": "summary shown to user at consent time"
    }
  ]
}
```

**SessionRecord**（`sessions/<id>.json`）：

```json
{
  "version": 1,
  "id": "s_01",
  "host": "dsh",
  "project_id": "proj_01",
  "project": "/path/to/project",
  "workspace": "/path/to/run/workspace",
  "started_at": "...",
  "ended_at": "...",
  "end_reason": "completed",
  "signals": {"achieved": true, "delivered": true, "corrections": 2, "tool_loops": 0},
  "status": "analyzed",
  "job_id": "j_01",
  "redaction": {"removed_files": 0, "redacted_fields": []}
}
```

**Job**（`jobs/<id>.json`）：

```json
{
  "version": 1,
  "id": "j_01",
  "session_id": "s_01",
  "host": "dsh",
  "project_id": "proj_01",
  "project": "/path/to/project",
  "state": "running",
  "created_at": "...",
  "updated_at": "...",
  "attempts": 0,
  "budget": {"usd": 0.5, "calls": 12},
  "model": {"proposer": "provider/model", "composer": "provider/model"},
  "candidate_id": null,
  "checkpoint": {"stage": "propose", "usage": {}, "cost_usd": 0},
  "error": null
}
```

`state ∈ queued/triaging/noop/running/needs_apply/applied/trial/kept/reverted/failed/canceled/paused`。

**Candidate**（`candidates/<id>.json`）：

```json
{
  "version": 1,
  "id": "c_01",
  "job_id": "j_01",
  "host": "dsh",
  "project_id": "proj_01",
  "project": "/path/to/project",
  "base_hash": "...",
  "candidate_hash": "...",
  "files_changed": ["AGENTS.md", "scripts/verify.py"],
  "diff_path": "diffs/c_01.diff",
  "summary": "Add a build verification step and name the script.",
  "expected_effect": "fewer repeated build failures",
  "cost_usd": 0.12,
  "safety": {"ok": true, "checks": ["surface", "secrets", "no-permission-change"]},
  "state": "needs_apply",
  "applied_at": null,
  "reverted_at": null,
  "trial": {"n": 0, "baseline": {}, "observed": []}
}
```

**Snapshot**（`snapshots/<id>/manifest.json`）：`id`, `host`, `project_id`, `project`, `created_at`, `reason`, `entries[{path,kind,backup_path,sha256}]`, `base_hash`。

**InstallRecord**（`install.json`）：`version`, `app_version`, `platform`, `hosts[InstallRecord]`, `npm_package`, `installed_at`, `uninstall_token`。

**遥测（可选）**：`event`, `ts`, `app_version`, `host`, `properties`（仅聚合/错误类型，无内容/路径/Key）；默认关。事件名至少：`install_succeeded`、`install_failed`、`host_adapted`、`session_ended`、`job_noop`、`suggestion_shown`、`suggestion_applied`、`suggestion_reverted`、`budget_blocked`、`error`。

**导出格式**：JSON bundle `{version, settings, providers(key_ref only), projects, sessions, jobs, candidates, snapshots_manifest}`；默认不含 snapshot 原始文件与明文 Key；导入按 schema 校验、迁移、冲突确认。

### C.4.3 本地 API 契约

**认证**：宿主启动时生成 256-bit 随机 token；bootstrap token 只放 URL fragment（不放 query/log）；UI 首次加载 `POST /api/auth/exchange` 换 `HttpOnly; SameSite=Strict` 会话 cookie 与 CSRF token；所有写请求要求 `X-Morphd-CSRF`；只绑定 `127.0.0.1/::1`；Host/Origin 检查；禁用 CORS；无远程模式；页面 CSP 禁外部脚本/连接。

**错误包络**：

```json
{"error":{"code":"PROVIDER_AUTH_FAILED","message":"...","action":"更新 Key","details":{}}}
```

`code` 稳定；`message` 可展示；`action` 可操作建议；`details` 默认脱敏。稳定错误码至少：`AUTH_REQUIRED`、`CSRF_INVALID`、`PROVIDER_AUTH_FAILED`、`PROVIDER_RATE_LIMITED`、`BUDGET_EXCEEDED`、`HOST_NOT_FOUND`、`HOST_UNSUPPORTED`、`ADAPT_FAILED`、`JOB_CANCELED`、`CANDIDATE_STALE`、`CANDIDATE_UNSAFE`、`APPLY_CONFLICT`、`EGRESS_BLOCKED`、`VAULT_LOCKED`、`PROVIDER_UNAVAILABLE`。HTTP 状态 200/400/401/403/404/409/422/423/429/500/502（修订 2 扩充）。其中 `423 = VAULT_LOCKED`（保险库被口令锁定，解锁后重试）、`502 = PROVIDER_UNAVAILABLE`（服务商在退避重试后仍不可用）；`EGRESS_BLOCKED` 由企业容器强制路径与消费级“仅本地模型”开关（无可用本地模型时）共同产生。详见 ADR-0014。

| 方法 | 路径 | 请求 | 响应 |
|---|---|---|---|
| POST | `/api/auth/exchange` | `{bootstrap_token}` | `{csrf_token}` + Set-Cookie |
| GET | `/api/status` | — | `{version, hosts, learning, paused, incognito, budget, tray}` |
| GET/PUT | `/api/settings` | Settings | Settings |
| GET/POST/DELETE | `/api/providers` | ProviderProfile | `ProviderProfile[]` / `{id}` |
| POST | `/api/providers/{id}/test` | `{temporary_key?}` | `{ok, steps[], latency_ms, estimated_cost_usd}` |
| GET | `/api/hosts` | — | `HostCandidate[]` |
| POST | `/api/hosts/discover` | — | `HostCandidate[]` |
| POST | `/api/hosts/adapt` | `{candidate, manual_dir?}` | `InstallRecord` |
| POST | `/api/hosts/uninstall` | `{host}` | `{ok}` |
| POST | `/api/hosts/pick-folder` | `{kind:"install/config/project"}` | `{path}`（系统原生对话框） |
| GET | `/api/sessions` | `?project&limit` | `SessionRecord[]` |
| GET | `/api/jobs` | `?state` | `Job[]` |
| POST | `/api/jobs/{id}/cancel` | — | `Job` |
| GET | `/api/candidates` | `?state` | `Candidate[]` |
| POST | `/api/candidates/{id}/apply` | `{confirm:true}` | `Candidate` |
| POST | `/api/candidates/{id}/revert` | `{confirm:true}` | `Candidate` |
| POST | `/api/candidates/{id}/feedback` | `{reason, note?}` | `{ok}` |
| GET | `/api/budget` | `?project` | `{monthly, session, job, spent, remaining}` |
| POST | `/api/learning/pause` | `{until}` | Settings |
| POST | `/api/sessions/incognito` | `{active, session_id?}` | `{active}` |
| POST | `/api/privacy/preview` | `{session_id}` | `{payload, redactions}` |
| POST | `/api/privacy/delete` | `{scope:"session/project/all"}` | `{ok}` |
| GET | `/api/diagnostics` | — | `{versions:{app, api, config, hosts:"<kind> <version>" 摘要, hosts_detail:{kind:version}}, checks[], logs_tail}`（v0.6 修订 2：`hosts` 为可渲染摘要字符串，结构化映射在 `hosts_detail`；不含数据目录绝对路径） |
| GET | `/api/projects` | — | `ProjectSettings[]` |
| GET/PUT | `/api/projects/{id}` | project settings | project settings |

- **版本注入约定（修订 2）**：对象响应带信封 `version`（缺省时由 API 注入 `api_version`）；**集合响应**
  （`ProviderProfile[]`/`HostCandidate[]`/`SessionRecord[]`/`Job[]`/`Candidate[]`/`ProjectSettings[]`
  等）保持原生数组并由**每条记录带 `version`**，不因信封版本而改为包裹结构（UI 按数组消费）。落盘文件
  各自带 `version`（C.4.2）。见 ADR-0014。
- **幂等（修订 2）**：`Idempotency-Key` 头**可选且当前不以重放存储实现**；危险写（apply/revert/adapt/
  uninstall/delete 等）的重复请求由**状态机**在非法迁移处返回 409（`INVALID_STATE`/`APPLY_CONFLICT`/
  `CANDIDATE_STALE`/`HOST_RUNNING`）而非重放首次结果，调用方据此改为重新读取状态。API 不得暴露 Key；
- 原生文件夹选择由本地进程打开系统对话框返回路径（IPC 见 C.4.6 `pickFolder`）；浏览器不能直接读文件系统；
- 任务/候选写操作必须校验状态机，拒绝非法迁移。

### C.4.4 任务、试用与自动回滚算法

**Triage（零模型调用）**：

- `noop`：`achieved=true`、`correction_messages=0`、`tool_error_loops=0`、无用户负反馈，且（有 expected 时 `delivered=true`，或无 expected 时无异常）；默认不从顺利会话提案；
- `signal`：`achieved=false/null`；纠正 ≥1；工具错误循环 ≥1；expected 缺失；用户点击"立即分析"；企业严格模式；
- 暂停/休假/隐身期间不分析；隐身在记录前拦截。

**分析**：

1. 用会话构造 `task_contract`（脱敏 workspace + U1..Um + 可选 criteria/expected）；无判据时 `checks=[]`、`expected_deliverables=[]`、`score=None`，产物用"任一变化"；**不得自动编造判据**；无 workspace 的会话标 unsupported/no-op；
2. `task_ref` 由 `host + project + session_id` 稳定哈希；`domain` 取项目设置或 `general`；项目识别失败用单例项目并允许手动命名；
3. 预算预检（单会话/单任务/月度）；
4. Harness² Propose–Probe–Compose；默认 k=1、parallel；base 为当前项目 harness；
5. 提案上下文不得含 criteria/hidden terms；候选只允许声明 surface；
6. 安全扫描 + 成本核算；生成 Candidate、自然语言说明、diff；
7. 默认 `needs_apply`；自动应用开启且通过信任/幅度/时间窗时进入 `applied`。

**试用基线**：

- 基线 = 同 host + 项目 + domain 最近 5 次非隐身、非暂停会话的中位数（不足 5 次用已有样本并标注）；
- 指标：achieved、delivered、corrections、tool_loops、turns、user_feedback；
- 严格模式用 `test+holdout` 配对评测替代在线基线；
- 没有任何基线时默认不自动应用；用户强制开启时只执行硬回滚（安全/产物/用户反馈），不做相对改善判断。

**自动回滚（硬条件，任一命中立即回滚）**：

1. 候选导致安全失败、权限/hook/settings 变更、密钥泄漏；
2. 有 expected 的会话 `delivered=false`；
3. 连续 2 次会话 corrections 比基线中位数高 ≥1；
4. 连续 2 次会话 tool_loops 比基线高；
5. 用户点击"不好用/还原"；
6. 宿主崩溃可归因于候选（同一候选下重复出现）；
7. 超出撤销窗口仍未获得足够 trial 数据。

**保留条件**：无硬回滚，且至少一个信号改善、其他不恶化；否则回滚到 base，候选保留在历史供参考。

- Trial 默认 3 次非隐身会话（1–10）；撤销窗口默认 7 天；
- 手动应用同样生成快照；自动回滚默认开，可关（仍可手动撤销）；
- Auto-apply 时间窗：默认任意；可选"仅非工作时段"或自定义；窗口外排队，超 7 天过期；
- Candidate 在 base hash 变化后自动过期，不允许应用到新基线；
- 应用前比较目标 pre-image/hash；用户手工改动不一致 → `APPLY_CONFLICT`，不覆盖；写入用文件锁；
- 所有应用/回滚记录审计；保留最近 10 份快照/项目。

**Job 运行规则**：

- 默认并发 1；队列按 `session_end_at` 排序；
- 每阶段写 checkpoint；宿主退出 → `paused`；下次启动恢复；
- 已完成模型调用写账本，恢复不重放、不重复计费；**修订 2 注**：消费级以“提案轮次日志
  （round-journal）恢复”满足此要求——每一轮真实模型调用完成后持久化，重启后从日志边界续跑，
  仅未完成的轮次会重发（引擎路径的逐轮 rollout checkpoint 仍按 ADR-0005 记录为 deferred/partial）；
- 取消保留已产生证据；不得把取消当失败样本；
- 分析失败最多重试 1 次（非模型错误），仍失败记录并展示可操作错误。

### C.4.5 安装器与安装清单

**算法**：

1. 检查 Node/平台（NPM）或 Electron 运行时；检查安装权限（每用户，无管理员）；
2. 扫描宿主（C.3.7 身份标记）；展示候选；
3. 用户确认或手动指定文件夹；
4. 校验版本/目录/可写性；
5. 备份目标配置/插件目录；
6. 注册插件/hook/包装器；
7. 无模型 dry-run；
8. 成功写 InstallRecord；失败回滚并删除半安装文件；
9. 启动临时 UI 完成引导；退出安装器。

**InstallRecord**：

```json
{
  "version": 1,
  "app_version": "0.6.0",
  "platform": "win32-x64",
  "npm_package": "@harness2-morphd/cli@0.6.0",
  "installed_at": "...",
  "uninstall_token": "...",
  "hosts": [
    {
      "id": "i_01",
      "host": "dsh",
      "version": "0.2.1-rc.2",
      "executable": "...",
      "install_dir": "...",
      "config_dir": "...",
      "adapter_version": "0.6.0",
      "backups": [{"path": "...", "backup_path": "...", "sha256": "..."}],
      "status": "adapted"
    }
  ]
}
```

- `uninstall` 按 InstallRecord 逆序恢复；不删用户数据除非确认；
- 不自动安装/升级宿主；不请求管理员权限；不用 `curl | sh`/任意 postinstall；
- npx 不留全局包；全局安装可升级/卸载；便携 exe 免安装、数据目录可指定、删除即卸载（宿主注册仍按清单恢复）；NSIS 可选、每用户安装；
- 平台二进制校验和/签名；失败零残留。

### C.4.6 Tray / Electron IPC 契约

**Preload 白名单**（仅暴露这些；不得暴露 Node/任意 fs/network）：

```ts
window.morphd = {
  getStatus(): Promise<Status>;
  showWindow(): Promise<void>;
  openSettings(): Promise<void>;
  pause(until: string): Promise<void>;
  setIncognito(active: boolean): Promise<void>;
  applyCandidate(id: string): Promise<void>;
  revertCandidate(id: string): Promise<void>;
  quitShell(): Promise<void>;
  // 修订 2：原生文件夹选择器（C.4.3 POST /api/hosts/pick-folder / PRD §4.4 手动目录所需）。
  // 仅打开系统对话框并返回路径；主进程校验 sender 与 kind ∈ {install, config, project}。
  pickFolder(kind: "install" | "config" | "project"): Promise<string | null>;
}
```

- IPC channel 名固定（`morphd:status`、`morphd:show`、`morphd:pause`、`morphd:pick-folder` 等）；
  主进程校验 sender、参数 schema（含 `kind` 枚举）、状态机；除上列白名单外不得暴露任何方法；
- renderer 不接触 Keychain；Key 只在主进程/本地引擎；
- 只加载本地 UI；禁止导航远程 URL；外链只允许文档白名单并经系统浏览器打开；
- `contextIsolation: true`、`nodeIntegration: false`、`sandbox: true`、严格 CSP；
- **宿主是生命周期 owner**：宿主插件暴露带 per-run token 的本地 IPC（Windows named pipe）；Electron/tray helper 连接该 IPC；Electron 可由插件作为子进程启动，也可由用户双击后附着已运行宿主；
- 单实例锁；宿主退出时关闭子进程/通知附着实例退出；Electron/tray helper 检测 IPC 断开并在 5 秒内退出，避免孤儿；NPM Web UI 用 loopback HTTP，tray helper 用同一本地 IPC；
- Tray 由 Electron 主进程管理；NPM helper 通过本地 API/IPC 实现同等菜单；
- 关闭窗口默认隐藏到托盘；`quitShell` 仅关桌面壳不杀宿主；"停止学习并退出"二次确认并停止插件/引擎；
- 托盘菜单、状态、徽标、平台降级按 PRD §4.5/FR-C17；无自启、无独立后台。

## C.5 构建、测试与发布

**CI 必跑阶段**：

| 阶段 | 内容 | 失败即阻断 |
|---|---|---|
| 引擎 | ruff、pytest、vendor 校验、契约 schema | 是 |
| 消费层 | TypeScript 类型检查、lint、Vitest、数据 schema 校验 | 是 |
| 宿主契约 | dsh/Claude/Codex 假 CLI 的发现/适配/会话结束/回放；BYOK mock provider 工具/补丁模式 | 是 |
| E2E | 安装→引导→会话结束→分析→建议→应用→撤销；100 次触发；零残留 | 是 |
| 安装器 | NPM/便携 exe 在 Windows 10/11 x64；失败注入/回滚/卸载 | 是 |
| Electron | Playwright、preload/IPC 安全、托盘、单实例、宿主退出 | 是 |
| 视觉 | 三色/圆角 lint、axe、100%/125%/150% 截图回归 | 是 |
| 打包 | 平台二进制/npm pack/便携 exe（可选 NSIS）、签名/校验和/SBOM/provenance | 是 |
| 真实 CLI | 可选 nightly smoke（不阻断默认 CI；须用户批准，见 CLAUDE.md 安全规则） | 否 |

**测试矩阵**：

- Python 3.12/3.13；Node 20/22/24；Windows 10/11 x64；
- 宿主：dsh 全功能（原生插件 beta）；Claude/Codex beta；不支持版本允许拒绝但不崩溃；
- 假 CLI 覆盖：单轮/多轮/超时/错误/未知事件/无 session log/预算中断/密钥泄漏/恶意候选/工具循环；
- 视觉：浅/深色、100%/125%/150%、键盘/屏幕阅读器、对比度；
- 宿主发现测试必须清空 PATH、stub winreg、使用临时目录与 `tests/fakes/` 假宿主（CLAUDE.md 安全规则）。

**发布物**：

- npm：`@harness2-morphd/cli`、`@harness2-morphd/tray`、`@harness2-morphd/win32-x64`；provenance、2FA、锁定依赖；
- Electron：Windows **portable `.exe`（必交付）**；NSIS 安装版可选；当前未签名；
- Windows 引擎与平台包；SHA256；Authenticode/SBOM 待补；
- 发布说明：支持矩阵、已知限制、迁移/回滚说明。

## C.6 Definition of Done

一个版本只有同时满足以下条件才可称为"完成"：

1. **产品要求**：R1–R9 全部通过；FR-C1–C18 验收项全部有证据；对应阶段退出条件满足。
2. **引擎**：任务契约/校验、运行目录、指标、预算、安全扫描、评测/晋升/回滚均有自动化测试；假 CLI 端到端通过；真实 CLI 已知缺口显式标 `n/a` 或 beta。
3. **宿主**：dsh 全功能（原生插件可 beta）；Claude/Codex 至少按 beta 交付；发现/适配/手动文件夹/卸载可逆；会话结束不重不漏。
4. **UI**：所有设置 UI 可完成；模型/BYOK/预算/隐私/历史/诊断可用；专注/静默/休假/隐身/反馈闭环可用；键盘/屏幕阅读器/中英双语通过。
5. **视觉**：三色、无直角、4/6/8/10px 圆角、对比度 AA、状态不只靠颜色、100%/125%/150% 视觉回归全部通过。
6. **安装**：NPM 与便携 exe 均可安装；无 Python/编译/管理员；校验和（签名待补须披露）；失败回滚；卸载零残留；无 sudo/curl+sh/任意 postinstall。
7. **运行时**：无守护进程/开机自启/孤儿托盘；宿主退出后无进程、端口、计划任务、托盘；未完成任务可恢复。
8. **安全/隐私**：权限/沙箱/hooks/settings/MCP 不可被候选修改；Keychain；无明文 Key；遥测默认关；发送前预览；删除/导出可用；隐私政策/条款已展示。
9. **文档**：用户帮助、隐私政策、服务条款、发布说明、诊断说明、兼容矩阵、回滚说明齐全。
10. **发布**：无 P0/P1 缺陷；所有阻断 CI 通过；校验和/SBOM/发布说明齐全；回滚演练通过。

**n/a 规则**：任何未验证项必须显式记录 `n/a`、原因、负责人与补验计划；不得用 0 或静默通过替代。

**证据包**（随每个 RC 交付）：

| 要求 | 证据 |
|---|---|
| R1 | 100 次会话触发记录（含 no-op/隐身/暂停样本） |
| R2 | 宿主退出后的进程/端口/计划任务/托盘检查输出 |
| R3 | 启动→会话→退出→重启→恢复的录屏或日志 |
| R4 | 3 分钟首次配置录屏 + 模型/BYOK/预算/隐私截图 |
| R5 | 专注/静默/休假/隐身/负反馈的自动化报告 |
| R6 | NPM 与便携 exe 的安装/卸载日志（含无 Node/可移动磁盘场景） |
| R7 | 自动发现、手动目录、错误目录、版本不支持的测试记录 |
| R8 | 托盘出现/消失、多宿主单托盘、崩溃无孤儿的录屏/日志 |
| R9 | 三色/圆角 lint 报告 + 100%/125%/150% 截图 + 对比度/axe 报告 |
| 引擎 | pytest/契约测试/假 CLI E2E 报告 |
| 安全 | 密钥扫描、权限只读、egress、签名校验报告 |
| 发布 | SBOM、SHA256、provenance、Authenticode 记录 |

## C.7 兼容矩阵、升级与数据迁移

**基线**：

| 组件 | 固定值 |
|---|---|
| Harness² | `1cfe254e8d25` |
| dsh | `0.2.1-rc.2` |
| Codex | `0.144.6` |
| Claude Code | `2.1.302` |
| Python | 3.12/3.13 |
| Node | 安装器 `>=20`；dsh 自身 `^22.19.0` 或 `>=24.0.0` |
| 平台 | Windows 10/11 x64（唯一支持平台） |

**升级判据**（任一宿主升级前）：

- 3 条兼容任务的事件/轨迹解析 100%；无 `other` 桶；
- 受控变量可设置；`meta.json` 字段同构；
- 判分重算与升级前一致；`controls_hash`/权限哈希比对；
- dsh `--dump-config` 归一化稳定；Codex resume 能力重新探测；Claude stream 事件无未知类型；
- 每次只升级一个宿主，单独记录批次；失败回滚到 pin。

**真实验证证据（缺失即标 beta/n/a）**：

- dsh：真实 `--version`、`--dump-config`、一次 headless probe、事件样本；profile 同时含 base+headless；
- Claude Code：真实 `stream-json` 的 `system/assistant/user/result`、usage、`total_cost_usd`、`num_turns`、`result.subtype/is_error`、`--session-id/--resume` 样本；未知事件 fail closed；
- Codex：真实 `--version`、`exec --help`、`exec resume --help`、一次 probe；无 resume 则单轮，`convergence_turns=n/a`；
- 多轮回放：企业严格模式要求 20 条人工抽检可用率 ≥80%（导入 20 条会话，人工判断候选行为分叉后 U2..Um 是否仍合理）；<80% 时该回放不得用于严格门禁；消费级允许单会话建议，但必须标注证据强度；
- 容器/egress：企业严格模式必须在目标容器中验证；消费级依赖宿主原生沙箱并标注能力；
- 不允许用 0、空轨迹或旧样本补足未验证项；所有 `n/a` 必须写入发布说明与 DoD。

**数据/API 迁移**：

- 本地 API 版本 `v1`；破坏性变更升 `v2`，旧 UI 至少兼容一个版本；
- 所有数据文件带 `version`；迁移幂等、先备份、失败回滚；
- 不迁移明文 Key；Key 由 Keychain 管理；
- 不兼容迁移必须提示用户并保留旧数据只读副本。

## C.8 法律、品牌与合规

- 代码 License：Apache-2.0；上游 Harness² 保留原版权/NOTICE；`vendor/harness2-src` 不修改；发布 SBOM/第三方许可证。
- 仅使用 NVIDIA 绿色值 `#76B900`；**不使用** NVIDIA Logo、商标、产品名或暗示官方合作；发布前复采样并记录来源。
- 用户内容、第三方 Logo/图片只作内容例外；不得用作 UI 主题色。
- BYOK：用户直接与服务商结算；morphd 不转售/代理模型；展示服务商数据处理/训练政策摘要；首次启用需确认。
- 隐私：本地优先；遥测默认关；发送前预览；导出/删除；不训练；不跨宿主/设备共享。隐私政策至少覆盖：收集类别、目的、存储位置/期限、第三方模型服务商、遥测、删除/导出、撤回同意、联系方式。
- 条款：至少覆盖服务范围、BYOK 计费由服务商收取、无模型效果担保、可接受使用、责任限制、开源许可、终止/卸载。
- 帮助文档至少覆盖：3 分钟上手、获取 API Key、宿主发现/手动目录、便携版使用、托盘/关闭到托盘、撤销/恢复、隐私/删除、故障排查、支持矩阵。
- 安全：不把 `--dangerously-bypass-*` 作为消费级默认；不提供批准高危命令的托盘入口；不记录明文 Key。
- 签名证书由发布负责人持有；私钥只在 CI secret store；不进仓库或日志；发布记录保留证书指纹。
- 品牌/法务文案需产品负责人和法务复核后才能发布。

## C.9 绑定决策、假设与实施顺序

**绑定决策**：

- v0.5 §17 的 Q1–Q35 推荐默认即为实现默认（已绑定，不再作为开放问题）；若要改变，必须更新 PRD 并升版，不得在代码中静默偏离。
- 默认：顾问 + 保守 + 自动应用关 + 系统通知关 + 每周 2 条 + 静默 22:00–08:00 + 30 天留存 + 遥测关 + 三色 + 主圆角 8px（4/6/8/10，最大 10）。
- 默认：建议模式；自动应用需显式开启；高危改动永远拒绝；所有应用有快照/撤销。
- v0.6：npx 为主入口；便携 exe 为必交付桌面形态；NSIS 安装版可选。

**关键假设**：

1. 用户已有至少一个受支持的宿主；安装器不自动安装/升级宿主；
2. 宿主提供可用的生命周期/session end 信号；否则包装器；仍不可用则 beta/不支持；
3. 用户提供 BYOK Key 或本地模型；没有模型时只能浏览/设置，不能分析；
4. 模型调用需要网络；UI/设置/历史可离线；
5. 用户对 workspace 有合法使用权；任务快照会脱敏；
6. 消费级默认不使用容器；企业严格模式可选容器+egress；
7. 现有引擎是参考实现，本契约是权威规范。

**实施顺序**（建议）：

1. 引擎契约与假 CLI 回归（C.3）；
2. HostAdapter + dsh 生命周期 + 会话结束 + JobRunner（C.4.1/C.4.4）；
3. Web UI + BYOK/Keychain + 设置/隐私/预算（PRD §7/§9/C.4.2/C.4.3）；
4. 安装器/宿主发现/手动文件夹 + NPM 包（C.4.5/PRD §4.3–4.4）；
5. 便携 exe + 托盘 + 单实例（PRD §4.3/§4.5/C.4.6）；
6. Claude/Codex beta + 试用/自动回滚 + 反馈闭环（PRD §5/C.4.4）；
7. 视觉/人性化/可访问性/视觉回归（PRD §7.3–7.4）；
8. 签名发布/CI/文档/GA（C.5–C.8）。

**歧义处理**：实现中发现本文件未覆盖的细节，选择"更安全、更少打扰、可逆、零写入/零花费"的默认，并在 `docs/decisions/` 记录 ADR；不得以"旧代码就是这样"绕过 R1–R9。