import { TypstExport } from "./typst-export";
import { Formula } from "./formula";
import React, { useEffect, useState } from "react";
import { useAction } from "./shared";

const labels = {PENDING: "待处理", RUNNING: "进行中", COMPLETED: "已完成", FAILED: "失败", CANCELLED: "已取消"};
const finished = status => ["COMPLETED", "FAILED", "CANCELLED"].includes(status);

export async function batchRequest(url, body) {
  const response = await fetch(url, body === undefined ? {cache: "no-store"} : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)
  }).catch(() => {
    throw Error(body === undefined ? "暂时连不上本机服务。恢复后可从最近备课重新打开稿件。"
      : "本机连接中断，尚未确认操作结果。请先查看最新稿件再决定是否重试。");
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    const error = Error(typeof data.detail === "string" ? data.detail : "请求失败，请检查输入后重试。");
    error.status = response.status;
    throw error;
  }
  return response.json();
}

export function BatchJobProgressPanel({jobId, renderOutput, onMissing}) {
  const [snapshot, setSnapshot] = useState(null);
  const [connection, setConnection] = useState("");
  const [revision, reconnect] = useState(0);
  const action = useAction();
  const url = "/api/jobs/" + encodeURIComponent(jobId);
  useEffect(() => {
    if (!jobId) return;
    let active = true, pending = false, loading = false;
    const eventsUrl = url + "/events?include_started=true";
    const source = new EventSource(eventsUrl);
    const probe = new AbortController();
    let timer;
    const poll = setInterval(()=>{if(active && source.readyState!==2) refresh();}, 2400);
    function missing() {
      active = false;
      source.close();
      clearTimeout(timer);
      probe.abort();
      setSnapshot(null);
      onMissing?.(jobId);
    }
    function apply(data) {
      if (!active) return;
      setSnapshot(data);
      setConnection("");
      if (finished(data.status)) {clearInterval(poll);source.close();}
    }
    async function refresh() {
      pending = true;
      if (loading) return;
      loading = true;
      try {
        while (active && pending) {
          pending = false;
          apply(await batchRequest(url));
        }
      } catch (error) {
        if (active && error.status === 404) missing();
        else if (active) setConnection(error.message);
      } finally {
        loading = false;
      }
    }
    source.addEventListener("snapshot", e => apply(JSON.parse(e.data)));
    source.addEventListener("job_finished", e => {
      apply(JSON.parse(e.data));
      active = false;
      source.close();
    });
    for (const event of ["item_started", "item_completed", "item_retried", "item_failed", "item_cancelled"])
      source.addEventListener(event, refresh);
    source.onerror = async () => {
      source.close();
      if (!active) return;
      // EventSource omits the HTTP status. Inspect headers of the same URL once before retrying.
      try {
        const response = await fetch(eventsUrl, {signal: probe.signal, cache: "no-store"});
        if (!active) return;
        if (response.status === 404) { missing(); return; }
      } catch {
        if (!active) return;
      } finally {
        probe.abort();
      }
      setConnection("进度连接中断，正在重连…");
      timer = setTimeout(() => reconnect(v => v + 1), 3000);
    };
    return () => {active = false; clearInterval(poll); clearTimeout(timer); probe.abort(); source.close();};
  }, [jobId, url, revision, onMissing]);
  async function command(name) {
    const next = await batchRequest(url + "/" + name, {});
    setSnapshot(next);
    reconnect(v => v + 1);
  }
  const job = snapshot?.job_id === jobId ? snapshot : null;
  if (!jobId) return null;
  const single = job?.total_items===1;
  return <section aria-label="出卷进度" className="paper-progress">
    <h2>{single ? "本次试卷" : job ? "本次组卷" : "正在打开稿件…"}</h2>
    {job && <>
      {!single && <p aria-live="polite">已完成 {job.completed_items}/{job.total_items} 份</p>}
      <details className="usage-detail"><summary>用量与进度</summary>
        <p>{labels[job.status]} · {job.total_tokens} Tokens
        {job.items.some(i => i.result_json?.usage_complete === false) && "（部分请求未返回完整用量）"}</p>
      </details>
      {!finished(job.status) && <div className="actions">
        <button disabled={job.cancel_requested || action.busy} onClick={()=>action.run(()=>command("cancel"))}>
          {job.cancel_requested ? "正在停止…" : "停止生成"}</button>
      </div>}
      <ol className="batch-job-list">{job.items.map(item => <li className="batch-job-item" key={item.seq_no}>
        {!item.result_json && <p>{!single && (item.title || "第 " + item.seq_no+" 份")+" · "}{labels[item.status]}</p>}
        {item.error_message && <details><summary>这份卷子未完成，查看原因</summary><p>{item.error_message}</p></details>}
        {item.result_json && renderOutput?.(item, jobId)}
      </li>)}</ol>
      <div className="actions">
        {job.failed_items > 0 && <button disabled={action.busy}
          onClick={() => action.run(() => command("retry-failed"))}>仅重试失败项</button>}
      </div>
    </>}
    {connection && <p role="status">{connection}</p>}{action.notice}
  </section>;
}

