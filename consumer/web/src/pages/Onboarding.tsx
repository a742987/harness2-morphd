import { useMemo, useState } from "react";
import { api } from "../api";
import { estimateCostRange } from "../pricing";
import { formatMoney, useL, useLang } from "../i18n";
import { useApp } from "../state";
import type { HostCandidate, Provider } from "../types";
import { Icon } from "../components/Icon";
import { BrandMark } from "../components/BrandMark";
import { ProviderForm } from "../components/ProviderForm";
import { Button, CodeBlock, ErrorBanner, Field, InfoNote, Input, Modal, Toggle } from "../components/UI";

// PRD §5.1.1–5.1.3: host confirmation precedes the wizard; the wizard itself is three
// steps — 接入模型 / 设置预算 / 隐私与开关.
const STEPS = [
  { zh: "找到 Agent 工具", en: "Find your tool", wizard: false },
  { zh: "接入模型", en: "Connect a model", wizard: true },
  { zh: "设置预算", en: "Set the budget", wizard: true },
  { zh: "隐私与开关", en: "Privacy & switches", wizard: true },
];

const PRESET_MAP = {
  frugal: { provider: "deepseek", depth: "light", zh: "省钱", en: "Frugal" },
  balanced: { provider: "openai", depth: "adaptive", zh: "均衡", en: "Balanced" },
  quality: { provider: "anthropic", depth: "full", zh: "效果优先", en: "Quality" },
  local: { provider: "ollama", depth: "adaptive", zh: "本地", en: "Local" },
} as const;

