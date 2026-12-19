import {geography,subjectsForRegion,editions as bookEditions} from "./pack-options";
import { PackDirectory } from "./pack-directory";
import { ExamImport } from "./exam-import";
import React, { useState } from "react";
import { APISettingsDialog } from "./api-settings";
import { Modal } from "./design";
import { useEscapeBack } from "./navigation";
import { Progress } from "./prep";
import {
  base,
  request,
  query,
  useData,
  useAction,
  Field,
  Form,
  Load,
  Words,
  values,
} from "./shared";

function Connection({ onOpen }) {
  return (
    <section className="api-entry">
      <div>
        <h2>连接模型服务</h2>
        <p>配置服务商，开启试卷识图、备课与题目分析。</p>
      </div>
      <button className="primary" onClick={onOpen}>打开 API 设置</button>
    </section>
  );
}
export function Packs({ opened, subject, rates }) {
  const packScope = subject ? encodeURIComponent(subject) : "onboarding";
  const jobStorageKey = "tutoros:pack-job:" + packScope;
  const inputStorageKey = "tutoros:pack-input:" + packScope;
  const a = useAction(),
    [catalog, set] = useState(null),
    [job, setJob] = useState(()=>Number(sessionStorage.getItem(jobStorageKey))||null),
    [region,setRegion]=useState(""),[tier,setTier]=useState("standard"),
    [finished, setFinished] = useState(false),
    [generated, setGenerated] = useState(null),
    [packRequest,setPackRequest]=useState(()=>{try{return JSON.parse(sessionStorage.getItem(inputStorageKey)||"null")}catch{return null}}),
    [listRevision,refreshList]=useState(0), [removing,setRemoving]=useState(null),
    installed = useData("/packs",listRevision);
  const templates=useData("/rule-templates"), blank=React.useRef(null);
  const [directory,setDirectory]=useState(null), [selectedUnits,selectUnits]=useState(null);
  const [confirmationUnits,selectConfirmation]=useState(null);
  const prices = useData(!subject && !rates ? "/system/usage" : null);
  const costRates = rates ?? prices.data?.settings;
  const directoryRevision=React.useRef(0);
  function resetDirectory() {
    directoryRevision.current++;
    setDirectory(null); selectUnits(null);
  }
  const enable = async (path, body) => {
    const r = await request(path, "POST", body);
    await opened(r.subject_id);
    return "学科包已启用";
  };
  return (
    <section>
      <h2>启用学科</h2>
      <button onClick={()=>blank.current.showModal()}>创建空白学科</button><dialog ref={blank} className="blank-subject"><h2>创建空白学科</h2><Form action={d=>a.run(async()=>{const result=await enable("/packs/blank",values(d));blank.current?.close();return result})}>
        <Field label="学科名称"><input name="name" required maxLength={40}/></Field><Field label="继承底座"><select name="base_card_id" defaultValue="generic" key={!!templates.data}>{templates.data?.map(t=><option key={t.id} value={t.id}>{t.name}</option>)}</select></Field><button type="button" onClick={()=>blank.current.close()}>取消</button><button className="primary" disabled={a.busy}>创建学科</button></Form>{a.notice}</dialog>
      <h3>官方精选</h3>
      <div className="actions">
        {[
          ["english", "英语"],
          ["math", "数学"],
        ].map(([id, name]) => (
          <button
            key={id}
            disabled={a.busy}
            onClick={() => a.run(() => enable("/packs/official/" + id))}
          >
            启用{name}
          </button>
        ))}
      </div>
      <details>
        <summary>在线学科包目录</summary>
        <button
          disabled={a.busy}
          onClick={() =>
            a.run(async () => set(await request("/packs/catalog")))
          }
        >
          拉取在线目录
        </button>
        {catalog?.message && <p className="api-notice" role="status">{catalog.message}</p>}
        {(Array.isArray(catalog) ? catalog : catalog?.packs)?.map((p) => (
          <p key={p.id + p.version}>
            {p.name} · {p.version}{" "}
            <button
              disabled={a.busy}
              onClick={() =>
                a.run(() =>
                  enable(
                    "/packs/catalog/" +
                      encodeURIComponent(p.id) +
                      "/" +
                      encodeURIComponent(p.version) +
                      "/install",
                  ),
                )
              }
            >
              安装
            </button>
          </p>
        ))}
      </details>
      <details>
        <summary>AI 生成学科包</summary>
        <div hidden={generated?.needs_confirmation}>
        <Form action={(d) => a.run(async () => {
          const input={...values(d),selected_units:tier==="light"?null:selectedUnits};setPackRequest(input);sessionStorage.setItem(inputStorageKey,JSON.stringify({...input,material:""}));
          const result = await request("/packs/professor", "POST", input);
          setFinished(false);
          setGenerated(null);
          sessionStorage.setItem(jobStorageKey,String(result.job_id));setJob(result.job_id);
        })}>
          <Field label="地区"><input name="region" list="pack-regions" value={region} onChange={e=>{setRegion(e.target.value);resetDirectory()}} required placeholder="省份和城市" maxLength={40}/><datalist id="pack-regions">{geography.map(v=><option key={v} value={v}/>)}</datalist></Field>
          <Field label="学段">
            <input onChange={resetDirectory} name="stage" list="pack-stages" defaultValue="初中" required maxLength={40}/><datalist id="pack-stages">{["幼儿园","小学","初中","高中","大学"].map(v=><option key={v} value={v}/>)}</datalist>
          </Field>
          <Field label="学科"><input onChange={resetDirectory} name="subject" list="pack-subjects" required placeholder="选择或输入学科" maxLength={40} /><datalist id="pack-subjects">{subjectsForRegion(region).map(v=><option key={v} value={v}/>)}</datalist></Field>
          <Field label="教材版本"><input onChange={resetDirectory} name="edition" placeholder="选择版本或填写实际教材" list="pack-editions" required maxLength={40} /><datalist id="pack-editions">{bookEditions.map(v=><option key={v} value={v}/>)}</datalist></Field>
          <Field label="本次册次（1–2 册）"><input onChange={resetDirectory} name="volumes" placeholder="如七年级上册、七年级下册" required maxLength={100}/></Field>
          <Field label="生成规模"><select name="tier" value={tier} onChange={e=>setTier(e.target.value)}>
            <option value="light">轻量 · 完整目录与学科规范</option><option value="standard">标准 · 首批单元</option><option value="deep">深度 · 逐个所选单元</option></select></Field>
          <button type="button" disabled={a.busy} onClick={e=>{const data=values(new FormData(e.currentTarget.form));a.run(async()=>{
            const revision=directoryRevision.current;
            const r=await request("/packs/book-directory","POST",data);
            if(revision!==directoryRevision.current)return;
            setDirectory(r);selectUnits(null);
          })}}>查看本机目录并选择单元</button>
          {directory && Object.keys(directory.sources).length > 0 && <details><summary>教材目录来源</summary><ul>
            {Object.entries(directory.sources).map(([label,url])=><li key={label}><a href={url} target="_blank" rel="noreferrer">{label}</a></li>)}
          </ul><p>目录用于核对单元名称，考点为教学建议。</p></details>}
          <PackDirectory directory={directory} tier={tier} selected={selectedUnits} onChange={selectUnits} rates={costRates}/>
          <details><summary>粘贴教材参考</summary>
            <Field label="单元目录或教学要求"><textarea name="material" maxLength={12000} /></Field>
          </details>
          <button className="primary" disabled={a.busy || Boolean(job && !finished) || (tier!=="light" && selectedUnits?.length===0)}>生成学科包</button>
        </Form>
        {a.notice}
        </div>
        {job && !finished && <button onClick={()=>a.run(()=>request("/packs/jobs/"+job+"/cancel","POST"))}>取消生成</button>}
        {!generated?.needs_confirmation && <Progress key={job} job={job} pack onDone={event => {
          setFinished(true);sessionStorage.removeItem(jobStorageKey);
          if (event.status === "done") a.run(async () => {const result=await request("/packs/professor/" + job);setGenerated(result);if(result.needs_confirmation)selectConfirmation(null)});
        }} />}
        {generated?.needs_confirmation && <section><h3>请核对教材目录</h3>
          <PackDirectory directory={generated.directory} tier={packRequest?.tier || "standard"}
            selected={confirmationUnits} onChange={selectConfirmation} rates={costRates}/>
          <div className="actions">
            <button type="button" disabled={a.busy} onClick={()=>{setJob(null);setGenerated(null)}}>返回调整</button>
            <button className="primary" disabled={a.busy||!packRequest||confirmationUnits?.length===0} onClick={()=>a.run(async()=>{
              const result=await request("/packs/professor","POST",{
                ...packRequest,selected_units:confirmationUnits,approved_profile:generated.profile});
              setGenerated(null);setFinished(false);sessionStorage.setItem(jobStorageKey,String(result.job_id));setJob(result.job_id);
            })}>确认目录并生成</button>
          </div>
        </section>}
        {generated && !generated.needs_confirmation && <div className="pack-result">
          <p>{generated.books} 册教材 · {generated.modules} 个模块 · {generated.templates} 套模板 · {generated.methods} 张方法卡 · {generated.cards} 张知识卡 · {generated.questions||0} 道入库题</p>
          {generated.template_origin && <p>组卷模板来源：{generated.template_origin}</p>}
          {generated.gaps?.map(g=><p key={g} role="alert">{g}</p>)}<p>可在学科知识库用实际教材目录校准。</p>
          {!!generated.incomplete?.length&&<button disabled={a.busy} onClick={()=>a.run(async()=>{
            const r=await request("/library/"+generated.subject_id+"/slices","POST",{units:generated.incomplete,mode:"all",tier:packRequest?.tier==="deep"?"deep":"standard"});
            sessionStorage.setItem("tutoros:slices:"+generated.subject_id,String(r.job_id));
            await opened(generated.subject_id);return "待补单元已进入后台";
          })}>仅重试未达标单元</button>}
          <button className="primary" disabled={a.busy} onClick={() => a.run(() => opened(generated.subject_id))}>打开新学科</button>
        </div>}
      </details>
      <details>
        <summary>导入本地 ZIP</summary>
        <Form
          action={(d) => a.run(() => enable("/packs/import", d.get("zip")))}
        >
          <Field label="学科包 ZIP">
            <input required type="file" name="zip" accept=".zip" />
          </Field>
          <button disabled={a.busy}>导入并启用</button>
        </Form>
      </details>
      {!!installed.data?.installed.length && (
        <details>
          <summary>已安装版本</summary>
          {installed.data.installed.map((p) => (
            <p key={p.id + p.version}>
              {p.name} · {p.version}{" "}
              {p.active ? (
                "使用中"
              ) : (
                <button
                  onClick={() =>
                    a.run(() =>
                      enable("/packs/activate", {
                        id: p.id,
                        version: p.version,
                        subject_id: p.subject_id,
                      }),
                    )
                  }
                >
                  启用版本
                </button>
              )}
              <button onClick={()=>setRemoving(p)}>移除此版本</button>
            </p>
          ))}
        </details>
      )}
      {a.notice}
      {removing && <Modal label="从已安装版本移除？" onClose={()=>setRemoving(null)}>
        <p>{removing.name} · {removing.version}。历史试卷、题目和手工卡片会保留。</p>
        <button onClick={()=>setRemoving(null)}>取消</button><button disabled={a.busy} onClick={()=>a.run(async()=>{
          await request("/packs/remove","POST",{id:removing.id,version:removing.version,subject_id:removing.subject_id,confirmed:true});
          setRemoving(null);refreshList(n=>n+1);return "已移除学科包版本";
        })}>确认移除</button></Modal>}
    </section>
  );
}
export function Setup({ opened }) {
  const [step, set] = useState(1),
    [apiOpen, setApiOpen] = useState(false),
    [variant, V] = useState(false),
    demo = useData(step === "demo" ? "/demo/paper" : null),
    ex = useData(
      step === "demo"
        ? "/demo/locked-example?size=" + (variant ? "variant" : "original")
        : null,
    ),
    fb = useData(step === "demo" ? "/demo/feedback" : null);
  useEscapeBack(step !== 1, () => set(1));
  if (step === "demo")
    return (
      <>
        <h1>内置样例 · 只读演示库</h1>
        <section>
          <Load state={demo} />
          <h2>{demo.data?.material.title}</h2>
          <p>{ex.data?.stem}</p>
          <img width="270" alt="样例原图" src={base + "/demo/figure"} />
          <p>{ex.data?.answer}</p>
          <button onClick={() => V(!variant)}>体验锁图换题</button>
          {demo.data && <Words path="/demo/word" title={demo.data.material.title} />}
          <p>{fb.data?.text}</p>
        </section>
        <button onClick={() => set(1)}>返回连接设置</button>{" "}
        <button onClick={() => set(2)}>启用我的学科</button>
      </>
    );
  return (
    <>
      <div className="setup-steps" aria-label="设置进度"><span aria-current={step===1?"step":undefined}>01　连接服务</span><i/><span aria-current={step===2?"step":undefined}>02　选择学科</span></div>
      <h1>{step === 1 ? "首次使用 · 第一步" : "首次使用 · 第二步"}</h1>
      <ExamImport />
      {step === 1 ? (
        <>
          <Connection onOpen={() => setApiOpen(true)} />
          <button onClick={() => set(2)}>离线选择学科</button>
          {apiOpen && <APISettingsDialog onClose={() => setApiOpen(false)} onSaved={() => set(2)} />}
          <button onClick={() => set("demo")}>
            暂没有 Key？先逛逛内置样例
          </button>
        </>
      ) : (
        <Packs opened={opened} />
      )}
    </>
  );
}