function PaperIssue({draft,subject,disabled}) {
  const [students,setStudents]=useState([]), [student,choose]=useState(draft.students?.[0]||"");
  const [busy,setBusy]=useState(false), [result,setResult]=useState("");
  const query="?subject_id="+encodeURIComponent(subject);
  return <details className="paper-issue" onToggle={async event=>{
    if (!event.currentTarget.open || students.length) return;
    try { setStudents(await batchRequest("/api/v1/students"+query)); }
    catch(error) { setResult(error.message); }
  }}>
    <summary>登记发卷</summary>
    <div className="actions">
    <label>发给学生<select value={student} onChange={e=>{choose(e.target.value);setResult("");}}>
      <option value="">{students.length?"选择学生":"请先在学生档案中建档"}</option>
      {students.map(s=><option key={s.id} value={s.id}>{s.name} · {s.grade}</option>)}
    </select></label>
    <button type="button" disabled={busy||disabled||!student} onClick={async()=>{
      setBusy(true);
      try {
        await batchRequest("/api/v1/prep/papers/"+draft.job_id+"/issue"+query,{version:draft.version,student_id:+student});
        setResult("已登记。可在学生档案的考试复盘中勾选错题。");
      } catch(error) { setResult(error.message); }
      finally { setBusy(false); }
    }}>确认登记</button>
    </div>{result && <p role="status">{result}</p>}
  </details>;
}

