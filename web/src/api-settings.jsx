import React, { useRef, useState } from "react";
import { Modal } from "./design";
import { Field, Load, request, useData, usePreview } from "./shared";

const endpoint = "/system/api-settings";
const slots = [
  ["vision", "试卷识图与解析"],
  ["text", "备课与题目分析"],
];
const recommended = {
  Qwen: ["首选", "可分别选择识图和备课模型，额度以服务商控制台为准。"],
  Ark: ["第二推荐", "支持选择模型或填写已开通的推理接入点。"],
  DeepSeek: ["进阶", "理科推理强 · 需充值 · 不支持识图"],
};

function draftFor(id, providers) {
  return { provider: id, model: providers[id].models[0]?.id ?? "", key: "", base_url: "" };
}

function Link({ href, children, className }) {
  return <a href={href} target="_blank" rel="noreferrer" className={className}>{children} <span aria-hidden="true">↗</span></a>;
}

export function APISettingsDialog({ onClose, onSaved }) {
  const state = useData(endpoint);
  return state.data
    ? <SettingsForm initial={state.data} onClose={onClose} onSaved={onSaved} />
    : <Modal label="API 设置" className="api-dialog api-dialog-loading" onClose={onClose}>
        <div className="api-dialog-title"><h2>API 设置</h2><button aria-label="关闭 API 设置" onClick={onClose}>×</button></div>
        <Load state={state} />
      </Modal>;
}