const backupKinds = {
  daily: "自动备份", before_restore: "恢复前", before_update: "更新前",
  before_migration: "升级前", manual: "手动备份", other: "备份",
};

function backupLabel(backup) {
  return [
    new Date(backup.modified_at).toLocaleString("zh-CN", {hour12: false}),
    backupKinds[backup.kind],
    Math.max(1, Math.ceil(backup.bytes / 1024)) + " KB",
  ].join(" · ");
}

function SnapshotControls({revision, refreshed}) {
  const mode = useData("/system/data-mode");
  const sand = mode.data?.sandbox;
  const backups = useData(sand === false ? "/system/backups" : null, revision);
  const [selected, choose] = useState("");
  const [confirming, confirmChange] = useState(false);
  const [restored, setRestored] = useState(false);
  const action = useAction();
  const backup = backups.data?.find(row => row.filename === selected);
  const title = sand ? "清空体验数据？" : "恢复这份备份？";
  function apply() {
    action.run(async () => {
      if (sand) {
        await request("/system/sandbox/reset", "POST", {confirmed:true});
        history.replaceState(null, "", "#home");
        location.reload();
      } else {
        await request("/system/backups/restore", "POST", {filename:backup.filename, confirmed:true});
        confirmChange(false);
        choose("");
        setRestored(true);
        refreshed();
      }
    });
  }
  return <div className="snapshot-controls">
    <Load state={mode} />
    {sand === true && <button type="button" onClick={() => confirmChange(true)}>一键还原为全新空白状态</button>}
    {sand === false && <>
      <h3>从最近自动备份恢复</h3>
      <Load state={backups} />
      {backups.data?.length > 0 && <div className="snapshot-pick">
        <Field label="选择备份">
          <select value={selected} onChange={e => choose(e.target.value)}>
            <option value="">按时间选择</option>
            {backups.data.map(row => <option key={row.filename} value={row.filename}>{backupLabel(row)}</option>)}
          </select>
        </Field>
        <button type="button" disabled={!backup || restored} onClick={() => confirmChange(true)}>恢复所选备份</button>
      </div>}
      {backups.data?.length === 0 && <p>暂无可恢复的备份。</p>}
      {restored && <div className="actions" role="status">
        <span>数据已恢复，恢复前的记录已备份。</span>
        <button type="button" onClick={() => location.reload()}>刷新页面</button>
      </div>}
    </>}
    {confirming && <Modal label={title} className="snapshot-confirm" onClose={() => confirmChange(false)} dismissible={!action.busy}>
      <h2>{title}</h2>
      <p>{sand
        ? "这会清空当前测试数据和本机测试 API 密钥，然后回到首次使用引导。"
        : "当前教学数据将被替换。TutorOS 会先保存一份当前数据库备份。"}</p>
      {!sand && backup && <p>{backupLabel(backup)}</p>}
      {action.notice}
      <div className="actions">
        <button type="button" autoFocus disabled={action.busy} onClick={() => confirmChange(false)}>取消</button>
        <button type="button" className="snapshot-commit" disabled={action.busy || (!sand && !backup)} onClick={apply}>
          {sand ? "确认清空并返回引导" : "确认恢复"}
        </button>
      </div>
    </Modal>}
  </div>;
}

