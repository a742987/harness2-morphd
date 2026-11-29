import type { Lang } from "./types";

// PRD §7.3: internal identifiers (state-machine strings, end reasons) must never leak
// into primary copy. These maps give every job/session state and end reason a
// bilingual, plain-language label. Kept in a pure module so i18n parity is testable.
export interface BiLabel {
  zh: string;
  en: string;
}

export const JOB_STATE_LABELS: Record<string, BiLabel> = {
  recorded: { zh: "已记录", en: "Recorded" },
  queued: { zh: "已入队", en: "Queued" },
  triaging: { zh: "判断中", en: "Triaging" },
  analyzing: { zh: "分析中", en: "Analyzing" },
  proposing: { zh: "生成建议中", en: "Proposing" },
  composing: { zh: "合成中", en: "Composing" },
  scanning: { zh: "安全检查中", en: "Safety-scanning" },
  analyzed: { zh: "已分析", en: "Analyzed" },
  applied: { zh: "已应用", en: "Applied" },
  needs_apply: { zh: "待看", en: "Needs review" },
  trial: { zh: "试用中", en: "In trial" },
  kept: { zh: "已保留", en: "Kept" },
  reverted: { zh: "已撤销", en: "Reverted" },
  done: { zh: "已完成", en: "Done" },
  noop: { zh: "无需调整", en: "No change" },
  paused: { zh: "已暂停", en: "Paused" },
  disabled: { zh: "学习已关", en: "Learning off" },
  project_disabled: { zh: "项目已禁用", en: "Project disabled" },
  sensitive_project: { zh: "敏感项目", en: "Sensitive" },
  needs_confirm: { zh: "等待确认", en: "Needs confirm" },
  failed: { zh: "失败", en: "Failed" },
  canceled: { zh: "已取消", en: "Canceled" },
};

export const END_REASON_LABELS: Record<string, BiLabel> = {
  user_exit: { zh: "用户退出", en: "User exited" },
  process_exit: { zh: "进程退出", en: "Process exit" },
  session_end: { zh: "会话结束", en: "Session ended" },
  idle_timeout: { zh: "空闲超时", en: "Idle timeout" },
  crash: { zh: "异常退出", en: "Crash" },
  canceled: { zh: "已取消", en: "Canceled" },
  completed: { zh: "正常完成", en: "Completed" },
  error: { zh: "出错结束", en: "Ended with error" },
};

export function labelFor(
  map: Record<string, BiLabel>,
  value: string,
  lang: Lang,
): string {
  return map[value]?.[lang] || value;
}
