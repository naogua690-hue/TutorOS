import { TypstExport } from "./typst-export";
import {Segments} from "./design";
import React, { useEffect, useRef, useState } from "react";
import {downloadBlob} from "./download";
export {downloadBlob} from "./download";

export const base = "/api/v1";
export const editions = {
  student: "学生卷",
  teacher: "普通教师版",
  teacher_quick: "教师速讲版",
};
export const query = (values) =>
  new URLSearchParams(
    Object.entries(values).filter(
      ([, v]) => v !== null && v !== undefined && v !== "",
    ),
  ).toString();

export async function request(path, method = "GET", body, blob = false, control = {}) {
  const endpoint=path.split("?")[0], direct=/(?:\/(?:volume-draft|outline-draft|memory-draft|test-connection|test-vision|connection-test|stage-reports|variants|generate|suggest)|\/modules\/[^/]+\/(?:draft|anchors)|\/questions\/\d+\/verify|\/packs\/draft)$/.test(endpoint);
  if(method==="POST"&&direct&&!control.headers)return controlledRequest(path,method,body,blob);
  const raw = body instanceof Blob;
  const response = await fetch(path.startsWith('/api/v3/')?path:base + path, {
    method, signal:control.signal,
    cache: "no-store",
    headers:{...(body !== undefined && !raw ? { "Content-Type": "application/json" } : {}),...control.headers},
    body: raw ? body : JSON.stringify(body),
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    const detail =
      typeof data.detail === "string" ? data.detail : "服务暂时无法完成操作。";
    const err = new Error(
      detail + (data.fields?.length ? " " + data.fields.join("、") : ""),
    );
    err.status = response.status;
    throw err;
  }
  if (method !== "GET" && !endpoint.startsWith("/preview-tasks")) {
    window.dispatchEvent(new Event("tutoros-usage-refresh"));
  }
  return blob ? response.blob() : response.json();
}

const ongoing=new Map();
function changed(){window.dispatchEvent(new Event("tutoros-operations"))}
export function cancelOngoingOperations(beacon = false) {
  if (!ongoing.size) return;
  for (const [id, op] of ongoing.entries()) {
    if (op.cancelled) continue;
    op.cancelled = true;
    const cancelPath = "/preview-tasks/" + id + "/cancel";
    if (beacon && navigator.sendBeacon) {
      navigator.sendBeacon(base + cancelPath);
    } else {
      fetch(base + cancelPath, { method: "POST", keepalive: true }).catch(() => {});
    }
    op.controller?.abort();
  }
  changed();
}
async function controlledRequest(path,method,body,blob){
  const id=(await request("/preview-tasks","POST")).id;
  const controller=new AbortController();
  const op={cancelled:false,controller};
  ongoing.set(id,op);changed();
  try{
    const result=await request(path,method,body,blob,{signal:controller.signal,headers:{"X-TutorOS-Preview":id}});
    if(op.cancelled || controller.signal.aborted)throw Error("已取消本次处理。");
    return result;
  }catch(e){
    if(op.cancelled || controller.signal.aborted)throw Error("已取消本次处理。");
    throw e;
  }finally{ongoing.delete(id);changed()}
}
export function RunningOperations({ subject }){
  const [,refresh]=useState(0),[error,setError]=useState(""),prevSubject=useRef(subject);
  useEffect(()=>{
    if(prevSubject.current && prevSubject.current !== subject){
      cancelOngoingOperations();
    }
    prevSubject.current = subject;
  },[subject]);
  useEffect(()=>{
    const update=()=>refresh(n=>n+1);
    const onHide=()=>cancelOngoingOperations(true);
    window.addEventListener("tutoros-operations",update);
    window.addEventListener("pagehide",onHide);
    return()=>{
      window.removeEventListener("tutoros-operations",update);
      window.removeEventListener("pagehide",onHide);
      cancelOngoingOperations();
    };
  },[]);
  if(!ongoing.size)return null;
  return <aside className="running-ops" aria-label="正在进行的模型任务"><span>正在执行后台模型任务（{ongoing.size}）</span>{[...ongoing].map(([id,op],i)=><button key={id} type="button" disabled={op.cancelled||op.cancelling} onClick={async()=>{
    if(op.cancelled||op.cancelling)return;
    op.cancelling=true;setError("");changed();
    try{const result=await request("/preview-tasks/"+id+"/cancel","POST");op.cancelled=result.cancelled;if(result.cancelled)op.controller?.abort()}
    catch(e){setError(e.message)}
    finally{op.cancelling=false;changed()}
  }}>{op.cancelled?"正在停止…":"停止任务"}{ongoing.size>1?" "+(i+1):""}</button>)}{error&&<p role="alert">{error}</p>}</aside>
}

export function usePreview() {
  const active=useRef(null),[busy,setBusy]=useState(false);
  async function cancel() {
    const task=active.current;
    if (!task || task.cancelled) return;
    task.cancelled=true;
    try{if(task.id) await request("/preview-tasks/"+task.id+"/cancel","POST");}
    finally{task.controller.abort()}
  }
  useEffect(()=>()=>{void cancel().catch(()=>{})},[]);
  async function run(path,body,headers) {
    const task={controller:new AbortController(),id:null};
    active.current=task;setBusy(true);
    try{
      task.id=(await request("/preview-tasks","POST")).id;
      if(task.cancelled || task.controller.signal.aborted){
        await request("/preview-tasks/"+task.id+"/cancel","POST");
        throw Error("已取消本次处理。");
      }
      const result=await request(path,"POST",body,false,{signal:task.controller.signal,headers:{"X-TutorOS-Preview":task.id,...headers}});
      if(task.cancelled)throw Error("已取消本次处理。");
      return result;
    }catch(e){if(task.cancelled||task.controller.signal.aborted)throw Error("已取消本次处理。");throw e}
    finally{if(active.current===task){active.current=null;setBusy(false)}}
  }
  return {run,button:busy&&<button type="button" onClick={()=>void cancel().catch(()=>{})}>取消本次处理</button>};
}

export function useData(path, revision = 0) {
  const [state, set] = useState({});
  useEffect(() => {
    let active = true;
    set({});
    if (path)
      request(path)
        .then((data) => {
          if (active) set({ path, revision, data });
        })
        .catch((err) => {
          if (active) set({ path, revision, error: err.message });
        });
    return () => {
      active = false;
    };
  }, [path, revision]);
  return state.path === path && state.revision === revision ? state : {};
}

export function useAction() {
  const lock = useRef(false);
  const [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  async function run(fn) {
    if (lock.current) return;
    lock.current = true;
    setBusy(true);
    setError("");
    try {
      const result = await fn();
      if (typeof result === "string" || result?.kind === "warning") {
        window.dispatchEvent(new CustomEvent("tutoros-toast",{detail:typeof result === "string" ? {text:result} : result}));
      }
    } catch (e) {
      setError(e.message || "操作失败，请重试。");
      window.dispatchEvent(new CustomEvent("tutoros-toast",{detail:{text:e.message || "操作失败",error:true}}));
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }
  return {
    busy,
    run,
    notice: (
      <>
        {busy && <p role="status">正在处理…</p>}
        {error && <p role="alert">{error}</p>}
      </>
    ),
  };
}
export function Load({ state }) {
  return state.error ? (
    <p role="alert">{state.error}</p>
  ) : state.data === undefined ? (
    <p role="status">正在读取…</p>
  ) : null;
}
export function Form({ action, children }) {
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        const data = new FormData(e.currentTarget);
        action(data, e.currentTarget);
      }}
    >
      {children}
    </form>
  );
}
export function Field({ label, children }) {
  return (
    <label className="field">
      <span>{label}</span>
      {React.isValidElement(children) && ["input","select","textarea"].includes(children.type)
        ? React.cloneElement(children, {"aria-label":children.props["aria-label"] || label}) : children}
    </label>
  );
}
export function Choice({ items, value, onChange, label, disabled=false }) {
  return (
    <Field label={label}>
      <select aria-label={label} disabled={disabled} value={value} onChange={(e) => onChange(e.target.value)}>
        {items.map(([id, name]) => (
          <option key={id} value={id}>
            {name}
          </option>
        ))}
      </select>
    </Field>
  );
}
export function Words({ path, ident, params = {}, body, invalid=false, title = '示例试卷' }) {
  const a = useAction();
  return (
    <div className="actions">
      {Object.entries(editions).map(([id, name]) => {
        const resource = path + "/" + id + "?" + query(params);
        return (
          <a
            key={id}
            download
            href={body || invalid ? undefined : base + resource}
            role="link" tabIndex={0} aria-disabled={invalid || a.busy}
            onKeyDown={e=>{if(!e.currentTarget.href && e.key==="Enter")e.currentTarget.click();}}
            onClick={(e) => {
              e.preventDefault();
              if(invalid)return;
              a.run(async () => {
                const file = await request(resource, body ? "POST" : "GET", body, true);
                await downloadBlob(
                  file,
                  name + (ident ? " #" + ident : "") + ".docx",
                );
              });
            }}
          >
            {name}
            {ident ? " #" + ident : ""}
          </a>
        );
      })}
      <TypstExport title={title} disabled={invalid} loadWord={edition =>
        request(path + "/" + edition + "?" + query(params), body ? "POST" : "GET", body, true)} />
      {a.notice}
    </div>
  );
}
export const values = (data) => Object.fromEntries(data.entries());
export function Tree({ subject, onPoint, unit }) {
  const state = useData("/library/" + subject + "/tree");
  const [v, V] = useState(unit?.v ?? 0),
    [b, B] = useState(unit?.book ?? ""),
    [c, C] = useState(unit?.c ?? ""),
    [p, P] = useState("");
  const books = state.data?.[v]?.books || {},
    chapters = books[b] || [],
    points = chapters[c]?.points || {};
  function reset(x) {
    P(x);
    onPoint(x);
  }
  return (
    <div className="tree">
      <Load state={state} />
      {state.data?.length===0 && <p>当前学科还没有教材目录。可在学科知识库导入教材或按知识模块选题。</p>}
      <Choice
        label="教材版本"
        value={v}
        onChange={(x) => {
          V(+x);
          B("");
          C("");
          reset("");
        }}
        items={(state.data || []).map((r, i) => [i, r.title])}
      />
      <fieldset><legend>年级册次</legend><Segments label="年级册次" value={b}
        onChange={x=>{B(x); C(""); reset("");}}
        items={[["","全部册次"],...Object.keys(books).map(x=>[x,x])]}/></fieldset>
      <Choice
        label="单元 / 章节"
        value={c}
        onChange={(x) => {
          C(x);
          reset("");
        }}
        items={[["", "全部章节"], ...chapters.map((row, i) => [i, row.title])]}
      />
      <Choice
        label="考点"
        value={p}
        onChange={reset}
        items={[["", "全部考点"], ...Object.entries(points)]}
      />
    </div>
  );
}
