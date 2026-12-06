import { api, downloadModel, megabytes } from "../api";
import type { Preset, ProbeResult, Provider, Retrieval } from "../types";

const KINDS = ["embedding", "rerank"] as const;
type Kind = (typeof KINDS)[number];

export type KindDraft = { provider: Provider; preset: string; url: string; model: string; apiKey: string; dimensions: number; queryPrefix: string };
export type RetrievalDraft = Record<Kind, KindDraft>;

const LABELS: Record<Kind, string> = { embedding: "语义向量", rerank: "重排" };
export const PROVIDER_LABELS = { local: "本地模型", api: "云端服务", off: "关闭" } as const;
const CUSTOM = "custom";

function presetOf(presets: Preset[], kind: Kind, url: string, model: string) {
  return presets.find((preset) => preset[kind]?.url === url && preset[kind]?.model === model)?.id ?? CUSTOM;
}

function hostOf(url: string) {
  try {
    return new URL(url.trim()).host.toLowerCase();
  } catch {
    return "";
  }
}

function localModelOf(current: Retrieval, kind: Kind, selected: string) {
  const id = selected || current.local.defaults[kind];
  return current.local.models.find((model) => model.id === id);
}

/** The form's starting point: what is configured now, or local models for a machine that has none yet. */
export function draftOf(current: Retrieval, preferLocal = false): RetrievalDraft {
  const draft = {} as RetrievalDraft;
  for (const kind of KINDS) {
    const now = current[kind];
    const provider = preferLocal && now.provider === "off" ? "local" : now.provider;
    draft[kind] = {
      provider,
      preset: presetOf(current.presets, kind, now.url, now.model),
      url: now.url,
      model: provider === "local" && now.provider !== "local" ? current.local.defaults[kind] : now.model,
      apiKey: "",
      dimensions: now.dimensions,
      queryPrefix: now.query_prefix
    };
  }
  return draft;
}

export type ApplyStep = { label: string; done?: number; total?: number };
export type ApplyResult = { retrieval: Retrieval; probe: ProbeResult | null; rerankSkipped: boolean };

/**
 * Fetch what a local choice needs, time this machine when the local embedding model is new to it, then save.
 * With `autoRerank` a local rerank too slow here is turned off instead of saved.
 */
export async function applyRetrieval(current: Retrieval, draft: RetrievalDraft, step: (step: ApplyStep) => void, autoRerank = false): Promise<ApplyResult> {
  const local = (kind: Kind) => draft[kind].provider === "local";
  const model = (kind: Kind) => localModelOf(current, kind, draft[kind].model);
  let probe: ProbeResult | null = null;
  const fetchModel = async (kind: Kind) => {
    const wanted = model(kind);
    if (!wanted || wanted.installed) return;
    await downloadModel(wanted.id, (job) => step({ label: `正在下载${wanted.name}`, done: job.done, total: job.total || wanted.size }));
  };
  if (local("embedding")) {
    await fetchModel("embedding");
    if (current.embedding.provider !== "local" || current.local.device === "auto") {
      step({ label: "正在测试这台电脑运行本地模型的速度（约一分钟）" });
      probe = await api.probe();
    }
  }
  const localRerank = local("rerank");
  const rerankSkipped = localRerank && autoRerank && Boolean(probe && !probe.rerank_ok);
  if (localRerank && !rerankSkipped) await fetchModel("rerank");
  step({ label: "正在保存设置" });
  const section = (kind: Kind) => {
    const item = draft[kind];
    if (item.provider === "off" || (kind === "rerank" && rerankSkipped)) return { provider: "off" };
    if (item.provider === "local") return { provider: "local", model: model(kind)?.id ?? current.local.defaults[kind] };
    return {
      provider: "api", url: item.url.trim(), model: item.model.trim(),
      ...(item.apiKey ? { api_key: item.apiKey.trim() } : {}),
      ...(kind === "embedding" ? { dimensions: Number(item.dimensions) || 0, query_prefix: item.queryPrefix } : {})
    };
  };
  const retrieval = await api.setRetrieval({ embedding: section("embedding"), rerank: section("rerank") });
  return { retrieval, probe, rerankSkipped };
}

type Props = { current: Retrieval; draft: RetrievalDraft; onChange: (draft: RetrievalDraft) => void; disabled?: boolean };