export function Onboarding() {
  const app = useApp();
  const l = useL();
  const lang = useLang();
  const [step, setStep] = useState(0);
  const [busy, setBusy] = useState(false);
  const [sampleOpen, setSampleOpen] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [selected, setSelected] = useState<HostCandidate | null>(null);
  const [projectRoot, setProjectRoot] = useState("");
  const [manual, setManual] = useState(false);
  const [manualKind, setManualKind] = useState<"dsh" | "claude-code" | "codex">("dsh");
  const [installPath, setInstallPath] = useState("");
  const [configPath, setConfigPath] = useState("");
  const [providerId, setProviderId] = useState("");
  const [preset, setPreset] = useState<keyof typeof PRESET_MAP>("balanced");
  const [monthly, setMonthly] = useState(5);
  const [perSession, setPerSession] = useState(0.5);
  const [perJob, setPerJob] = useState(1);
  const [retention, setRetention] = useState(30);
  const [enabled, setEnabled] = useState(true);
  const [finished, setFinished] = useState(false);

  const compatible = app.hosts.filter((host) => host.compatible && !host.installed);
  const installed = app.hosts.filter((host) => host.installed);
  const providers = app.providers?.providers || [];
  const chosenProvider = useMemo(
    () => providers.find((provider) => provider.id === providerId) || providers[0],
    [providers, providerId],
  );
  const templateId = PRESET_MAP[preset].provider;
  const presetCopy = app.providers?.presets || {};
  const catalog = app.providers?.catalog || [];
  const providerLabel = (id: string) => catalog.find((item) => item.id === id)?.label || id;
  const providerModel = (id: string) =>
    catalog.find((item) => item.id === id)?.model ||
    catalog.find((item) => item.id === id)?.default_model ||
    "";
  // PRD §9: preset cards show the final model + provider + cost RANGE + data recipient.
  const presetCostRange = (id: string): string => {
    const price = catalog.find((item) => item.id === id)?.price;
    const range = estimateCostRange(price);
    if (!range) return l("价格以账单为准", "Price; the bill is authoritative");
    return l(
      `预计 ${formatMoney(range[0], lang)}–${formatMoney(range[1], lang)}/次分析`,
      `est. ${formatMoney(range[0], lang)}–${formatMoney(range[1], lang)} / analysis`,
    );
  };
  const presetDataPolicy = (id: string): string => {
    const entry = catalog.find((item) => item.id === id);
    return entry?.data_policy || l("发送给该服务商的直接端点", "sent to that provider's endpoint directly");
  };

  const handleError = (caught: unknown) => {
    setError(caught);
    app.handleError(caught);
  };

  const discover = async () => {
    setBusy(true);
    setError(null);
    try {
      await api.discoverHosts();
      await app.refreshData();
      app.toast("ok", "已重新检查本机的 Agent 工具", "Re-scanned local agent tools");
    } catch (caught) {
      handleError(caught);
    } finally {
      setBusy(false);
    }
  };

  const adapt = async () => {
    setBusy(true);
    setError(null);
    try {
      if (manual) {
        if (!installPath.trim()) {
          app.toast("warn", "请填写安装路径", "Enter an install path");
          return;
        }
        await api.adaptHost({
          manual: true,
          kind: manualKind,
          install_path: installPath,
          config_path: configPath || undefined,
          project_root: projectRoot || undefined,
        });
      } else if (selected) {
        await api.adaptHost({
          candidate: selected,
          project_root: projectRoot || undefined,
        });
      } else {
        setStep(1);
        return;
      }
      await app.refreshData();
      app.toast("ok", "宿主已适配", "Host adapted");
      setStep(1);
    } catch (caught) {
      handleError(caught);
    } finally {
      setBusy(false);
    }
  };

  const providerSaved = async (provider: Provider) => {
    setProviderId(provider.id);
    const current = app.settings;
    if (current) {
      await app.saveSettings({
        models: {
          ...current.models,
          preset: preset === "local" ? "local" : preset,
          proposer: `${provider.id}/${provider.model}`,
          composer: `${provider.id}/${provider.model}`,
          selector: `${provider.id}/${provider.model}`,
        },
        analysis: { ...current.analysis, depth: PRESET_MAP[preset].depth as "light" | "adaptive" | "full" },
      });
    }
    await app.refreshData();
  };

  const chooseExisting = async () => {
    if (!chosenProvider || !app.settings) {
      setStep(2);
      return;
    }
    await app.saveSettings({
      models: {
        ...app.settings.models,
        preset: "custom",
        proposer: `${chosenProvider.id}/${chosenProvider.model}`,
        composer: `${chosenProvider.id}/${chosenProvider.model}`,
        selector: `${chosenProvider.id}/${chosenProvider.model}`,
      },
    });
    setStep(2);
  };

  const finish = async () => {
    setBusy(true);
    setError(null);
    try {
      await app.saveSettings({
        enabled,
        budget: {
          monthly_usd: monthly,
          per_session_usd: perSession,
          per_job_usd: perJob,
          alert_ratio: 0.8,
          confirm_before_analysis: false,
        },
        privacy: {
          telemetry: false,
          retention_days: retention,
          excluded_globs: app.settings?.privacy.excluded_globs || [],
          local_only: app.settings?.privacy.local_only || false,
          auto_discover_hosts: true,
          paused_session_recording:
            app.settings?.privacy.paused_session_recording || "minimal",
          snapshot_limit: app.settings?.privacy.snapshot_limit || 10,
        },
      });
      await app.refreshData();
      // The NPM installer serves a temporary UI; finishing the guide closes it. On a
      // normal host UI this is a harmless marker that no runtime watches.
      try {
        await api.completeOnboarding();
      } catch {
        /* the host may already be shutting down the temporary UI */
      }
      // §5.1.5: the finish page must tell the user to restart the host before the
      // integration takes effect. We stop on a dedicated finish panel instead of
      // jumping straight to Home.
      setFinished(true);
    } catch (caught) {
      handleError(caught);
    } finally {
      setBusy(false);
    }
  };

  const enterHome = () => {
    app.dismissOnboarding();
    app.setPage("home");
  };

  return (
    <div className="onboarding">
      <aside className="onboarding-aside">
        <div>
          <div className="brand">
            <BrandMark />
            <span className="brand-text">
              <strong>harness2-morphd</strong>
              <span>{l("安静地变好", "quietly better")}</span>
            </span>
          </div>
          <h1 className="mt-24">
            {l("照常用 Agent。", "Keep using your agent.")}
            <br />
            {l("改进交给我。", "Leave the improvement to us.")}
          </h1>
          <p className="sub mt-16">
            {l(
              "安装一次；每次会话结束后安静总结；有改进时给你一条可理解、可预算、可撤销的建议。",
              "Install once; each session is summarized quietly; when there is a safe improvement, you get an explainable, budgeted, reversible suggestion.",
            )}
          </p>
          <div className="onboarding-steps" aria-label={l("安装步骤", "Setup steps")}>
            {STEPS.map((item, index) => (
              <div
                key={item.zh}
                className={`onboarding-step ${index === step ? "is-current" : ""}`}
                aria-current={index === step ? "step" : undefined}
              >
                <span className="badge badge-outline">{item.wizard ? index : l("准", "0")}</span>
                <span>{lang === "zh" ? item.zh : item.en}</span>
                {index < step ? <Icon name="check" size={16} /> : null}
              </div>
            ))}
          </div>
        </div>
        <div className="stack-sm">
          <strong>{l("默认就很安静", "Quiet by default")}</strong>
          <span className="sub">
            {l(
              "顾问模式 · 保守改动 · 不自动应用 · 不弹系统通知 · 每周最多 2 条主动建议。",
              "Advisor mode · conservative changes · no auto-apply · no system notifications · at most 2 proactive suggestions a week.",
            )}
          </span>
          <button type="button" className="link" onClick={() => app.dismissOnboarding()}>
            {l("跳过引导，先看看", "Skip setup for now")}
          </button>
        </div>
      </aside>
      <main className="onboarding-main">
        <div className="row spread">
          <span className="badge badge-accent">
            {step === 0
              ? l("准备", "Setup")
              : `${l("第", "Step")} ${step} / 3`}
          </span>
          <span className="small">{l("设置随时可改", "Change any setting later")}</span>
        </div>
        {error ? <ErrorBanner error={app.handleError(error)} /> : null}

        {step === 0 ? (
          <section className="stack" aria-labelledby="onboard-host">
            <div>
              <h1 id="onboard-host">{l("找到你的 Agent 宿主", "Find your agent host")}</h1>
              <p className="sub mt-8">
                {l(
                  "harness2-morphd 只检查 PATH、npm 全局目录和常见安装/配置目录，不扫描整个磁盘，也不读取凭据。",
                  "morphd checks PATH, npm global locations and common install/config directories. It never scans the whole disk or reads credentials.",
                )}
              </p>
            </div>
            {installed.length > 0 ? (
              <InfoNote tone="ok" icon="check">
                {l(
                  `已适配：${installed.map((host) => host.label).join("、")}。可以继续下一步。`,
                  `Adapted: ${installed.map((host) => host.label).join(", ")}. Continue to the next step.`,
                )}
              </InfoNote>
            ) : null}
            {compatible.length > 0 && !manual ? (
              <div className="stack-sm" role="radiogroup" aria-label={l("发现的宿主", "Discovered hosts")}>
                {compatible.map((host) => (
                  <button
                    key={host.id}
                    type="button"
                    role="radio"
                    aria-checked={selected?.id === host.id}
                    className={`option ${selected?.id === host.id ? "is-active" : ""}`}
                    onClick={() => setSelected(host)}
                  >
                    <div className="spread">
                      <strong>{host.label} {host.version}</strong>
                      <span className="badge badge-outline">{host.integration}</span>
                    </div>
                    <p className="sub wrap-anywhere">{host.executable}</p>
                    <p className="sub">
                      {l("配置目录：", "Config: ")}
                      {host.config_dir || l("未找到", "not found")}
                    </p>
                  </button>
                ))}
              </div>
            ) : (
              <InfoNote tone="warn" icon="alert">
                {l(
                  "没有自动找到可适配的宿主。你可以手动选择安装目录/可执行文件；错误目录不会写入任何文件。",
                  "No adaptable host was found automatically. Choose the install folder or executable manually; a wrong folder is never written to.",
                )}
              </InfoNote>
            )}
            {!manual ? (
              <div className="stack-sm">
                <Field
                  label={l("项目文件夹（推荐）", "Project folder (recommended)")}
                  hint={l(
                    "改进建议只会作用于这个项目的说明/技能/脚本；留空则使用宿主的默认配置目录。",
                    "Suggestions only touch this project's instructions/skills/scripts. Leave blank to use the host config directory.",
                  )}
                  htmlFor="onboard-project"
                >
                  <Input
                    id="onboard-project"
                    value={projectRoot}
                    onChange={(event) => setProjectRoot(event.target.value)}
                    placeholder="C:\\path\\to\\project"
                    spellCheck={false}
                  />
                </Field>
                <div className="row">
                  <Button
                    variant="ghost"
                    icon="refresh"
                    onClick={discover}
                    loading={busy}
                  >
                    {l("重新检查", "Scan again")}
                  </Button>
                  <Button variant="ghost" onClick={() => setManual(true)}>
                    {l("手动指定文件夹", "Choose a folder manually")}
                  </Button>
                </div>
              </div>
            ) : (
              <div className="stack">
                <div className="grid-2">
                  <Field label={l("宿主类型", "Host kind")} htmlFor="manual-kind">
                    <select
                      id="manual-kind"
                      className="input select"
                      value={manualKind}
                      onChange={(event) => setManualKind(event.target.value as typeof manualKind)}
                    >
                      <option value="dsh">dsh</option>
                      <option value="claude-code">Claude Code</option>
                      <option value="codex">Codex</option>
                    </select>
                  </Field>
                  <Field label={l("安装目录或可执行文件", "Install folder or executable")} htmlFor="manual-install">
                    <Input
                      id="manual-install"
                      value={installPath}
                      onChange={(event) => setInstallPath(event.target.value)}
                      placeholder="C:\\Users\\<you>\\AppData\\Roaming\\npm\\dsh.cmd"
                      spellCheck={false}
                    />
                  </Field>
                </div>
                <Field label={l("配置目录（可选）", "Config folder (optional)")} htmlFor="manual-config">
                  <Input
                    id="manual-config"
                    value={configPath}
                    onChange={(event) => setConfigPath(event.target.value)}
                    placeholder="C:\\Users\\<you>\\.dsh"
                    spellCheck={false}
                  />
                </Field>
                <Field label={l("项目文件夹（可选）", "Project folder (optional)")} htmlFor="manual-project">
                  <Input
                    id="manual-project"
                    value={projectRoot}
                    onChange={(event) => setProjectRoot(event.target.value)}
                    placeholder="C:\\path\\to\\project"
                    spellCheck={false}
                  />
                </Field>
                <Button variant="ghost" onClick={() => setManual(false)}>
                  {l("返回自动发现", "Back to automatic discovery")}
                </Button>
              </div>
            )}
            <div className="onboarding-nav">
              <Button variant="ghost" onClick={() => setStep(1)} disabled={busy}>
                {l("稍后再说", "Later")}
              </Button>
              <Button
                onClick={adapt}
                loading={busy}
                icon="arrow"
                disabled={!manual && !selected && installed.length === 0}
              >
                {installed.length > 0 ? l("继续", "Continue") : l("适配并继续", "Adapt and continue")}
              </Button>
            </div>
          </section>
        ) : null}

        {step === 1 ? (
          <section className="stack" aria-labelledby="onboard-model">
            <div>
              <h1 id="onboard-model">{l("接入递归模型", "Connect a recursive model")}</h1>
              <p className="sub mt-8">
                {l(
                  "这是用于“想出改进”的模型，不会改变宿主平时干活的执行模型。支持 BYOK 和本地 Ollama。",
                  "This model generates improvements. It does not change the model your host uses for daily work. BYOK and local Ollama are supported.",
                )}
              </p>
            </div>
            {providers.length > 0 ? (
              <div className="stack-sm">
                <strong>{l("已配置的服务商", "Configured providers")}</strong>
                {providers.map((provider) => (
                  <button
                    key={provider.id}
                    type="button"
                    className={`option ${chosenProvider?.id === provider.id ? "is-active" : ""}`}
                    onClick={() => setProviderId(provider.id)}
                  >
                    <div className="spread">
                      <strong>{provider.label}</strong>
                      <span className="badge badge-outline">{provider.model}</span>
                    </div>
                    <p className="sub">
                      {provider.key_hint ? l(`Key 尾号 ${provider.key_hint}`, `Key ends in ${provider.key_hint}`) : l("本地模型", "Local model")}
                    </p>
                  </button>
                ))}
              </div>
            ) : null}
            {providers.length === 0 ? (
              <>
                <div className="radio-cards" role="radiogroup" aria-label={l("模型预设", "Model preset")}>
                  {(Object.keys(PRESET_MAP) as (keyof typeof PRESET_MAP)[]).map((key) => {
                    const item = PRESET_MAP[key];
                    const meta = presetCopy[key];
                    return (
                      <button
                        key={key}
                        type="button"
                        role="radio"
                        aria-checked={preset === key}
                        className={`radio-card ${preset === key ? "is-active" : ""}`}
                        onClick={() => setPreset(key)}
                      >
                        <span className="radio-dot" aria-hidden="true">
                          {preset === key ? <span className="radio-dot-inner" /> : null}
                        </span>
                        <span className="radio-body">
                          <strong>{lang === "zh" ? item.zh : item.en}</strong>
                          <span className="sub">{meta?.rationale || ""}</span>
                          <span className="radio-detail">
                            {providerLabel(item.provider)} · {providerModel(item.provider)}
                          </span>
                          <span className="radio-detail">{presetCostRange(item.provider)}</span>
                          <span className="radio-detail">
                            {l("数据发给", "Data goes to")}: {presetDataPolicy(item.provider)}
                          </span>
                        </span>
                      </button>
                    );
                  })}
                </div>
                <ProviderForm key={templateId} initialCatalogId={templateId} onSaved={providerSaved} />
              </>
            ) : null}
            <div className="onboarding-nav">
              <Button variant="ghost" onClick={() => setStep(0)}>
                {l("上一步", "Back")}
              </Button>
              <div className="row">
                <Button variant="ghost" onClick={() => setStep(2)}>
                  {l("稍后配置", "Later")}
                </Button>
                {providers.length > 0 ? (
                  <Button onClick={chooseExisting} icon="arrow">
                    {l("使用这个模型", "Use this model")}
                  </Button>
                ) : null}
              </div>
            </div>
          </section>
        ) : null}

        {step === 2 ? (
          <section className="stack" aria-labelledby="onboard-budget">
            <div>
              <h1 id="onboard-budget">{l("设置预算", "Set the budget")}</h1>
              <p className="sub mt-8">
                {l(
                  "这是自动学习的三层硬上限。超限会直接停止，不会先花钱后通知。",
                  "These are hard limits for automatic learning. When reached, harness2-morphd stops before spending.",
                )}
              </p>
            </div>
            <div className="grid-3">
              <Field label={l("月度上限（美元）", "Monthly limit (USD)")} htmlFor="onboard-monthly">
                <Input
                  id="onboard-monthly"
                  type="number"
                  min={0}
                  step="0.5"
                  value={monthly}
                  onChange={(event) => setMonthly(Number(event.target.value))}
                />
              </Field>
              <Field label={l("单会话上限（美元）", "Per-session limit (USD)")} htmlFor="onboard-session">
                <Input
                  id="onboard-session"
                  type="number"
                  min={0}
                  step="0.1"
                  value={perSession}
                  onChange={(event) => setPerSession(Number(event.target.value))}
                />
              </Field>
              <Field label={l("单次分析上限（美元）", "Per-analysis limit (USD)")} htmlFor="onboard-job">
                <Input
                  id="onboard-job"
                  type="number"
                  min={0}
                  step="0.1"
                  value={perJob}
                  onChange={(event) => setPerJob(Number(event.target.value))}
                />
              </Field>
            </div>
            <InfoNote icon="budget">
              {l(
                "未知价格不会按 0 计费；每次分析前做最坏情况预检，超过任一层上限就不启动。",
                "An unknown price is never treated as zero; every analysis is pre-checked against the three limits before any call.",
              )}
            </InfoNote>
            <div className="onboarding-nav">
              <Button variant="ghost" onClick={() => setStep(1)}>
                {l("上一步", "Back")}
              </Button>
              <Button variant="ghost" onClick={() => setStep(3)} disabled={busy}>
                {l("下一步：隐私与开关", "Next: privacy & switches")}
              </Button>
            </div>
          </section>
        ) : null}

        {!finished && step === 3 ? (
          <section className="stack" aria-labelledby="onboard-privacy">
            <div>
              <h1 id="onboard-privacy">{l("隐私与开关", "Privacy & switches")}</h1>
              <p className="sub mt-8">
                {l(
                  "默认本地优先：不上传遥测、不上传会话原文；发送给模型前会脱敏并提供预览。",
                  "Local-first by default: no telemetry or full-session upload; content is redacted and previewable before sending.",
                )}
              </p>
            </div>
            <div className="grid-2">
              <Field label={l("数据保留", "Data retention")} htmlFor="onboard-retention">
                <select
                  id="onboard-retention"
                  className="input select"
                  value={retention}
                  onChange={(event) => setRetention(Number(event.target.value))}
                >
                  <option value={7}>{l("7 天", "7 days")}</option>
                  <option value={30}>{l("30 天（推荐）", "30 days (recommended)")}</option>
                  <option value={90}>{l("90 天", "90 days")}</option>
                  <option value={0}>{l("永久（不推荐）", "Forever (not recommended)")}</option>
                </select>
              </Field>
              <Toggle
                checked={enabled}
                onChange={setEnabled}
                label={l("启用自动学习", "Enable automatic learning")}
                hint={l(
                  "每次会话结束后自动总结；没有信号时零成本跳过。",
                  "Summarize after each session; zero-cost skip when there is no signal.",
                )}
              />
            </div>
            <InfoNote icon="shield">
              {l(
                "你的 Key 只保存在本机；默认顾问 + 保守，不自动应用、不弹系统通知。",
                "Keys stay on this machine; Advisor + conservative by default, with no auto-apply and no system notifications.",
              )}
            </InfoNote>
            <div className="onboarding-nav">
              <Button variant="ghost" onClick={() => setStep(2)}>
                {l("上一步", "Back")}
              </Button>
              <div className="row">
                <Button variant="ghost" icon="eye" onClick={() => setSampleOpen(true)}>
                  {l("看一条示例建议", "See a sample suggestion")}
                </Button>
                <Button onClick={finish} loading={busy} icon="check">
                  {l("完成", "Finish")}
                </Button>
              </div>
            </div>
          </section>
        ) : null}

        {finished ? (
          <section className="stack" aria-labelledby="onboard-finish">
            <div>
              <h1 id="onboard-finish">{l("设置完成", "Setup complete")}</h1>
              <p className="sub mt-8">
                {l(
                  "已保存。重启宿主后生效：关闭宿主，再用适配后的入口重新打开 harness2-morphd，即可开始随宿主学习。",
                  "Saved. Restart the host to activate: close the host, then reopen harness2-morphd through the adapted entry point to start learning alongside it.",
                )}
              </p>
            </div>
            <InfoNote tone="ok" icon="check">
              {l(
                "重启宿主后：会话结束才会触发分析；没信号时零成本跳过，随时可在界面调整或暂停。",
                "After the host restarts: analysis triggers when a session ends; no signal means a zero-cost skip, and you can adjust or pause in the UI anytime.",
              )}
            </InfoNote>
            <div className="onboarding-nav">
              <Button onClick={enterHome} icon="arrow">
                {l("进入首页", "Open Home")}
              </Button>
            </div>
          </section>
        ) : null}
      </main>
      {sampleOpen ? (
        <Modal
          title={l("示例建议（不调用模型）", "Sample suggestion (no model call)")}
          onClose={() => setSampleOpen(false)}
          footer={
            <Button onClick={() => setSampleOpen(false)}>{l("关闭示例", "Close sample")}</Button>
          }
        >
          <div className="stack">
            <InfoNote icon="spark">
              {l(
                "这是内置示例，不是你的数据；不会调用模型，也不产生费用。",
                "This is a built-in example, not your data. It makes no model call and costs nothing.",
              )}
            </InfoNote>
            <div className="candidate-card">
              <div className="candidate-meta">
                <span className="badge badge-accent">{l("待看", "Inbox")}</span>
                <span className="badge">{l("说明书", "Instructions")}</span>
              </div>
              <h3 className="candidate-summary">
                {l("在 AGENTS.md 增加构建前检查", "Add a pre-build check to AGENTS.md")}
              </h3>
              <p className="sub">
                {l(
                  "来源：示例会话 14:32 · 2 次纠正、1 次工具失败。预计影响：下次少一次来回。成本：$0（示例）。风险：只改现有说明文件，不碰权限/沙箱/hooks。",
                  "Source: sample session 14:32 · 2 corrections, 1 tool failure. Expected effect: one fewer round trip. Cost: $0 (sample). Risk: only the existing instruction file; no permissions/sandbox/hooks.",
                )}
              </p>
            </div>
            <CodeBlock
              label={l("改动对比", "Change comparison")}
              code={"--- a/AGENTS.md\n+++ b/AGENTS.md\n@@\n+- 修改后先运行项目检查，再报告完成。\n"}
            />
            {/* §5.1.4: the sample must depict the apply → undo cycle (no model, no cost). */}
            <div className="stack-sm">
              <strong className="small">{l("应用 → 撤销 演示（不调模型、不花钱）", "Apply → undo demo (no model, no cost)")}</strong>
              <ol className="step-list">
                <li>
                  <span className="badge badge-outline">1</span>
                  <span>
                    {l(
                      "待看：只显示卡片与 diff，不写入任何文件。",
                      "Inbox: the card and diff are shown; nothing is written.",
                    )}
                  </span>
                </li>
                <li>
                  <span className="badge badge-accent">2</span>
                  <span>
                    {l(
                      "点“应用”：先创建快照，再写入 AGENTS.md（下一次会话生效）。",
                      "Apply: a snapshot is created first, then AGENTS.md is written (takes effect next session).",
                    )}
                  </span>
                </li>
                <li>
                  <span className="badge badge-dashed">3</span>
                  <span>
                    {l(
                      "点“撤销”：按快照 1 分钟内恢复到应用前，逐字节还原。",
                      "Revert: restores the pre-apply snapshot within a minute, byte-for-byte.",
                    )}
                  </span>
                </li>
              </ol>
            </div>
            <p className="sub">
              {l(
                "真实建议会先显示发送预览、预计成本与快照；应用后可随时撤销。",
                "Real suggestions show a send preview, estimated cost and snapshot first; every apply can be reverted.",
              )}
            </p>
          </div>
        </Modal>
      ) : null}
    </div>
  );
}