function SettingsForm({ initial, onClose, onSaved }) {
  const preview = usePreview();
  const { providers, default_provider: defaultProvider } = initial;
  const [shared, setShared] = useState(initial.shared);
  const [active, setActive] = useState("vision");
  const [drafts, setDrafts] = useState(() => {
    const seed = draftFor(defaultProvider, providers);
    return {
      text: { ...seed, ...initial.text },
      vision: { ...seed, ...initial.vision },
    };
  });
  const [remoteModels, setRemoteModels] = useState({});
  const previousSplit = useRef(!initial.shared);
  const lock = useRef(false);
  const [pending, setPending] = useState("");
  const [notice, setNotice] = useState(null);
  const currentSlot = shared ? "text" : active;
  const draft = drafts[currentSlot], provider = providers[draft.provider];
  const model = provider.models.find(item => item.id === draft.model);
  const original = initial[currentSlot];
  const existingKey = original?.provider === draft.provider
    && (draft.provider !== "Custom" || original.base_url === draft.base_url.trim().replace(/\/+$/, ""));
  const intl = draft.provider === "OpenAI" || draft.provider === "Gemini";
  const recommendation = recommended[draft.provider];
  const arkCustom = draft.provider === "Ark" && !model;

  function edit(changes) {
    setNotice(null);
    setDrafts(old => ({ ...old, [currentSlot]: { ...old[currentSlot], ...changes } }));
  }

  function toggleSharing(checked) {
    if (!checked && !previousSplit.current) {
      setDrafts(old => ({ ...old, vision: { ...old.text } }));
      previousSplit.current = true;
    }
    if (checked) setActive("vision");
    setShared(checked);
    setNotice(null);
  }

  async function run(label, action) {
    if (lock.current) return;
    lock.current = true;
    setPending(label);
    setNotice(null);
    try {
      const result = await action();
      if (result?.message) setNotice({ text: result.message });
    } catch (err) {
      setNotice({ text: err.message, error: true });
    } finally {
      lock.current = false;
      setPending("");
    }
  }

  function test(vision) {
    const slot = shared ? "text" : vision ? "vision" : active;
    const { provider, model, key, base_url } = drafts[slot];
    run(vision ? "正在检验识图…" : "正在测试连接…", () =>
      preview.run(endpoint + (vision ? "/test-vision" : "/test-connection"),
        { provider, model, key, base_url, slot }),
    );
  }

  function save(event) {
    event.preventDefault();
    run("正在保存…", async () => {
      const slot = ({ provider, model, key, base_url }) => ({ provider, model, key, base_url });
      await request(endpoint, "PUT", {
        shared, text: slot(drafts.text), vision: shared ? null : slot(drafts.vision),
      });
      window.dispatchEvent(new CustomEvent("tutoros-toast", { detail: { text: "API 设置已保存" } }));
      onSaved?.();
      onClose();
    });
  }

  return (
    <Modal label="API 设置" className="api-dialog" dismissible={!pending} onClose={onClose}>
      <form onSubmit={save} className="api-dialog-form">
        <div className="api-dialog-title">
          <h2>API 设置</h2>
          <div className="api-test-actions">{preview.button}
            <button type="button" disabled={!!pending} onClick={() => test(false)}>测试连接</button>
            <button type="button" disabled={!!pending} onClick={() => test(true)}>检验识图</button>
          </div>
          <button type="button" className="api-close" aria-label="关闭 API 设置" disabled={!!pending} onClick={onClose}>×</button>
        </div>
        {(pending || notice || initial.configuration_error) && (
          <p className="api-notice" role={!pending && (notice?.error || (!notice && initial.configuration_error)) ? "alert" : "status"}>
            {pending || notice?.text || initial.configuration_error}
          </p>
        )}
        <div className="api-dialog-body">
          <aside className="api-slots">
            <div role="group" aria-label="配置用途" className="api-slot-options">
              {slots.map(([id, title], index) =>
                <button key={id} type="button" aria-pressed={active === id} disabled={!!pending}
                  onClick={() => { setActive(id); setNotice(null); }}>
                  <span aria-hidden="true">0{index + 1}</span>{title}
                </button>,
              )}
            </div>
            <label className="api-sharing">
              <input type="checkbox" role="switch" checked={shared} disabled={!!pending}
                onChange={event => toggleSharing(event.target.checked)} />
              <span>两项共用同一配置</span>
            </label>
          </aside>
          <div className="api-slot-content">
            <fieldset disabled={!!pending} className="api-fields">
              <Field label="服务商">
                <select value={draft.provider} onChange={event => edit(draftFor(event.target.value, providers))}>
                  {Object.entries(providers).map(([id, item]) => <option key={id} value={id}>{item.name}</option>)}
                </select>
              </Field>
              {recommendation && <p className="api-provider-note"><span className="api-badge">{recommendation[0]}</span>{recommendation[1]}</p>}
              {intl && <p className="api-provider-note">需特定网络环境 · <Link href={provider.key_url}>官方密钥入口</Link></p>}
              {draft.provider === "Custom" ? (
                <>
                  <Field label="接口地址（Base URL）">
                    <input type="url" value={draft.base_url} maxLength={2048} placeholder="https://example.com/v1"
                      onChange={event => edit({ base_url: event.target.value })} />
                  </Field>
                  {/^http:\/\//i.test(draft.base_url.trim()) && (
                    <p className="api-provider-note" role="status">
                      内网安全提醒：当前使用明文 http:// 地址，仅建议用于本机或可信内网代理，请勿向公网地址明文传输 API Key。
                    </p>
                  )}
                  <Field label="自定义模型名称">
                    <input value={draft.model} maxLength={200} onChange={event => edit({ model: event.target.value })} />
                  </Field>
                </>
              ) : (
                <>
                  <Field label="模型">
                    <select value={arkCustom ? "endpoint" : draft.model}
                      onChange={event => edit({ model: event.target.value === "endpoint" ? "" : event.target.value })}>
                      {!model && !arkCustom && <option value={draft.model}>{draft.model}</option>}
                      {(remoteModels[draft.provider] || []).filter(id=>!provider.models.some(item=>item.id===id)).map(id=><option key={id} value={id}>{id}</option>)}
                      {provider.models.map(item => <option value={item.id} key={item.id}>{item.name}</option>)}
                      {draft.provider === "Ark" && <option value="endpoint">使用自定义推理接入点</option>}
                    </select>
                  </Field>
                  {["DeepSeek","OpenAI"].includes(draft.provider) && <button type="button" onClick={()=>run("正在读取模型…",async()=>{
                    const result=await request("/system/api-settings/models","POST",{...draft,slot:currentSlot});
                    setRemoteModels(old=>({...old,[draft.provider]:result.models}));
                    return {message:result.models.length ? "模型列表已更新。" : "服务商返回空列表，请手动填写模型名称。"};
                  })}>读取可用模型</button>}
                  {["DeepSeek","OpenAI"].includes(draft.provider) && <Field label="手动填写模型名称"><input value={draft.model} onChange={e=>edit({model:e.target.value})}/></Field>}
                  {arkCustom && <Field label="模型接入点 ID">
                    <input value={draft.model} maxLength={200} placeholder="ep-…" onChange={event => edit({ model: event.target.value })} />
                  </Field>}
                  {draft.provider === "Ark" && <p className="api-provider-note">使用自定义推理接入点时，请填写以 <code>ep-</code> 开头的接入点 ID。</p>}
                  <div className="api-model-meta">
                    {model && <span className="api-badge" data-vision={model.vision}>
                      {model.vision ? "支持识别图片" : "不支持识图"}
                    </span>}
                    {model && draft.provider === "DeepSeek" && model.id === "deepseek-v4-pro" &&
                      <span className="api-badge">理科推理强</span>}
                    <Link href={provider.catalog}>官方目录</Link>
                  </div>
                </>
              )}
              <Field label="API Key（密钥）">
                <input type="password" autoComplete="off" spellCheck={false} value={draft.key}
                  placeholder={existingKey ? "已保存密钥，留空继续使用" : "粘贴服务商提供的密钥"}
                  onChange={event => edit({ key: event.target.value })} />
              </Field>
            </fieldset>
            <details className="api-help">
              <summary>查看当前平台模型清单、用途与识图支持</summary>
              {provider.models.length ? <ul className="api-model-list">
                {provider.models.map(item => <li key={item.id}>
                  <strong>{item.name}</strong>
                  <span>{item.use}</span>
                  <span>{item.vision ? "支持识图" : "不支持识图"}</span>
                </li>)}
              </ul> : <p>请查看接口服务商的模型清单，填写模型名称后可检验识图。</p>}
              {provider.catalog && <Link href={provider.catalog}>官方完整目录</Link>}
            </details>
            <details className="api-help">
              <summary>去哪里获取 API Key？</summary>
              <div className="api-key-links">
                <Link className="api-link-pill" href={providers.Qwen.key_url}>百炼</Link>
                <Link className="api-link-pill" href={providers.Ark.key_url}>火山方舟</Link>
                <Link className="api-link-pill" href={providers.DeepSeek.key_url}>DeepSeek</Link>
                <Link className="api-link-pill" href={providers.Kimi.key_url}>Kimi</Link>
              </div>
              <ol>
                <li>打开服务商页面，登录并按提示开通服务。</li>
                <li>在密钥页面创建 API Key，复制完整密钥。</li>
                <li>粘贴到上方，测试连接，再保存设置。</li>
              </ol>
              <p>使用百炼时，可在模型用量页开启 <Link href="https://help.aliyun.com/zh/model-studio/new-free-quota">免费额度用完即停</Link>（安心模式）。</p>
            </details>
            <details className="api-help">
              <summary>不知道选哪个？按学科推荐</summary>
              <dl className="api-subjects">
                <div><dt>免费试用</dt><dd>百炼或火山方舟，额度以服务商控制台为准。</dd></div>
                <div><dt>语文与英语</dt><dd>百炼或 Kimi，适合长文阅读与素材整理。</dd></div>
                <div><dt>数学与理科</dt><dd>DeepSeek V4 Pro 做推理，另选百炼或豆包负责识图。</dd></div>
              </dl>
            </details>
          </div>
        </div>
        <div className="api-dialog-footer">
          <p>设置和密钥仅加密保存在本机</p>
          <button type="submit" className="primary" disabled={!!pending}>保存设置</button>
        </div>
      </form>
    </Modal>
  );
}
