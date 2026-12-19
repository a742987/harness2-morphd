# morphd

morphd 帮开源 Agent 把一次明确纠正变成可验证、可撤销的局部改进。首个试点检查项目决定是否在上下文压缩后丢失，以及按条件补一句提醒是否值得。验证使用宿主原有能力作为基线。宿主升级时，另一项离线检查可以判断已有改进是否值得试停。

| 使用者 | 当前可用 |
|---|---|
| [用户](docs/rsi/plugin.md) | Pi 扩展在宿主内预览一次提醒，用户核对产物后可登记是否再次纠正。开发验证使用模拟事件 |
| [开发者](docs/rsi/sdk.md) | JavaScript SDK 接收任务、压缩和结果证据，比较三组结果，并通过独立开关管理限量提醒试用和恢复核验 |
| [评估人员](docs/rsi/evaluation.md) | 查看三组对照、失败反例、纳入条件及四组升级复验规则 |

## 本地演示

在仓库根目录用 Node.js 20 或更新版本运行。同版本合成实验比较原生、静态提醒、条件提醒三组，核对它们生成的数据库配置。

```powershell
node packages/compaction-pilot/demo.mjs
node --test packages/compaction-pilot/test/*.test.mjs
```

每组 12 个任务中，4 个可判定是否再次纠正。原生组复发 4/4，静态提醒和条件提醒均为 0/4。静态提醒违反了 4 个反例，分别涉及用户更改决定和另一个项目。条件提醒通过这 4 个反例。这些数字来自确定性模拟，尚无真实 Agent 的复发率和 Token 数据。

如需演示已有改进的升级复验，可用 Windows 虚拟环境运行。

```powershell
./.venv-win/Scripts/python.exe -I -B -X utf8 experiments/upgrade_review.py
```

## 现有 Windows 发行版

已发布的 v0.6 CLI 可通过 `npx @harness2-morphd/cli@latest setup` 安装，已明确授权自动安装时可加 `--yes`。发行资产包括 `harness2-morphd-portable.exe` 和 `harness2-morphd-setup.exe`。使用 `--data-dir` 指定数据目录，或用 `--portable` 在便携版同目录保存数据。离线部署时可用 `npm install -g harness2-morphd-cli-0.6.1.tgz` 安装本地包，并提前准备对应的平台包。内网镜像使用 `--registry=` 指定源。

[路线与取舍](docs/morphd-evolution-draft.md) · [文档目录](docs/README.md) · [仓库规则](AGENTS.md) · [Apache-2.0](LICENSE) · [第三方声明](NOTICE)