export function PaperDraft({paper, subject="english", title, running=false, onSaved}) {
  const [draft,setDraft] = useState(null), [edit,setEdit] = useState(null);
  const [failure,setFailure] = useState(""), [working,setWorking] = useState("");
  const [review,setReview] = useState(null);
  const base = "/api/v1/prep/papers/";
  const path = base + (draft?.job_id || paper);
  const query = "?subject_id=" + encodeURIComponent(subject);
  const word = role => path + "/word/" + role + query;
  useEffect(() => {
    let active = true, timer;
    async function update() {
      try {
        const current = await batchRequest(base + paper + "/draft" + query);
        if (!active) return;
        setDraft(current);
        setFailure("");
      } catch (e) {
        if (active && !running) setFailure(e.message);
      }
      if (active && running) timer = setTimeout(update, 2300);
    }
    update();
    return () => {active = false; clearTimeout(timer);};
  }, [paper, subject, running]);
  async function save(body, label) {
    if (working) return;
    setWorking(label);
    setFailure("");
    try {
      const next = await batchRequest(path + "/draft" + query, {...body,version:draft.version});
      setDraft(next);
      setEdit(null);
      setReview(null);
      onSaved?.(next.job_id);
    } catch (e) { setFailure(e.message); }
    finally { setWorking(""); }
  }
  async function inspect() {
    setReview({loading:true,version:draft.version});
    try {
      const next = await batchRequest(path+"/draft"+query,{action:"review",version:draft.version});
      setReview({lines:next.review,version:next.version});
    } catch (e) { setReview({error:e.message,version:draft.version}); }
  }
  if (!draft) return failure ? <p role="alert">{failure}</p> : <p>正在准备卷面…</p>;
  const have = draft.sections.reduce((n,s)=>n+s.questions.length,0);
  const want = draft.sections.reduce((n,s)=>n+(s.count ?? s.questions.length),0);
  const gap = draft.sections.findIndex(s=>s.questions.length < s.count);
  const bad = draft.sections.flatMap(s=>s.questions).filter(q=>q.errors?.length).length;
  const locked = running || !!working || !!edit;
  const modern = !!draft.draft_status;
  const issue = failure && <p role="alert" className="paper-alert">{failure}</p>;
  const fill = (chapter,stock=false,model="") => save({action:"fill",chapter,stock_swap:stock,model:model||undefined}, model ? "正在用 Pro 补齐本大题…" : "正在补齐本大题…");
  return <div className="paper-draft">
    <div className="draft-heading">
      {edit?.heading ? <form onSubmit={e=>{e.preventDefault();save({action:"title",title:edit.title},"正在保存…")}}>
        <label>卷头<input required maxLength={160} autoFocus value={edit.title} onChange={e=>setEdit({...edit,title:e.target.value})}/></label>
        <button disabled={!!working}>保存卷头</button><button type="button" onClick={()=>setEdit(null)}>取消</button>
      </form> : <><strong>{draft.title || title}</strong>{modern && !running &&
        <button disabled={locked} onClick={()=>setEdit({heading:true,title:draft.title})}>改卷头</button>}</>}
    </div>
    <p role="status">{running ? "生成中" : draft.draft_status==="生成失败" ? "生成失败" : "已生成"} {have}/{want} 题
      {want>have && " · "+(want-have)+" 题待补齐"}{draft.total_score != null && " · "+draft.total_score+" 分"}</p>
    {!!bad && <p className="paper-alert" role="alert">{bad} 道题需修正。下载时自动跳过，涉及共享空位时跳过整组。</p>}
    <div className="actions draft-actions">
      {gap>=0 && !running && <button className="primary" disabled={locked} onClick={()=>fill(gap,draft.source_mode==="only")}>
        {draft.source_mode==="only" ? "从题库补齐缺题" : "AI 补齐缺题"}</button>}
      <a download href={word("student")}>下载学生卷 Word</a>
      <a download href={word("teacher")}>教师版 Word</a>
      <TypstExport key={draft.version} title={draft.title || title} loadWord={async role=>{
        const response = await fetch(word(role));
        if (!response.ok) throw Error("排版失败，草稿已保留");
        return response.blob();
      }}/>
      {modern && !running && have>0 &&
        <PaperIssue key={draft.version} draft={draft} subject={subject} disabled={locked}/>}
      {modern && !running && have>0 &&
        <button disabled={!!review?.loading || locked} onClick={inspect} title="调用模型独立作答并核对答案">
          {review?.loading ? "审题中…" : "深度审题"}</button>}
    </div>
    {working && <p role="status">{working}</p>}
    {issue}
    {(draft.generation_errors?.length>0 || draft.batches?.length>0) && <details><summary>生成详情</summary>
      {draft.generation_errors?.map((note,i)=><p key={i}>{note}</p>)}
      {draft.batches?.map((b,i)=><p key={i}>第 {i+1} 批 · 收到 {b.received||0}/{b.requested} 题
        {" · "}{b.seconds<1 ? "不到 1 秒" : Math.round(b.seconds)+" 秒"}
        {b.prompt_tokens!=null && " · "+(b.prompt_tokens+b.completion_tokens)+" Tokens"}</p>)}</details>}
    {review?.version===draft.version && !review.loading && <details open><summary>审题建议</summary>
      {review.error || review.lines?.map((line,i)=><p key={i}>{line}</p>)}</details>}
    {draft.sections.map((s,chapter)=><section key={chapter} className="draft-section">
      <div className="draft-heading"><h3>{s.title} · {s.questions.length}{s.count!=null && "/"+s.count} 题</h3>
        {!running && s.count>s.questions.length && <div className="actions">
          <button disabled={locked} onClick={()=>fill(chapter,true)}>从题库补</button>
          <button disabled={locked} onClick={()=>fill(chapter)}>AI 补 {s.count-s.questions.length} 题</button>
          {draft.source_mode!=="only" && <button disabled={locked} onClick={()=>fill(chapter,false,"deepseek-v4-pro")}>用 Pro 补齐</button>}
        </div>}
      </div>
      {s.direction && <p>{s.direction}</p>}
      {s.questions.map((q,slot)=>{
        const here = edit?.chapter===chapter && edit.slot===slot;
        const group = q.passage_id && q.passage_id!==s.questions[slot-1]?.passage_id;
        return <article key={chapter+"-"+slot} className={"draft-question"+(q.errors?.length?" has-error":"")}>
          {group && <div className="draft-passage">{subject==="english" &&
            <small>正文约 {(q.passage_body||"").match(/[a-z]+(?:['’-][a-z]+)*/gi)?.length || 0} 词</small>}
            <p>{q.passage_body}</p></div>}
          <small>{slot+1}　{q.score!=null && q.score+" 分 · "}{q.source}
            {q.local_check?.status==="checked" && " · 本机已验算"}</small>
          {!!q.errors?.length && <p className="paper-alert">待修 · {q.errors.join(" ")}</p>}
          {q.local_check?.status==="undetermined" && q.local_check.message?.includes("显示精度") &&
            <p>答案已取近似值，建议在题干中注明精度。</p>}
          {here ? <form className="draft-edit" onSubmit={e=>{
            e.preventDefault();
            save({...edit, action:"edit", options:edit.options.split("\n").filter(Boolean),
              answers:edit.answers.split("\n").filter(Boolean)},"正在保存…");
          }}>
            {Object.entries({stem:"题干",options:"选项（每行一项）",answers:"答案（每行一种）",explanation:"解析"})
              .map(([key,label])=><label key={key}>{label}
                <textarea rows={key==="options"?4:2} value={edit[key]}
                  onChange={e=>setEdit({...edit,[key]:e.target.value})}/></label>)}
            {modern && <label>分值<input type="number" min="0.01" step="0.01" required value={edit.score}
              onChange={e=>setEdit({...edit,score:e.target.value})}/></label>}
            <div className="actions">
              <button className="primary" disabled={!!working}>保存新版</button>
              <button type="button" disabled={!!working} onClick={()=>{setEdit(null);setFailure("")}}>取消</button>
            </div>
            {issue}
          </form> : <>
            <p><Formula>{q.stem}</Formula></p>
            {q.content?.map((b,n)=><p key={n}>{b.text || b.source || b.alt}</p>)}
            {q.subparts?.map((p,n)=><div key={n}>（{n+1}）<Formula>{p.text}</Formula>{p.points!=null && "（"+p.points+" 分）"}</div>)}
            {q.options.map((o,i)=><div key={i}>{String.fromCharCode(65+i)}. <Formula>{o}</Formula></div>)}
            <details><summary>答案与解析</summary><Formula>{q.answers.join(" / ")}</Formula><p><Formula>{q.explanation}</Formula></p></details>
            {!running && <div className="actions">
              <button disabled={locked} onClick={()=>setEdit({chapter,slot,stem:q.stem,score:q.score,
                options:q.options.join("\n"),answers:q.answers.join("\n"),explanation:q.explanation||""})}>手动修改</button>
              {(!q.passage_id || group || q.errors?.length>0) && <>
                <button disabled={locked} onClick={()=>save({chapter,slot,action:"stock",stock_swap:true},"正在选题…")}>
                  {q.passage_id ? "题库换整组" : "从题库换题"}</button>
                {modern && <button disabled={locked} onClick={()=>save({chapter,slot,action:"regenerate"},"正在重出…")}>
                  {q.passage_id ? "AI 重写整组" : "AI 重写本题"}</button>}
              </>}
              {modern && <button disabled={locked} onClick={()=>window.confirm("从本稿移除该题？旧版本仍可查阅。") &&
                save({chapter,slot,action:"delete"},"正在移除…")}>删除本题</button>}
            </div>}
          </>}
        </article>;
      })}
    </section>)}
  </div>;
}

export function ExamOutputs({item, jobId}) {
  if (item.result_json.paper_id) {
    const root = item.result_json.paper_id;
    const key = "tutoros:paper-view:" + jobId + ":" + root;
    // Reopen the last revision in this tab. The original job keeps its own immutable result.
    return <PaperDraft key={root} running={item.status==="RUNNING"} subject={item.result_json.subject_id || "english"}
      paper={Number(sessionStorage.getItem(key)) || root} title={item.result_json.exam_title}
      onSaved={id=>sessionStorage.setItem(key,String(id))}/>;
  }
  return <div className="actions">{["student", "teacher"].map(edition => {
    const path = item.result_json[edition + "_docx_path"];
    return path && <a key={edition} download
      href={`/api/exams/${jobId}/items/${item.seq_no}/word/${edition}`}>
      {edition === "student" ? "学生版" : "教师版"} · <small style={{overflowWrap:"anywhere"}}>{path.split(/[\\/]/).pop()}</small>
    </a>;
  })}{item.result_json.student_docx_path && item.result_json.teacher_docx_path &&
    <TypstExport title={item.result_json.exam_title || item.result_json.student_docx_path.split(/[\\/]/).pop().replace(/\.docx$/i,"")}
      loadWord={async v => {
        const response = await fetch(`/api/exams/${jobId}/items/${item.seq_no}/word/${v}`);
        if (!response.ok) throw new Error("无法读取批量试卷");
        return response.blob();
      }} />}</div>;
}
