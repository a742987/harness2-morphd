# Pi 插件试点

项目先通过 Pi 的原生界面观察一个问题。上下文成功压缩后，当前任务还能否看到用户明确确认过的数据库选择。这个扩展显示预览和观测结果，尚处于只读验收阶段。[Pi 扩展接口](https://upd.dev/badlogic/pi-mono/src/branch/stable/packages/coding-agent/docs/extensions.md)

## 使用已兼容的 Pi

已有支持 `session_compact`、`context_with_system` 和 `agent_settled` 的 Pi 时，可从项目目录使用 Pi 的扩展参数加载本地文件。插件使用 Pi 自带界面，无需构建或运行另一项服务。仓库中仅用合成 Pi 事件验收了这个入口。[扩展入口](../../packages/compaction-pilot/pi.js) · [Pi 本地加载方法](https://upd.dev/badlogic/pi-mono/src/branch/stable/packages/coding-agent/docs/extensions.md)

```text
pi -e /absolute/path/to/harness2-morphd/packages/compaction-pilot/pi.js
```

1. 在该项目的会话中输入 `/morphd sqlite` 或 `/morphd postgresql`，登记当前决定。
2. 在与该决定相关的任务前输入 `/morphd observe`。登记 SQLite 时，可在用户消息中单独一行写 `Project database: SQLite`，以便比较压缩前后的文字。插件只对这次明确请求的观察发出结果通知。
3. 等待 Pi 最终空闲。发生自动重试时，低层运行结束事件不会提前结算。使用 `/morphd status` 查看最后一条结果。
4. 检查任务实际写入的配置或执行结果。如果你因同一决定再次纠正 Agent，输入 `/morphd corrected`。如果你已确认产物符合决定且没有再次纠正，输入 `/morphd verified`。每次观察最多登记一次。沉默、取消、压缩失败和无法核实的结果都不计入分母。新观察会关闭上一次未评分的记录。
5. 用 `/morphd off` 取消观察，或用 `/morphd clear` 清除登记。改变决定时重新登记。切换分支、会话或退出会终止当前观察。

预览表示压缩前见过登记的精确标记，当前上下文里未找到它。语义等价的改写可能保留项目决定。是否再次纠正要根据实际行动或产物评分。插件在内存处理该标记和当前决定的计数，退出即丢弃观测状态。若标记仍在却需要再次纠正，插件会显示原因待查。手动登记的结果只能作为观察记录，无法替代同版本对照证据。它的额外模型调用数为零。

## 进入试用的条件

真实的同版本配对证据支持干预后，才申请试用。默认每次询问，也可在当前宿主、项目和动作范围内设为总是允许。两种模式都应展示预计 Token 范围、试用期限和任务上限。新决定、跨项目误用、明显退化、授权撤回或用量无法核验都会使试用停止。Pi 插件尚未开放这一入口，当前实现可在[开发者 SDK](sdk.md)中通过受控上下文入口验证。

[效果验证](evaluation.md) · [文档目录](../README.md)
