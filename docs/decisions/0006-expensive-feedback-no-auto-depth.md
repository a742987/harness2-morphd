# ADR-0006: "expensive" feedback does not invent an automatic depth reduction

**Status:** accepted

## Context

PRD §5.9 lists feedback reasons 有用/没用/太侵入/太贵/不对/已知 and says feedback may only
adjust triage/frequency/filtering ("反馈只用于调整 triage/频率/筛选，不用于训练模型"). It
defines no behavior for "太贵" (`expensive`) beyond recording. An earlier reading considered
auto-reducing analysis depth or switching to a local model after expensive feedback — that
would be an invented, hard-to-explain automatic model/pipeline switch, and it changes cost
and quality semantics the user has to control explicitly.

## Decision

`expensive` feedback is recorded and folded into the down-ranking counts like other negative
reasons. No automatic analysis-depth reduction, model downgrade or local-model switch is
performed for it. The cost signal stays visible in the Budget/History pages where the user
can change depth/models/presets deliberately in the UI.

## Consequences

- Feedback effects stay within the PRD's declared levers (triage, frequency, filter), which
  keeps "我为什么看到这条建议" explainable.
- Users who want cheaper analysis have explicit controls (深度为高级选项、本地预设、预算上限).
- If a future PRD wants cost-adaptive depth, it must define the policy and evidence here
  first — the code must not diverge silently.