/** Each kind: local model, a cloud service (a preset or any URL and key), or off. */
export function RetrievalForm({ current, draft, onChange, disabled = false }: Props) {
  const set = (kind: Kind, values: Partial<KindDraft>) => onChange({ ...draft, [kind]: { ...draft[kind], ...values } });
  const presetValues = (kind: Kind, id: string): Partial<KindDraft> => {
    const preset = current.presets.find((candidate) => candidate.id === id)?.[kind];
    if (!preset) return { preset: CUSTOM };
    return { preset: id, url: preset.url, model: preset.model, dimensions: "dimensions" in preset ? preset.dimensions : 0,
      queryPrefix: "query_prefix" in preset ? preset.query_prefix ?? "" : "" };
  };
  const selectProvider = (kind: Kind, provider: Provider, firstPreset: string) => {
    if (provider === "local") {
      set(kind, { provider, model: current.local.defaults[kind] });
    } else if (provider === "api") {
      const { provider: savedProvider, url, model } = current[kind];
      const fields = savedProvider === "api" ? { preset: presetOf(current.presets, kind, url, model), url, model } : presetValues(kind, firstPreset);
      set(kind, { provider, ...fields });
    } else {
      set(kind, { provider });
    }
  };
  return (
    <div className="retrieval-form">
      {KINDS.map((kind) => {
        const item = draft[kind];
        const presets = current.presets.filter((preset) => preset[kind]);
        const localModel = localModelOf(current, kind, item.model);
        // A saved key is offered only to the service it was saved for.
        const hasKey = current[kind].provider === "api" && current[kind].has_key && hostOf(item.url) === hostOf(current[kind].url);
        return (
          <fieldset className="field-group" key={kind} disabled={disabled}>
            <legend>{LABELS[kind]}</legend>
            <div className="segmented" role="radiogroup" aria-label={LABELS[kind]}>
              {(["local", "api", "off"] as Provider[]).map((provider) => (
                <label key={provider} className={item.provider === provider ? "active" : ""}>
                  <input type="radio" name={`${kind}-provider`} checked={item.provider === provider}
                    onChange={() => selectProvider(kind, provider, presets[0]?.id ?? CUSTOM)} />
                  {PROVIDER_LABELS[provider]}
                </label>
              ))}
            </div>
            {item.provider === "local" && localModel ? (
              <small className="muted">
                {localModel.name}，{megabytes(localModel.size)}{localModel.installed ? "，已下载" : "，保存时下载"}；在本机运行，不用 Key
              </small>
            ) : null}
            {item.provider === "off" ? (
              <small className="muted">{kind === "embedding" ? "只按关键词搜索，也不会提醒以前聊过的相关内容" : "搜索结果按关键词和语义的综合得分排序"}</small>
            ) : null}
            {item.provider === "api" ? (
              <>
                <label className="field">
                  <span>服务</span>
                  <select className="input" value={item.preset} onChange={(event) => set(kind, presetValues(kind, event.target.value))}>
                    {presets.map((preset) => <option key={preset.id} value={preset.id}>{preset.name}</option>)}
                    <option value={CUSTOM}>自定义（OpenAI 兼容接口）</option>
                  </select>
                </label>
                {item.preset === CUSTOM ? (
                  <>
                    <label className="field">
                      <span>接口地址</span>
                      <input className="input mono" value={item.url} onChange={(event) => set(kind, { url: event.target.value })}
                        placeholder={kind === "embedding" ? "https://…/v1/embeddings" : "https://…/v1/rerank"} required />
                    </label>
                    <label className="field">
                      <span>模型</span>
                      <input className="input mono" value={item.model} onChange={(event) => set(kind, { model: event.target.value })} required />
                    </label>
                    {kind === "embedding" ? (
                      <label className="field">
                        <span>向量维度</span>
                        <input className="input mono" type="number" min={0} value={item.dimensions} onChange={(event) => set(kind, { dimensions: Number(event.target.value) })} />
                        <small>填 0 用模型的默认维度</small>
                      </label>
                    ) : null}
                  </>
                ) : null}
                <label className="field">
                  <span>API Key</span>
                  <input className="input mono" type="password" value={item.apiKey} autoComplete="off"
                    placeholder={hasKey ? "已保存，留空则保持不变" : ""}
                    onChange={(event) => set(kind, { apiKey: event.target.value })}
                    required={!hasKey} />
                </label>
              </>
            ) : null}
          </fieldset>
        );
      })}
    </div>
  );
}

/** One line on where applying stands: what it is doing and, for a download, how far it got. */
export function ApplyProgress({ step }: { step: ApplyStep | null }) {
  if (!step) return null;
  const share = step.total ? Math.min(100, Math.round(((step.done ?? 0) / step.total) * 100)) : null;
  return (
    <div className="apply-progress" role="status">
      <span>{step.label}{share === null ? "…" : `：${megabytes(step.done)} / ${megabytes(step.total)}`}</span>
      {share === null ? null : <progress max={100} value={share} />}
    </div>
  );
}
