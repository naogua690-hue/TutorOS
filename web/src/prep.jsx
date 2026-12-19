import { OutlinePDF, TypstExport } from "./typst-export";
import { ExamImport } from "./exam-import";
import {BatchJobProgressPanel, ExamOutputs, PaperDraft, batchRequest} from "./batch-job-progress";
import {LedgerRow,statusLabel,jobMessage} from "./job-labels";
import React, { useEffect, useState } from "react";
import { useEscapeBack } from "./navigation";
import {
  base,
  query,
  request,
  useAction,
  useData,
  Form,
  Field,
  Load,
  Words,
} from "./shared";

import {Segments} from "./design";
import {Formula} from "./formula";
import {PaperPreview} from "./paper-preview";
import { ManualEdit } from "./manual";
import { WrongVariantsPanel } from "./wrong-variants";

const packStages = ["学科画像与教材目录", "学科宪法、模板与方法卡", "首批核心知识卡"];

function formatElapsed(e) {
  if (!e) return "";
  if (e.stage === "queued" && e.status === "queued") return "排队中";
  if (e.step_elapsed_ms != null) {
    const ms = Number(e.step_elapsed_ms);
    if (!Number.isFinite(ms) || ms < 1000) return "< 1 秒";
    const sec = Math.round(ms / 1000);
    if (sec < 60) return sec + " 秒";
    const m = Math.floor(sec / 60), s = sec % 60;
    return s ? `${m} 分 ${s} 秒` : `${m} 分钟`;
  }
  const sec = Number(e.elapsed_seconds);
  if (!Number.isFinite(sec) || sec <= 0 || sec < 1) return "< 1 秒";
  const whole = Math.round(sec);
  if (whole < 60) return whole + " 秒";
  const m = Math.floor(whole / 60), s = whole % 60;
  return s ? `${m} 分 ${s} 秒` : `${m} 分钟`;
}

export function Progress({ job, onDone, onProgress, pack = false }) {
  const [events, E] = useState([]),
    [network, N] = useState(""),
    [cancelling, setCancelling] = useState(false);
  useEffect(() => {
    if (!job) return;
    let active = true;
    E([]);
    N("");
    setCancelling(false);
    const stream = new EventSource(base + "/jobs/" + job + "/events");
    stream.addEventListener("progress", (evt) => {
      if (!active) return;
      const d = JSON.parse(evt.data);
      N("");
      onProgress?.(d);
      E((old) => {
        const updated = d.completed_step
          ? old.map((item) =>
              item.step_id != null && item.step_id === d.completed_step.step_id
                ? { ...item, step_elapsed_ms: d.completed_step.step_elapsed_ms }
                : item,
            )
          : old;
        return [...updated, d];
      });
      if (["done", "failed", "cancelled"].includes(d.status)) {
        stream.close();
        onDone(d);
      }
    });
    stream.onerror = () => {
      if (active) N("进度连接中断，正在重连…");
    };
    return () => {
      active = false;
      stream.close();
    };
  }, [job]);
  if (pack && job) {
    const latest = events.at(-1);
    const current = Math.max(0, ...events.map(event => Number(event.progress?.match(/^(\d)\/3 /)?.[1] || 0)));
    const done = latest?.status === "done";
    const failed = ["failed", "cancelled"].includes(latest?.status);
    const complete = done ? 3 : Math.max(0, current - 1);
    const elapsedText = latest ? formatElapsed(latest) : "";
    return <div className="pack-progress">
      <progress max={3} value={complete} aria-label="学科包生成进度" />
      <ol>{packStages.map((label, index) => <li key={label}
        data-complete={index < complete}
        aria-current={!done && current === index + 1 ? "step" : undefined}>{label}</li>)}</ol>
      <p role={failed ? "alert" : "status"}>{network || (done ? "学科包已生成" :
        failed ? jobMessage(latest.error, latest.progress) :
        current ? packStages[current - 1] + "生成中…" : "等待后台开始…")}{elapsedText ? ` · 已用时 ${elapsedText}` : ""}</p>
    </div>;
  }
  return job ? (
    <section>
      <div className="pe-heading">
        <h2>任务 #{job} · 实时进度</h2>
        {!["done","cancelled","failed"].includes(events.at(-1)?.status)&&<button type="button" disabled={cancelling} onClick={()=>{
          setCancelling(true);
          request("/jobs/"+job+"/cancel","POST").catch(e=>{setCancelling(false);N(e.message);});
        }}>{cancelling ? "正在停止…" : "停止 / 取消任务"}</button>}
      </div>
      <ol className="progress-steps" aria-live="polite">
        {events.map((e, i) => (
          <li key={i}>
            {statusLabel(e.stage)}　{jobMessage(e.error,e.progress)}{" "}
            <small>{formatElapsed(e)}</small>
          </li>
        ))}
      </ol>
      {network && <p role="status">{network}</p>}
    </section>
  ) : null;
}

