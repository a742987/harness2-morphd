# harness2-morphd 用户帮助（Windows 10/11 x64）

> Electron 安装器与引擎当前未做 Authenticode 签名，SmartScreen 可能提示未知发布者。

## 3 分钟上手

1. **安装**：在终端运行 `npx @harness2-morphd/cli@latest setup`（需要 Node >=20，不需要管理员权限，也不会全局安装）；没有 Node 时双击便携版 `harness2-morphd-portable.exe`，流程相同。`setup` 会先发现本机宿主，并在适配**前**请求确认（终端交互 y/N；非交互加 `--yes`；没有终端时打开界面确认）——确认内容说明将备份并修改哪个文件、如何撤销。
2. **宿主**：打开 harness2-morphd → 宿主页，确认自动发现结果，选择项目文件夹并适配。找不到时选择安装目录/可执行文件；错误目录不会写入重试。
3. **模型**：模型页添加服务商（OpenAI/Anthropic/Gemini/DeepSeek/OpenRouter/Ollama/自定义 OpenAI-compatible），确认数据政策，粘贴 Key，先测试连接，再保存。选择递归/合成模型。
4. **学习**：保持默认“顾问 + 保守”，确认月度/单会话/单次预算与保留期限。正常使用 Agent。

## 便携版使用

- 必交付产物是免安装的 **`harness2-morphd-portable.exe`**（NSIS 安装版 `harness2-morphd-setup.exe` 为可选交付）。可放到任意目录（含 U 盘）直接双击运行；不写注册表、不写系统目录、不要求管理员权限。
- 数据目录默认 `%USERPROFILE%\.morphd`；可用环境变量 `MORPHD_HOME` 或启动参数 `--data-dir <路径>` 指定。便携模式可加 `--portable` 把数据放在 exe 同目录的 `morphd-data`（真·随身）；CLI 启动器 `serve` 亦支持 `--home <目录>`。生效优先级：`--data-dir` > `--portable` > `MORPHD_HOME` > `%USERPROFILE%\.morphd`。
- 便携版与 `npx` 路径共用同一引擎、配置格式、数据目录与 Web UI，功能一致，不按壳分叉。
- 删除即卸载：删除 exe 与数据目录即完成卸载。**宿主适配注册**请先执行 `uninstall`（`npx @harness2-morphd/cli@latest uninstall` 或宿主页菜单），它会按安装清单逆序恢复包装器/hook 与备份，再删除文件即可零残留。

## 离线安装 / 内网镜像

所有 npm 包运行时都不下载任何内容，离线或内网环境可以：

```powershell
# 方式一：使用官方 tarball（平台包 tarball 与 CLI tarball 一同分发）
npm install -g harness2-morphd-cli-<版本>.tgz
npm install -g harness2-morphd-win32-x64-<版本>.tgz

# 方式二：指向内网 registry 镜像
npm install --registry=https://mirror.internal.example.com @harness2-morphd/cli
```

安装后 `setup`/`doctor` 不需要访问 npm registry；除你配置的模型服务商端点外没有任何外部请求。

## 支持矩阵

详见 [compatibility.md](compatibility.md)。摘要：

- **平台**：仅 Windows 10 / 11 x64；不支持 Windows ARM64、Windows 7/8、macOS/Linux 或 WSL 内运行产品。
- **Node**：NPM 安装器需 `>=20`；便携 exe 无需 Node；Python 3.12/3.13 仅源码开发/构建引擎时需要。
- **宿主（固定基线，major.minor 兼容范围内接受）**：dsh `0.2.1-rc.2`（原生插件 beta，默认走包装器）、Claude Code `2.1.302`、Codex `0.144.6`；不在兼容矩阵内的版本只展示、零写入。
- **上游 Harness²**：`1cfe254e8d25`（未修改 vendored 副本，仅严格引擎路径使用）。

## 日常

- 每次非隐身、非暂停会话结束后自动总结；没有失败/纠正/工具循环时零成本跳过。
- 建议默认进入待看；点“应用”才写入，写入前自动快照。
- 历史页可撤销；桌面托盘可暂停/隐身/打开 UI；关闭窗口默认隐藏到托盘。
- 宿主退出后页面断开，不会在后台继续运行，也不会产生费用。

## 获取 API Key

- OpenAI: https://platform.openai.com/api-keys
- Anthropic: https://console.anthropic.com/settings/keys
- Google AI Studio: https://aistudio.google.com/app/apikey
- DeepSeek: https://platform.deepseek.com/api_keys
- OpenRouter: https://openrouter.ai/keys
- Ollama: https://ollama.com

Key 只存在 Windows 凭据管理器（Credential Manager）或加密保险库；界面只显示尾号。测试连接使用临时 Key，取消保存后不会留下 Key。

## 撤销/恢复

- 单条建议：历史 → 查看 diff → 撤销（检测你手动修改过的文件，不会覆盖）。
- 回到最初：宿主页 → 恢复原始 harness（使用最早快照）。
- 删除数据：隐私页可选会话/项目/全部；Key 在模型页单独删除。

## 宿主发现/手动目录

harness2-morphd 只检查 PATH、npm 全局目录、常见安装/配置目录，不扫描全盘、不读取凭据或会话内容。
手动选择时校验可执行文件、版本与目录身份；校验失败零写入。适配前备份、失败自动回滚。

## 托盘/关闭窗口

仅 Windows 10/11 x64 的 Electron 或桌面 NPM 路径提供托盘；托盘只在宿主运行时存在。
关闭窗口默认隐藏到托盘；“停止学习并退出”需二次确认且不会关闭宿主。浏览器路径无系统托盘。

## 故障排查

| 现象 | 处理 |
|---|---|
| 页面“已断开” | 重新启动宿主并从菜单/启动地址打开；这是生命周期绑定 |
| 未找到宿主 | 宿主页手动选择安装目录；harness2-morphd 不安装/升级宿主 |
| Key 无效 | 模型页更新并测试；修复前不会分析 |
| 预算用完 | 预算页调高或等下月；不会先花后通知 |
| 建议被拒绝 | 历史查看原因；权限/hooks/settings/MCP 永久禁止 |
| 托盘不出现 | 浏览器路径没有托盘；无桌面会话时降级为浏览器 UI |
| 分析暂停 | 宿主退出会暂停，下次启动续跑；暂停/休假期间不补跑 |

诊断页可复制脱敏诊断信息；日志不含 Key 或会话原文。
