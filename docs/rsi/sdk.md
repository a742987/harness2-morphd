# 开发者接入

[SDK](../../packages/compaction-pilot/index.mjs)使用 Node.js 20 以上版本，无运行时依赖。宿主只需提供稳定作用范围、任务事件和上下文入口即可预览。试用还需要可信的外部评估结果、用户授权和可验证的 Token 上界。同一宿主已有采集器时，直接复用它提供的事件。

```js
import { createPilot } from "./packages/compaction-pilot/index.mjs";

const scope = {
  host: "example", project: "alpha", build: "1.0.0", environment: "model-and-settings-v1",
  decisionRevision: "db-1", fixRevision: "reminder-1",
};
const pilot = createPilot({
  scope, decision: { revision: "db-1", database: "SQLite" },
});
const task = { id: "task-1", scope, relevant: true };

pilot.start(task);
pilot.compact(task.id, "compaction-42", true);
const preview = pilot.context(task, "missing");
console.log(preview.status); // preview
pilot.settle(task.id, { completed: true, corrected: null });
```

## 接入事件与证据

- `scope` 精确匹配宿主、项目、宿主构建、模型环境、决定版本和改进版本。环境标识也应绑定配置、其他扩展、采样与上下文模板。先由用户明确决定，再标记相关任务。只有确认成功的压缩事件参与判断。无法核实决定是否仍在上下文时传 `unknown`。
- `settle` 只在宿主确认任务已经最终结束后调用。用可观察产物和明确纠正填写结果，无法评分填 `null`。中止、未发生压缩、用户沉默和跨项目任务都保留为不可判定。运行时在一个作用范围内串行处理任务，并忽略重复任务和压缩事件。
- `compare(plan, receipts)` 使用预先登记的同版本三组评测。计划登记独立的设计集和留出集、案例输入标识、观测起止时间和最低样本数。回执带作用范围、计划版本、案例和组别、是否完成及压缩、复发或反例结论、原生留存判断、额外上下文 Token、打扰次数。见[可运行示例](../../packages/compaction-pilot/demo.mjs)。
- [dsh 适配器](../../packages/compaction-pilot/dsh.mjs)消费调用方已授权提供的 v3 结构化事件。假宿主只证实任务生命周期。缺少受信的压缩成功和上下文控制事件时，适配器保持只读。

## 启用与恢复

先调用 `pilot.preview(offer)`，向用户展示 `offer` 的作用范围、整个试用的新增 Token 区间 `tokens: [min, max]`、`expiresAt`、`maxTasks` 和预期变更。只有当前范围内的实测 `comparison: { plan, rows }` 才能进入授权。评测来源由接入方核验，SDK 没有模型运行器。合成结果即使得到 `ask_for_trial` 也无法启用试用。

任务边界调用 `pilot.enable(offer, grant, bound)`。创建运行时时提供 `claimEvidence(scope, revision)`，用于原子登记已处理的评估版本。可复用宿主数据库，也可用 [`localEvidenceClaims(directory)`](../../packages/compaction-pilot/local.mjs) 在宿主私有目录登记。文件只保存作用范围与版本的摘要。

授权的 `action` 是 `remind`，`scope` 必须匹配。逐次授权使用 `mode: "ask"` 和对应的 `offerId`。总是允许使用 `mode: "always"`，限同一作用范围和动作。宿主的 `bound(text)` 必须覆盖给定提醒在该次正常请求中可能带来的最大新增 Token，包含传输格式开销。宿主只在收到 `applied` 时，通过一次性且可独立停止的入口应用提醒。

SDK 不安排候选生成、回放或验证调用。只试用已有提醒时，`offer.tokens` 表示新增上下文的范围。还需要额外模型工作时，`offer.work` 应列出 `candidate`、`replay`、`verification` 三项。每项填写 `input`、`output`、`retry` 各自的 [最小值, 最大值]，重试单列，不重复计入首次输入和输出。预览返回总范围 `tokens` 与其中的 `contextTokens`。未知区间不会获得试用资格。

可用 `offer.hardLimit` 限定本次总额。执行外部工作前由宿主在每次调用前实际落实该上限，无法保证时暂停。启用提醒前，用 `offer.actualUsage` 提交同样结构的实际整数值。设有上限时，缺少计量或超出单项上界均会拒绝启用。没有外部调用时省略 `work` 和 `actualUsage`。当前 SDK 的 `tokenLimit` 覆盖本运行时的新增提醒，上界在发送前预留，实际值由 `settle` 的 `contextTokens` 回执结算。据实提交实际新增 Token 或 `null`。

默认试用开关仅存在于 SDK 进程内。需要操作宿主开关时，创建实例时传入当前范围独占的 `control`。它提供同步 `read()` 和原子 `replace(expected, next)`，后者仅在当前值匹配时更新并返回 true。初值必须是 `null`，启用后应为 `scope.fixRevision`。SDK 写入和恢复后都会读回核验。遇到手动修改、删除或无法核验时终止当前实例，报告 `control_conflict`，交由用户核对，不强制覆盖。

用 `pilot.audit()` 查看证据版本、原值、预期版本、读回版本、恢复结果、最近试用的任务指标和分项用量。用 `status()` 读取进程内累计上下文消耗。宿主应在到期时调用 `stop("expired")`，在退出前调用 `invalidate()`，并核对 `restored`。SDK 在下一次请求或读取状态时也会检查到期时间。退出后重新创建实例默认关闭。用户手动停用或撤销授权时立即调用 `stop()`。更改决定、切换版本、改变项目或模型环境时调用 `invalidate()`，丢弃旧实例。进行中的请求可能已经消费了提醒。宿主应让一次性入口在请求结束后自然消失。使用长期授权或跨进程配额时，宿主需在本地核对已有授权和用量。用量不全时暂停受硬上限约束的请求。

## 升级复验

[Python 离线判定](../../experiments/upgrade_review.py)复用已有四组评估结果。旧版和新版各自开关同一项改进，有完整可比证据时才建议保留或试停。构建或环境变化后不沿用旧授权。该判定只给建议，真实切换由持有独立开关及恢复能力的宿主控制。

[插件体验](plugin.md) · [验证方案](evaluation.md) · [文档目录](../README.md)