export function Settings({ opened, onOpenApiSettings, subject }) {
  const a = useAction(),
    [seq, R] = useState(0),
    [manifest, M] = useState(null),
    [restore, S] = useState(null);
  const usage = useData("/system/usage", seq),
    update = useData("/system/update", seq);
  const supervised = update.data?.supervised === true;
  return (
    <>
      <h1>系统设置与数据安全中心</h1>
      <Connection onOpen={onOpenApiSettings} />
      <section>
        <h2>更新中心</h2>
        <Load state={update} />
        <p>当前版本 {update.data?.version}</p>
        {update.data && !supervised && (
          <p className="muted">当前为标准运行模式，在线更新与本地补丁安装仅在 v3 便携启动器托管模式下可用。</p>
        )}
        <button
          disabled={a.busy}
          onClick={() => a.run(async () => M(await request("/system/release")))}
        >
          检查更新
        </button>
        {manifest && (
          <p>
            发布版本 {manifest.version}　{manifest.changelog?.join("、")}{" "}
            {supervised && (
              <button
                disabled={a.busy || manifest.requires_full_package}
                onClick={() =>
                  a.run(async () => {
                    await request("/system/update/online", "POST");
                    return "更新已就绪，正在重启";
                  })
                }
              >
                安装更新并重启
              </button>
            )}
          </p>
        )}
        {supervised && <details>
          <summary>导入本地补丁</summary>
          <Form
            action={(d) =>
              a.run(async () => {
                await request(
                  "/system/update/local?" +
                    query({
                      version: d.get("version"),
                      min_runtime_version: d.get("minimum"),
                      sha256: d.get("hash"),
                    }),
                  "POST",
                  d.get("zip"),
                );
                return "补丁已校验，正在重启";
              })
            }
          >
            <Field label="本地补丁 ZIP">
              <input required name="zip" type="file" accept=".zip" />
            </Field>
            {[
              ["version", "发布版本", manifest?.version],
              ["minimum", "最低版本要求", manifest?.min_runtime_version],
              ["hash", "发布者校验码", manifest?.patch_sha256],
            ].map(([n, l, v]) => (
              <Field key={n + v} label={l}>
                <input required name={n} defaultValue={v || ""} />
              </Field>
            ))}
            <button disabled={a.busy}>校验补丁并重启</button>
          </Form>
        </details>}
      </section>
      <section>
        <h2>教学数据与备份</h2>
        <div className="actions">
          <a download href={base + "/system/data/export"}>
            导出全部教学数据 ZIP
          </a>
          <a download href={base + "/system/diagnostics"}>
            导出问题排查包
          </a>
          <button
            disabled={a.busy}
            onClick={() =>
              a.run(async () => {
                await request("/system/backups", "POST");
                R(seq + 1);
                return "备份已保存";
              })
            }
          >
            立即备份
          </button>
        </div>
        <SnapshotControls revision={seq} refreshed={() => R(n => n + 1)} />
        {supervised ? (
          <>
            <Form
              action={(d) =>
                a.run(async () => {
                  S(null);
                  S(await request("/system/data/inspect", "POST", d.get("zip")));
                })
              }
            >
              <Field label="恢复教学数据 ZIP">
                <input
                  type="file"
                  required
                  accept=".zip"
                  name="zip"
                  onChange={() => S(null)}
                />
              </Field>
              <button disabled={a.busy}>检查恢复包</button>
            </Form>
            {restore && (
              <p>
                文件已通过检查。重启后载入该备份。{" "}
                <button
                  onClick={() =>
                    a.run(async () => {
                      await request("/system/data/restore", "POST", {
                        token: restore.token,
                        sha256: restore.sha256,
                      });
                      return "恢复已安排，正在重启";
                    })
                  }
                >
                  备份当前数据并确认恢复
                </button>
              </p>
            )}
          </>
        ) : (
          update.data && (
            <p className="muted">迁移包整库恢复仅在 v3 便携托管模式下可用（当前可使用上方自动备份恢复或导出备份）。</p>
          )
        )}
      </section>
      <section>
        <h2>模型用量与费用</h2>
        <Load state={usage} />
        {usage.data && (
          <>
            <p>
              今日 {usage.data.day.calls} 次（{usage.data.day.prompt_tokens + usage.data.day.completion_tokens} Token） · 累计 {usage.data.total.calls} 次（{usage.data.total.prompt_tokens + usage.data.total.completion_tokens} Token） · 本月调用 {usage.data.month.calls ?? 0} 次 · 预估费用{" "}
              {usage.data.month.estimated_cny == null
                ? "待设置费率"
                : "¥" + usage.data.month.estimated_cny.toFixed(4)}{" "}
              {usage.data.month.limit_reached ? "已达到本月提醒额度" : ""}
            </p>
            <Form
              action={(d) =>
                a.run(async () => {
                  await request(
                    "/system/cost-settings",
                    "PUT",
                    Object.fromEntries(
                      [...d].map(([k, v]) => [k, v === "" ? null : Number(v)]),
                    ),
                  );
                  R(seq + 1);
                  return "费用设置已保存";
                })
              }
            >
              {[
                ["input_per_million_cny", "每百万输入 Token 单价（元）"],
                ["output_per_million_cny", "每百万输出 Token 单价（元）"],
                ["monthly_limit_cny", "每月费用提醒（元）"],
                ["daily_limit_cny", "每日费用提醒（元）"],
              ].map(([k, l]) => (
                <Field label={l} key={k}>
                  <input
                    name={k}
                    type="number"
                    min="0"
                    step="any"
                    defaultValue={usage.data.settings[k] ?? ""}
                  />
                </Field>
              ))}
              <button disabled={a.busy}>保存费用设置</button>
            </Form>
          </>
        )}
      </section>
      {a.notice}
      <Packs opened={opened} subject={subject} rates={usage.data?.settings} />
    </>
  );
}