function Paper({ id, subject, seq, start, refresh, busyJob, onSaved, openRequest }) {
  const params = { subject_id: subject },
    path = "/prep/papers/" + id,
    detail = useData(path + "?" + query({ ...params, history: true }), seq),
    list = useData(path + "/slots?" + query(params), seq),
    a = useAction(),
    [person, P] = useState(""),
    [changes, setChanges] = useState({});
  const material = detail.data?.result?.material,
    meta = list.data,
    people = useData("/students?subject_id=" + subject),
    active = meta?.current;
  const personId = person || meta?.people?.[0];
  const paperRef = React.useRef(null);
  const lastScroll = React.useRef(0);
  React.useLayoutEffect(() => {
    if (!openRequest || openRequest === lastScroll.current || !detail.data || !meta || !paperRef.current) return;
    lastScroll.current = openRequest;
    for (let node = paperRef.current; node; node = node.parentElement) node.scrollTop = 0;
    paperRef.current.querySelectorAll(".preview-scroll, .outline").forEach(node => { node.scrollTop = 0; });
    window.scrollTo({top: 0, behavior: "instant"});
  }, [openRequest, detail.data, meta]);
  async function swap(slot, reason) {
    const r = await request(path + "/swap", "POST", {
      subject_id: subject,
      version: detail.data.version,
      slot_id: slot.slot_id,
      reason_hint: reason,
      session_id: meta.session_id,
    });
    start(r.job_id, id);
  }
  if (material?.paper && meta?.current) return <section ref={paperRef}>
    <PaperDraft paper={id} subject={subject} title={material.title} onSaved={onSaved}/>
  </section>;
  return (
    <section ref={paperRef}>
      <h2>
        稿号 #{id}　{material?.title}
      </h2>
      <Load state={detail} />
      <Load state={list} />
      {material && (
        <>
          {material.quality_findings?.length > 0 && <details>
            <summary>卷面待核对（{material.quality_findings.length}）</summary>
            <ul>{material.quality_findings.map((note, i) => <li key={i}>{note}</li>)}</ul>
          </details>}
          {Object.values(material.release_errors || {}).map((s, i) => (
            <p role="alert" key={i}>
              {String(s)}
            </p>
          ))}
          {meta && (
            <details>
              <summary>模型调用记录</summary>
              <p>
                原卷 #{meta.root_job_id} ·{" "}
                {meta.requests
                  ? meta.requests.length + " 次请求"
                  : "此历史稿未留存完整账本"}
              </p>
              {meta.requests?.map((r, i) => (
                <LedgerRow key={i} row={r} index={i}/>
              ))}
              {meta.swap_job_id && <p>独立换题任务 #{meta.swap_job_id}</p>}
            </details>
          )}
          {active && (
            <>
              {meta.people?.length > 0 && (
                <Field label="下载对象">
                  <select value={personId} onChange={(e) => P(+e.target.value)}>
                    {meta.people.map((p) => (
                      <option key={p} value={p}>
                        {people.data?.find((s) => s.id === p)?.name || "#" + p}
                      </option>
                    ))}
                  </select>
                </Field>
              )}
              {!detail.data.result.confirmed_at && (
                <button
                  disabled={a.busy || busyJob}
                  onClick={() =>
                    a.run(async () => {
                      await request(
                        path + "/confirm?" + query(params),
                        "POST",
                        { version: detail.data.version },
                      );
                      refresh();
                      return "备课已确认";
                    })
                  }
                >
                  {meta.session_id ? "采用为本课备课" : "确认本稿"}
                </button>
              )}
              <Words
                title={material.title || "备课材料"} path={path + "/word"}
                body={changes.layout ? {...changes.layout, version:detail.data.version} : undefined}
                invalid={changes.invalid || Boolean(material.release_errors?.length)}
                ident={id}
                params={{
                  ...params,
                  person: personId,
                  revision: meta.prep_revision,
                }}
              />
            </>
          )}
          {material.chapters?.map((ch, i) => (
            <details key={i}>
              <summary>{ch.title || "章节 " + (i + 1)}</summary>
              {ch.blocks?.map((b, j) => (
                <div key={j}>
                  <p>
                    {b.title || b.type}　{b.instruction || b.text || ""}
                  </p>
                  {active &&
                    subject === "english" &&
                    b.type === "题库" &&
                    b.questions?.length < b.count &&
                    !b.passage_count &&
                    b.qtypes?.some((t) => ["choice", "fill"].includes(t)) && (
                      <ManualEdit
                        id={id}
                        detail={detail.data}
                        meta={meta}
                        chapter={i}
                        block={j}
                        position={b.questions.length}
                        types={b.qtypes.filter((t) =>
                          ["choice", "fill"].includes(t),
                        )}
                        onSaved={onSaved}
                      />
                    )}
                </div>
              ))}
            </details>
          ))}
          {meta?.slots?.length>0 && <PaperPreview key={id+"-"+detail.data.version} slots={meta.slots} material={material}
            onChange={setChanges} active={active} busy={a.busy || busyJob}
            onSave={layout=>a.run(async()=>{
              const r=await request(path+"/layout?"+query(params),"POST",{...layout,version:detail.data.version});
              onSaved(r.job_id);
              return "已保存为新版";
            })} render={(s,i)=>(
            <article key={s.slot_id}>
              <h3>{s.passage ? "整篇题组" : "第 " + (i + 1) + " 题"}</h3>
              {s.questions[0]?.passage_body && (
                <p>{s.questions[0].passage_body}</p>
              )}
              {s.questions.map((q, j) => (
                <div key={j}>
                  {q.payload?.source_tier && (
                    <span
                      className="source-tag"
                      data-kind={q.payload.source_tier === "bank" ? "bank" : "ai"}
                    >
                      {{
                        bank: "原库真题",
                        locked: "AI 题 · 母题变式",
                        original: "AI 题",
                      }[q.payload.source_tier] || q.payload.source_tier}
                    </span>
                  )}
                  <p><Formula>{q.stem}</Formula></p>
                  {q.options?.map((v, k) => (
                    <div key={k}>
                      {String.fromCharCode(65 + k)}. <Formula>{v}</Formula>
                    </div>
                  ))}
                  {q.payload?.content?.map((part,k)=>{
                    if(part.type==="math" || part.type==="text")return <p key={k}><Formula>{part.type==="math"?"$"+part.source+"$":part.text}</Formula></p>;
                    return part.asset_id && <img key={k} width="200" alt={part.alt||"题图"} src={base+path+"/figure?"+query({subject_id:subject,slot_id:s.slot_id,asset_id:part.asset_id})}/>;
                  })}
                  <details>
                    <summary>答案与解析</summary>
                    <p>
                      <Formula>{[q.answers?.join("、"),q.explanation].filter(Boolean).join("　")}</Formula>
                    </p>
                  </details>
                  {active && q.stem && !material.paper_kind && (
                    <ManualEdit
                      id={id}
                      detail={detail.data}
                      meta={meta}
                      question={q}
                      subject={subject}
                      slotId={s.slot_id}
                      chapter={+s.slot_id.split(":")[0]}
                      block={+s.slot_id.split(":")[1]}
                      position={+s.slot_id.split(":")[2] + j}
                      onSaved={onSaved}
                    />
                  )}
                </div>
              ))}
              {active && (
                <div className="actions">
                  <button
                    disabled={busyJob || a.busy}
                    onClick={() => a.run(() => swap(s, "new"))}
                  >
                    {s.passage ? "换同考点整篇" : "换同考点新题"}
                  </button>
                  {subject === "math" && (
                    <button
                      disabled={!s.locked || busyJob || a.busy}
                      onClick={() => a.run(() => swap(s, "locked"))}
                    >
                      锁定原图只改数
                    </button>
                  )}
                </div>
              )}
            </article>
          )}/>}
        </>
      )}
      {a.notice}
    </section>
  );
}

function SpecSummary({subject, card, template, scope}) {
  const [spec,set] = useState(null);
  const brief = card.brief.trim();
  useEffect(() => {
    let active = true;
    set(null);
    if (!brief && !scope && !template) return;
    const timer = setTimeout(async () => {
      try {
        const data = await batchRequest("/api/v1/prep/spec-preview", {
          subject_id:subject, brief:brief || "按模板和单元生成练习", paper_mode:card.paper_mode,
          template:template || undefined, unit:scope ? JSON.parse(scope) : undefined,
        });
        if (active) set(data);
      } catch { if (active) set({note:"提交时核对卷面规格"}); }
    }, 400);
    return () => {active = false; clearTimeout(timer);};
  }, [brief,subject,card.paper_mode,template,scope]);
  if (!spec || spec.note) return <small>{spec?.note || "填写要求后显示题量和分值"}</small>;
  return <details className="spec-summary">
    <summary>{spec.sections.length} 个大题 · {spec.count} 题 · {spec.total} 分</summary>
    {spec.sections.map((s,i)=><p key={i}>{s.title}　{s.count} 题，共 {s.score} 分</p>)}
  </details>;
}

function createBatchPaper(id, prepUnit) {
  return { id, exam_title: "", paper_mode: "custom", brief: prepUnit ? "围绕" + prepUnit.title + "出题" : "",
    source_mode:"prefer", model:"" };
}

export function Prep({ subject, cart = [], clearCart, compose, prepUnit }) {
  const storageKey = "tutoros:batch-exam:" + subject;
  const [batchJobs, setBatchJobs] = useState({});
  const nextBatchCardId = React.useRef(2);
  const [batchPapers, setBatchPapers] = useState(() => [createBatchPaper(1, prepUnit)]);
  const addBatchPaper = () => setBatchPapers(old => [...old, createBatchPaper(nextBatchCardId.current++)]);
  const updateBatchPaper = (id, patch) => setBatchPapers(old => old.map(card => card.id === id ? { ...card, ...patch } : card));
  const removeBatchPaper = id => setBatchPapers(old => old.length > 1 ? old.filter(card => card.id !== id) : old);
  const batchJob = batchJobs[subject] || localStorage.getItem(storageKey);
  const forgetJob = React.useCallback(id => {
    if (localStorage.getItem(storageKey) === id) localStorage.removeItem(storageKey);
    setBatchJobs(old => old[subject] === id ? {...old, [subject]: null} : old);
  }, [storageKey, subject]);
  const [seq, R] = useState(0),
    [selected, S] = useState(null),
    [openRequest, setOpenRequest] = useState(0);
  const shelfKey = "tutoros:prep-jobs:" + subject;
  const [shelf, setShelf] = useState(() => {
    try {
      const saved = JSON.parse(localStorage.getItem(shelfKey));
      if (Array.isArray(saved?.jobs)) return saved;
    } catch {}
    return {jobs: [], focus: null};
  });
  const navigation = React.useRef(0);
  const submit = useAction();
  const [cooldown, setCooldown] = useState(false);
  const cooldownUntil = React.useRef(0);
  useEffect(() => {
    try { localStorage.setItem(shelfKey, JSON.stringify(shelf)); } catch {}
  }, [shelfKey, shelf]);
  useEffect(() => {
    if (!cooldown) return;
    const timer = setTimeout(() => setCooldown(false), Math.max(0, cooldownUntil.current - Date.now()));
    return () => clearTimeout(timer);
  }, [cooldown]);
  const [trash, T] = useState(false),
    [checked, C] = useState([]),
    [locked,setLocked]=useState(false),
    [menu,setMenu]=useState(null),
    a = useAction();
  const paths=useData("/prep/paths?subject_id="+subject);
  const [chosenPath,setPath]=useState("");
  const generalSubject = !["english", "math"].includes(subject);
  const [formMode, setFormMode] = useState(prepUnit ? "template" : "quick");
  const [scope, setScope] = useState(prepUnit ? JSON.stringify(prepUnit) : "");
  const [template, setTemplate] = useState("");
  const [attach, setAttach] = useState(false);
  const visiblePaths=paths.data ? ["general", ...paths.data.filter(p=>p==="manual")] : [];
  const path=chosenPath||visiblePaths[0];
  const schedule=useData(path==="manual" || (generalSubject && attach)?"/sessions?subject_id="+subject:null,seq);
  const config=useData(generalSubject ? "/library/"+subject+"/pack-settings" : null);
  const directory=useData(generalSubject ? "/library/"+subject+"/tree" : null);
  const modules=useData(generalSubject ? "/library/"+subject+"/modules" : null);
  const presets = config.data?.assessments || {};
  const bookOptions = (directory.data || []).flatMap(version => Object.entries(version.books)
    .filter(([book]) => book !== "学科考点")
    .map(([book, units]) => ({book, units, version:version.title})));
  const [sid,setSid]=useState("");
  const currentSession=schedule.data?.find(s=>String(s.id)===sid);
  const savedOutline=useData(currentSession?"/sessions/"+sid+"/preparations?subject_id="+subject:null,seq);
  const recent = useData(
      "/prep/recent?" + query({ subject_id: subject, archived: trash }),
      seq,
    ),
    history = useData(
      "/prep/papers?" + query({ subject_id: subject, limit: 200 }),
      seq,
    );
  const [variantStudent, setVariantStudent] = useState("");
  const students = useData("/students?subject_id=" + subject),
    refresh = () => R((r) => r + 1);
  function focus(id) {
    navigation.current++;
    setShelf(old => ({...old, focus: id}));
  }
  function start(id, parent = null, summary = "", status = "queued", fingerprint) {
    navigation.current++;
    setShelf(old => {
      const existing = old.jobs.find(j => j.id === id);
      const item = existing || {id, parent, summary: (summary || "").slice(0, 40), status};
      return {...old, jobs: existing ? old.jobs : [...old.jobs, item], focus: id,
        last: fingerprint ? {fingerprint, id} : old.last};
    });
  }
  function updateStatus(id, status) {
    setShelf(old => {
      const item = old.jobs.find(j => j.id === id);
      if (!item || !["queued","running"].includes(item.status) || item.status === status ||
          (item.status === "running" && status === "queued")) return old;
      const jobs = old.jobs.map(j => j.id === id ? {...j, status} : j);
      const finished = jobs.filter(j => j.id !== old.focus && !["queued","running"].includes(j.status));
      const expired = new Set(finished.slice(0, -12).map(j => j.id));
      return {...old, jobs: jobs.filter(j => !expired.has(j.id))};
    });
  }
  const focused = shelf.jobs.find(j => j.id === shelf.focus);
  const backgroundIds = shelf.jobs.filter(j => j !== focused && ["queued","running"].includes(j.status))
    .map(j => j.id).join(",");
  useEffect(() => {
    if (!backgroundIds) return;
    let active = true, timer;
    async function poll() {
      await Promise.all(backgroundIds.split(",").map(async value => {
        const id = Number(value);
        try {
          const {status} = await request("/jobs/" + id);
          if (!active) return;
          updateStatus(id, status);
          if (!["queued","running"].includes(status)) refresh();
        } catch (error) {
          if (active && error.status === 404) setShelf(old => ({...old, jobs: old.jobs.filter(j => j.id !== id)}));
        }
      }));
      if (active) timer = setTimeout(poll, 2500);
    }
    poll();
    return () => { active = false; clearTimeout(timer); };
  }, [backgroundIds]);
  const streamNavigation = React.useRef(0);
  async function finish(evt) {
    const item = focused;
    if (!item || !["queued","running"].includes(item.status)) return;
    updateStatus(item.id, evt.status);
    refresh();
    if (evt.status !== "done" || navigation.current !== streamNavigation.current) return;
    const at = navigation.current;
    let target = item.id;
    if (item.parent) {
      target = item.parent;
      try {
        const ids = await request("/prep/papers?" + query({subject_id: subject, limit: 200}));
        target = ids.find(x => x.parent_id === item.parent)?.job_id || target;
      } catch {}
    }
    if (navigation.current === at) { setOpenRequest(0); S(target); }
  }
  React.useLayoutEffect(() => { streamNavigation.current = navigation.current; }, [focused?.id]);
  function openPaper(id) {
    navigation.current++;
    S(id);
    setOpenRequest(n => n + 1);
  }
  function open(row) {
    if (row.status === "done") openPaper(row.id);
    else start(row.id, null, row.title || row.brief, row.status);
  }
  useEffect(()=>{
    if(!menu)return;
    const close=()=>setMenu(null);
    window.addEventListener("click",close);window.addEventListener("resize",close);
    return ()=>{window.removeEventListener("click",close);window.removeEventListener("resize",close);};
  },[menu]);
  useEscapeBack(Boolean(menu), () => setMenu(null), 1);
  useEscapeBack(Boolean(selected || focused || trash), () => {
    if (selected) S(null);
    else if (focused) focus(null);
    else { T(false); C([]); }
  });
  const archive = async (ids, value) => {
    const done=[];
    try {
      for(const id of ids) {
    await request(
      "/prep/papers/" +
        id +
        "/archived?" +
        query({ subject_id: subject, archived: value }),
      "PUT",
    );
      done.push(id);
      }
    } finally {
      if(done.includes(selected))S(null);
      C(old=>old.filter(id=>!done.includes(id)));refresh();
    }
    return (value?"已作废 ":"已恢复 ")+done.length+" 份备课";

  };
  function row(item, nested = false) {
    return (
      <article key={item.id} onContextMenu={e=>{e.preventDefault();e.stopPropagation();setMenu({item,x:Math.max(8,Math.min(e.clientX,innerWidth-180)),y:Math.max(8,Math.min(e.clientY,innerHeight-110))});}}>
        {(!item.adopted || trash) && (
          <input
            type="checkbox"
            aria-label={"选择稿件 #" + item.id}
            checked={checked.includes(item.id)}
            onChange={(e) =>
              C(
                e.target.checked
                  ? [...checked, item.id]
                  : checked.filter((x) => x !== item.id),
              )
            }
          />
        )}
        <strong>
          {item.title || item.brief || "备课"} #{item.id}
        </strong>
        <p>
          {item.state} · {item.material_date} {item.students}
        </p>
        <div className="actions">
          <button onClick={() => open(item)}>打开 #{item.id}</button>
          {(!item.adopted || trash) && (
            <button
              disabled={a.busy}
              onClick={() => a.run(() => archive([item.id], !trash))}
            >
              {trash ? "恢复" : "作废"}
            </button>
          )}
        </div>
        {!nested && !!item.versions?.length && (
          <details>
            <summary>版本历史（{item.versions.length}）</summary>
            {item.versions.map((x) => row(x, true))}
          </details>
        )}
      </article>
    );
  }
  const paper = selected && (<Paper
          key={selected}
          id={selected}
          subject={subject}
          seq={seq}
          start={start}
          refresh={refresh}
          busyJob={shelf.jobs.some(j => j.parent === selected && ["queued","running"].includes(j.status))}
          openRequest={openRequest}
          onSaved={(i) => {
            S(i);
            refresh();
          }}
        />);
  return (
    <>
      <h1>备课与组卷</h1>
      {openRequest > 0 && paper}
      {menu && <div className="context-menu" role="menu" style={{left:menu.x,top:menu.y}}>
        <button role="menuitem" onClick={()=>open(menu.item)}>打开稿件</button>
        {(!menu.item.adopted||trash) && <button role="menuitem" onClick={()=>a.run(()=>archive([menu.item.id],!trash))}>{trash?"恢复稿件":"作废稿件"}</button>}
      </div>}
      <section>
        <h2>新建试卷</h2>
        <Load state={paths}/>{visiblePaths.length>1&&<Segments label="备课路径" value={path} onChange={setPath} items={visiblePaths.map(p=>[p,{general:"组卷",manual:"手工提纲"}[p]])}/>}
        {paths.data && !visiblePaths.length && <p>请选择智能组卷出题，或在学科知识库启用卷型。</p>}
        {path==="manual"&&<><Field label="关联课次"><select value={sid} onChange={e=>setSid(e.target.value)}><option value="">选择课次</option>{schedule.data?.map(s=><option key={s.id} value={s.id}>{s.session_date} · 课次 #{s.id}</option>)}</select></Field>
          {!schedule.data?.length&&<p>请在学生档案中先安排课次。</p>}
          {savedOutline.data?.blocks?.manual_notes&&<><p>{savedOutline.data.blocks.manual_notes}</p>
            <OutlinePDF subject={subject} sid={sid} notes={savedOutline.data.blocks.manual_notes} /></>}
          {currentSession?.status==="planned"&&<OutlineEditor key={subject+sid} subject={subject} sid={sid} save={async notes=>{await request("/sessions/"+sid+"/manual-preparation","POST",{subject_id:subject,notes,expected_revision:currentSession.revision});refresh();}}/>}</>}
        {path==="general"&&<Form
          action={(data) =>
            submit.run(async () => {
              if (Date.now() < cooldownUntil.current) return;
              const baseBody = {
                subject_id: subject,
                students: data.get("student") ? [+data.get("student")] : [],
              };
              if (generalSubject) {
                if (formMode === "template" && template) baseBody.template = template;
                if (scope) baseBody.unit = JSON.parse(scope);
                if (data.get("session")) baseBody.session_id = +data.get("session");
              }
              const papers = batchPapers.map((card, index) => {
                const brief = card.brief.trim() || (baseBody.template || baseBody.unit ? "按模板和单元生成练习" : "");
                if (!brief) throw Error('请填写第 ' + (index + 1) + ' 份试卷的要求。');
                const exam_title = card.exam_title.trim() || (card.paper_mode === "full" ? "综合试卷" : "专项练习");
                const paper = {...baseBody, exam_title, brief, preview_first:true, paper_mode:card.paper_mode,
                  source_mode:card.source_mode, model:card.model || undefined};
                if (subject === "math") {
                  paper.math_format = card.paper_mode === "full" ? "full" : "short";
                  paper.math_sources = card.source_mode === "only" ? ["bank"] :
                    card.source_mode === "new" ? ["original"] : locked ? ["bank","locked","original"] : ["bank","original"];
                }
                return paper;
              });
              const result = await batchRequest("/api/exams/batch-generate", {papers});
              localStorage.setItem(storageKey, result.job_id);
              setBatchJobs(old => ({...old, [subject]:result.job_id}));
              cooldownUntil.current = Date.now() + 1500;
              setCooldown(true);
              refresh();
              requestAnimationFrame(()=>document.querySelector(".paper-progress")?.scrollIntoView({block:"start"}));
            })
          }
        >
            <div className="batch-paper-list" aria-label="组卷要求">
              {batchPapers.map((card, index) => (
                <div className="batch-paper-card" key={card.id} role="group" aria-label={`第 ${index + 1} 份试卷`}>
                  {batchPapers.length > 1 && <div className="batch-paper-head">
                    <strong className="batch-paper-index">第 {index + 1} 份试卷</strong>
                    {batchPapers.length > 1 && (
                      <button
                        type="button"
                        className="batch-remove-btn"
                        aria-label={`删除第 ${index + 1} 份试卷`}
                        onClick={() => removeBatchPaper(card.id)}
                      >
                        删除
                      </button>
                    )}
                  </div>}
                  <div className="batch-paper-body">
                    <Field label="这份卷子怎么出">
                      <textarea
                        required={!generalSubject || (!scope && (!template || formMode === "quick"))}
                        autoFocus={index === 0 && compose}
                        rows={3}
                        maxLength={6000}
                        value={card.brief}
                        onChange={e => updateBatchPaper(card.id, { brief: e.target.value })}
                        placeholder={subject === "english" ? "例如，九年级，阅读理解 12 题每题 2 分，完形 10 题，不要作文" : "填写年级、考点、题型和数量"}
                      />
                    </Field>
                    <div className="paper-spec-line">
                      <Segments label="卷型" value={card.paper_mode}
                        onChange={paper_mode=>updateBatchPaper(card.id,{paper_mode})}
                        items={[["custom","自选专项"],["full","完整套卷"]]}/>
                      <SpecSummary subject={subject} card={card} template={formMode==="template" ? template : ""}
                        scope={generalSubject ? scope : ""}/>
                    </div>
                    <Segments label="题源" value={card.source_mode}
                      onChange={source_mode=>updateBatchPaper(card.id,{source_mode})}
                      items={[["prefer","题库优先"],["only","仅用题库"],["new","全部新出"]]}/>
                    <details>
                      <summary>卷头与模型</summary>
                      <div className="batch-paper-top">
                        <Field label="试卷标题"><input type="text" maxLength={160} value={card.exam_title}
                          onChange={e=>updateBatchPaper(card.id,{exam_title:e.target.value})}
                          placeholder="可留空，出卷后也能改"/></Field>
                        {card.source_mode !== "only" && <Field label="生成模型"><select value={card.model}
                          onChange={e=>updateBatchPaper(card.id,{model:e.target.value})}>
                          <option value="">跟随 API 设置</option>
                          <option value="deepseek-v4-flash">DeepSeek V4 Flash</option>
                          <option value="deepseek-v4-pro">DeepSeek V4 Pro</option>
                        </select>
                        {card.model === "deepseek-v4-pro" && card.paper_mode === "full" && (
                          <small className="hint">整卷或常规出题推荐 Flash（更快更稳）；Pro 建议仅用于 1–2 道理科压轴题。</small>
                        )}</Field>}
                      </div>
                    </details>
                  </div>
                </div>
              ))}
              <div className="batch-paper-actions">
                <button type="button" className="batch-add-btn" onClick={addBatchPaper}>+ 再加一份（批量）</button>
              </div>
            </div>
          {generalSubject && <details open={!!prepUnit}><summary>教材、单元与模板</summary>
            <Segments label="出题方式" value={formMode} onChange={setFormMode}
              items={[["quick", "一句话出题"], ["template", "模板与单元"]]} />
            {(formMode === "template" || scope) && <Field label="范围">
              <select value={scope} onChange={event => setScope(event.target.value)}>
                <option value="">按文字要求</option>
                {!!modules.data?.length && <optgroup label="知识模块">
                  {modules.data.map(module => <option key={module.id}
                    value={JSON.stringify({title: module.name, module: module.id})}>{module.name}</option>)}
                </optgroup>}
                {bookOptions.map(({book, units, version}) => <optgroup key={version+book} label={book}>
                  {units.map(unit => <option key={unit.title}
                    value={JSON.stringify({title: unit.title, book, version})}>{unit.title}</option>)}
                </optgroup>)}
              </select>
            </Field>}
            {formMode === "template" && Object.keys(presets).length > 0 && <Field label="组卷模板">
              <select value={template} onChange={event => setTemplate(event.target.value)}>
                <option value="">按要求组卷</option>
                {Object.keys(presets).map(name => <option key={name}>{name}</option>)}
              </select>
            </Field>}
          </details>}
          {subject === "math" && batchPapers.some(p=>p.source_mode==="prefer") &&
            <label><input type="checkbox" checked={locked} onChange={e=>setLocked(e.target.checked)}/> 允许母题锁图变式</label>}
          <details onToggle={event => setAttach(event.currentTarget.open)}>
            <summary>关联学生或课次（可选）</summary>
            <Field label="学生">
              <select name="student">
                <option value="">通用材料</option>
                {students.data?.map(student => <option key={student.id} value={student.id}>{student.name}</option>)}
              </select>
            </Field>
            {generalSubject && <Field label="课次">
              <select name="session">
                <option value="">不关联课次</option>
                {schedule.data?.filter(session => ["planned", "prepared"].includes(session.status))
                  .map(session => <option key={session.id} value={session.id}>{session.session_date} · 课次 #{session.id}</option>)}
              </select>
            </Field>}
          </details>
          <button
            className="primary"
            disabled={submit.busy || cooldown}
          >
            {submit.busy ? "提交中…" : batchPapers.length > 1 ? "生成 " + batchPapers.length + " 份试卷" : "生成试卷"}
          </button>
          {submit.notice}
        </Form>}
      </section>
      {batchJob && <BatchJobProgressPanel key={batchJob} jobId={batchJob} onMissing={forgetJob}
        renderOutput={(item, jobId) => <ExamOutputs item={item} jobId={jobId}/>}/>}
      <details className="paper-import-entry"><summary>从已有试卷导入</summary><ExamImport key={subject} subject={subject} /></details>
      {!!cart.length && (
        <section>
          <h2>已选备课题目（{cart.length}）</h2>
          {cart.map((q) => (
            <p key={q.id}>
              #{q.id}{" "}
              <span className="source-tag" data-kind={q.source_kind === "ai_original" ? "ai" : "bank"}>
                {q.source_kind === "ai_original" ? "AI 题" : q.source_kind === "real" ? "原库真题" : "原库题"}
              </span>{" "}
              {q.stem}
            </p>
          ))}
          {["student", "teacher", "teacher_quick"].map((v, i) => (
            <button
              key={v}
              onClick={() =>
                a.run(async () => {
                  const { downloadBlob } = await import("./shared");
                  await downloadBlob(
                    await request(
                      "/library/" + subject + "/practice/" + v,
                      "POST",
                      { ids: cart.map((q) => q.id) },
                      true,
                    ),
                    "题库练习-" + v + ".docx",
                  );
                })
              }
            >
              {["学生卷", "教师版", "教师速讲版"][i]}
            </button>
          ))}{" "}
          <TypstExport title="题库练习" loadWord={v => request("/library/" + subject + "/practice/" + v,
            "POST", { ids: cart.map(q => q.id) }, true)} />
          <button onClick={clearCart}>清空已选题</button>
        </section>
      )}
      {!!students.data?.length && (
        <WrongVariantsPanel
          subject={subject}
          students={students.data}
          student={variantStudent}
          onSelectStudent={setVariantStudent}
        />
      )}
      {shelf.jobs.length > 0 && <section aria-label="备课任务">
        <h2>备课任务</h2>
        <div className="actions">{shelf.jobs.map(item =>
          <button key={item.id} aria-pressed={item.id === shelf.focus}
            className={item.id === shelf.focus ? "primary" : undefined} onClick={() => focus(item.id)}>
            #{item.id} · {item.summary || (item.parent ? "换题" : "备课")} · {statusLabel(item.status)}
          </button>)}</div>
      </section>}
      {focused && <Progress key={focused.id} job={focused.id} onDone={finish}
        onProgress={evt => { if (evt.status === "running") updateStatus(focused.id, evt.status); }}/>}
      {!openRequest && paper}
      <section>
        <h2>{trash ? "已作废备课" : "最近备课"}</h2>
        <div className="tabs">
          <button
            onClick={() => {
              T(!trash);
              C([]);
            }}
          >
            {trash ? "返回最近备课" : "查看已作废"}
          </button>
          <button onClick={refresh}>刷新列表</button>
        </div>
        {checked.length>0 && <button disabled={a.busy} onClick={()=>a.run(()=>archive(checked,!trash))}>{trash?"恢复所选":"作废所选"}（{checked.length}）</button>}
        {trash && checked.length > 0 && (
          <button
            disabled={a.busy}
            onClick={() =>
              a.run(async () => {
                if (
                  !confirm(
                    "确认清理所选 " +
                      checked.length +
                      " 份稿件？已被引用的稿件会保留追溯。",
                  )
                )
                  return;
                const r = await request(
                  "/prep/trash/clear?subject_id=" + subject,
                  "POST",
                  { ids: checked },
                );
                C([]);
                refresh();
                return (
                  "已删除 " + r.removed + " 份，保留追溯 " + r.retained + " 份"
                );
              })
            }
          >
            安全删除所选
          </button>
        )}
        <Load state={recent} />
        {recent.data?.map((item) => row(item))}
        {recent.data?.length === 0 && <p>暂无备课。</p>}
        <details>
          <summary>全部已完成稿（{history.data?.length ?? "…"}）</summary>
          <Load state={history} />
          <div className="actions">
            {history.data?.map((p) => (
              <button key={p.job_id} onClick={() => openPaper(p.job_id)}>
                查看 #{p.job_id}
              </button>
            ))}
          </div>
        </details>
      </section>
      {a.notice}
    </>
  );
}

function OutlineEditor({subject,sid,save}) {
  const a=useAction(), [topic,T]=useState(""), [notes,N]=useState(""), [proposal,P]=useState("");
  return <><Field label="本课主题"><input value={topic} onChange={e=>T(e.target.value)}/></Field>
    <button disabled={a.busy||!topic.trim()} onClick={()=>a.run(async()=>{
      const result=await request("/sessions/"+sid+"/outline-draft","POST",{subject_id:subject,topic});
      P(Object.entries(result).map(([k,v])=>k+"\n"+v).join("\n\n"));
    })}>AI 起草本课教学提纲</button>
    {proposal&&<article><pre>{proposal}</pre><button onClick={()=>{N([notes,proposal].filter(Boolean).join("\n\n"));P("");}}>加入提纲</button></article>}
    <Form action={()=>a.run(async()=>{await save(notes);return "本课提纲已保存";})}><Field label="手工课堂提纲或讲义"><textarea required value={notes} onChange={e=>N(e.target.value)}/></Field>
    <button disabled={a.busy}>保存本课提纲</button></Form>
    {notes.trim() && <OutlinePDF subject={subject} sid={sid} notes={notes} topic={topic} />}
    {a.notice}</>;
}
