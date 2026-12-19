import React, {useEffect, useRef, useState} from "react";
import {diffWords} from "diff";
import {WritingClient} from "./writing-client";
import type {Category, CorpusItem, EvaluationResult, FSRSReviewRequest, TaskType} from "./writing-types";
import "./writing.css";

const track = "zhejiang_highschool";
const tasks = {zj_zhongkao_20:"中考书面表达", zj_gaokao_app_15:"高考应用文", zj_gaokao_cont_25:"高考读后续写"};
const categories:Record<Category,string> = {collocation:"高频短语",sentence_pattern:"万能句型",correction_pair:"错题改错对"};
const dimensions:Record<string,string> = {content_points:"要点覆盖",language_accuracy:"语言准确性",language_richness:"表达丰富度",coherence:"连贯性",mechanics:"书写规范"};
const phases = {pending:"排队中",scoring:"正在评分",extracting:"正在提取语料",done:"批改完成",failed:"批改失败"};
const client = new WritingClient();
type Radar = {submissions:number;top:{tag:string;label:string;count:number}[];recent:{submission_id:string;finished_at:string;errors:number|null}[]};
type Student = {id:number;name:string;grade:string};
async function read<T>(path:string,signal?:AbortSignal):Promise<T>{
  const r=await fetch("/api/v1"+path,{signal,cache:"no-store"});
  if(!r.ok)throw Error("读取失败，请重试。");
  return r.json();
}
function useRead<T>(path:string|null,version=0){
  const [state,set]=useState<{key:string;data?:T;error?:string}>({key:""});
  const key=path+"#"+version;
  useEffect(()=>{
    if(!path)return;
    const c=new AbortController();
    read<T>(path,c.signal).then(data=>{if(!c.signal.aborted)set({key,data});})
      .catch(()=>{if(!c.signal.aborted)set({key,error:"读取失败，请刷新页面重试。"});});
    return ()=>c.abort();
  },[key,path]);
  return state.key===key?state:{key};
}
function clip(s:string,max:number){const chars=Array.from(s.trim());return chars.length>max?chars.slice(0,max-1).join("")+"…":chars.join("");}
export function parentFeedback(r:EvaluationResult){
  const score=`这次${tasks[r.task_type as keyof typeof tasks]}得了${r.overall_score}分（满分${r.max_score}分），按五档标准评为第${r.grade}档。`;
  const kept=r.sentence_diffs.find(d=>d.action==="keep"&&d.reason.trim());
  const changed=r.sentence_diffs.find(d=>d.revised);
  const strength=r.diagnosis.strengths.find(s=>s.trim());
  const evidence=kept?`原文中“${clip(kept.original,20)}”这一处可以保留。`:
    changed?`复盘可以从原句“${clip(changed.original,18)}”入手。`:"复盘时可以先选出最能表达自己想法的一句。";
  const tags=r.errant_summary?.top_weaknesses.slice(0,2).join("、");
  const focus=tags?`修改时重点核对${clip(tags,12)}。`:"修改时可以对照题干，逐项检查遗漏的信息。";
  const parts=[score,strength?`这次值得保留的是：${clip(strength,16)}。`:"",evidence,focus];
  let text=parts.join("");
  for(const line of ["请孩子先独立改写，再对照批注说说为什么这样改。","下次写完后，留一点时间读一遍改过的句子。","家长可以请孩子指出一处修改，听听自己的说法。"]){
    if(Array.from(text).length+Array.from(line).length<=160)text+=line;
    if(Array.from(text).length>=110)break;
  }
  return text;
}

function Tags({items}:{items:{label:string;count:number}[]}){
  const axes=items.slice(0,5), n=Math.max(3,axes.length), peak=Math.max(1,...axes.map(a=>a.count));
  const points=(levels:boolean)=>Array.from({length:n},(_,i)=>{
    const angle=i*2*Math.PI/n,r=levels?48*(axes[i]?.count||0)/peak:48;
    return [55+r*Math.sin(angle),55-r*Math.cos(angle)].join(",");
  }).join(" ");
  return <div className="writing-radar">{axes.length>0&&<svg aria-hidden="true" viewBox="0 0 110 110">
    <polygon points={points(false)} fill="none" stroke="var(--line)"/><polygon points={points(true)} fill="#bceb4680" stroke="var(--green)"/>
    </svg>}<ul className="writing-bars">{items.map((v,i)=><li key={i}><span>{v.label}</span>
    <meter aria-label={v.label} min={0} max={Math.max(1,...items.map(x=>x.count))} value={v.count}/><b>{v.count} 处</b></li>)}</ul></div>;
}

function Report({result:r}:{result:EvaluationResult}){
  const [notice,setNotice]=useState("");
  const ref=useRead<{essay:string}>(r.anchor_id?"/writing/anchors/"+r.anchor_id:null);
  const counts=new Map<string,number>();
  for(const d of r.sentence_diffs)for(const e of d.errant_edits||[])counts.set(e.label,(counts.get(e.label)||0)+1);
  const report=parentFeedback(r);
  return <section><h2>第 {r.grade} 档 · {r.overall_score} / {r.max_score} 分</h2>
    <p>{r.diagnosis.summary}</p><div className="writing-scores">{r.dimensions.map(d=><div key={d.dimension}><b>{dimensions[d.dimension]} · {d.score}/5</b><p>{d.rationale}</p></div>)}</div>
    {!!r.diagnosis.strengths.length&&<p>亮点 · {r.diagnosis.strengths.join("；")}</p>}
    {!!r.diagnosis.priorities.length&&<p>优先改进 · {r.diagnosis.priorities.join("；")}</p>}
    {r.anchor_id&&<details><summary>满分范文对照</summary><p lang="en">{ref.data?.essay||ref.error||"正在读取范文…"}</p></details>}
    {!r.errant_summary?.degraded&&counts.size>0&&<div><h3>本篇语法失分雷达</h3><Tags items={[...counts].sort((a,b)=>b[1]-a[1]).map(([label,count])=>({label,count}))}/></div>}
    <h3>逐句批注</h3>{r.sentence_diffs.map(d=>{
      const parts=diffWords(d.original,d.revised??d.original);
      return <article className="writing-diff" key={d.sentence_id}><div className="writing-pair">
        <div><small>原句</small><p>{parts.filter(p=>!p.added).map((p,i)=>p.removed?<del key={i}>{p.value}</del>:p.value)}</p></div>
        <div><small>{d.revised?"修改后":"保留原句"}</small><p>{parts.filter(p=>!p.removed).map((p,i)=>p.added?<ins key={i}>{p.value}</ins>:p.value)}</p></div></div>
        <p>{(d.errant_edits||[]).map((e,i)=><b className="writing-tag" key={i}>{e.label}</b>)} {d.reason}</p></article>;
    })}<h3>家长周报反馈</h3><p>{report}</p><button onClick={async()=>{try{await navigator.clipboard.writeText(report);setNotice("已复制家长反馈");}
      catch{setNotice("请选中上方反馈文字复制。");}}}>一键复制家长周报反馈</button> <span role="status">{notice}</span></section>;
}

function Corpus(){
  const [due,D]=useState(false),[q,Q]=useState(""),[category,C]=useState(""),[offset,O]=useState(0),[version,V]=useState(0);
  const [busy,B]=useState(false),[error,E]=useState(""),[page,P]=useState<{items:CorpusItem[];total:number}|null>(null);
  const [flipped,F]=useState(false);
  useEffect(()=>{
    const c=new AbortController();P(null);E("");F(false);
    (due?client.getDueCorpus({track,limit:1},c.signal):client.listCorpus({track,q,category:category as Category||undefined,offset,limit:20},c.signal))
      .then(p=>{if(!c.signal.aborted)P(p);}).catch(e=>{if(!c.signal.aborted)E(e.message);});
    return ()=>c.abort();
  },[due,q,category,offset,version]);
  async function rate(id:number,rating:FSRSReviewRequest["rating"]){
    B(true);E("");try{await client.reviewCorpus(id,{rating});P(null);V(v=>v+1);}catch(e){E(String(e));}finally{B(false);}
  }
  return <section><h2>考纲语料库</h2><div className="actions"><button aria-pressed={!due} onClick={()=>D(false)}>全部语料</button><button aria-pressed={due} onClick={()=>D(true)}>到期复习</button></div>
    {!due&&<div className="writing-pair"><label>关键词<input type="search" value={q} onChange={e=>{Q(e.target.value);O(0);}}/></label>
    <label>类别<select value={category} onChange={e=>{C(e.target.value);O(0);}}><option value="">全部类别</option>{Object.entries(categories).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select></label></div>}
    <p role="status">{error||(page?(due?"待复习 ":"共 ")+page.total+" 条":"正在读取…")}</p>
    {page?.items.map(x=><article className="writing-diff" key={x.id}><small>{categories[x.category]}</small><p>{x.usage_note}</p>
      {due&&!flipped?<><p>{x.incorrect_text||"试着用英语表达这个意思。"}</p><button onClick={()=>F(true)}>查看表达</button></>:<>
        <b>{x.text}</b><p lang="en">{x.example_sentence}</p>{due&&<div className="actions">{(["Again","Hard","Good","Easy"] as const).map((rating,i)=>
          <button key={rating} disabled={busy} onClick={()=>rate(x.id,rating)}>{["重来","困难","良好","简单"][i]}</button>)}</div>}</>}</article>)}
    {!due&&page&&page.total>20&&<div className="actions"><button disabled={!offset} onClick={()=>O(offset-20)}>上一页</button><button disabled={offset+20>=page.total} onClick={()=>O(offset+20)}>下一页</button></div>}</section>;
}

export function Writing({subject="english"}:{subject?:string}){
  const [tab,T]=useState("essay"),[student,S]=useState(""),[task,K]=useState<TaskType>("zj_zhongkao_20");
  const [prompt,P]=useState(""),[essay,A]=useState(""),[busy,B]=useState(false),[status,U]=useState(""),[result,R]=useState<EvaluationResult|null>(null),[version,V]=useState(0);
  const students=useRead<Student[]>("/students?subject_id="+encodeURIComponent(subject));
  const radar=useRead<Radar>(student?"/writing/students/"+encodeURIComponent(student)+"/grammar-radar":null,version);
  const [submission,setSubmission]=useState("");
  const controller=useRef<AbortController|null>(null);
  useEffect(()=>()=>controller.current?.abort(),[]);
  async function submit(event:React.FormEvent){
    event.preventDefault();if(busy)return;B(true);R(null);U("正在提交…");
    const c=new AbortController();controller.current=c;
    try{
      const body={track,task_type:task,prompt,essay,student_id:student||null} as const;
      const accepted=await client.submit(body,false,c.signal);
      setSubmission(accepted.id);U(phases.pending);
      for await(const event of client.streamSubmission(accepted.id,{signal:c.signal})){
        U(event.error||phases[event.status]);if(event.result){R(event.result);V(v=>v+1);}
      }
    }catch(err){if(!c.signal.aborted)U(String(err));}finally{if(!c.signal.aborted){B(false);setSubmission("")}}
  }
  return <div className="writing-work"><h1>作文批改与语料</h1><div className="actions">
    <button aria-pressed={tab==="essay"} onClick={()=>T("essay")}>浙江作文批改</button><button aria-pressed={tab==="corpus"} onClick={()=>T("corpus")}>考纲语料库</button></div>
    {tab==="corpus"?<Corpus/>:<><section><form onSubmit={submit}><fieldset disabled={busy} className="writing-fields">
      <div className="writing-pair"><label>关联学生<select value={student} onChange={e=>{S(e.target.value);R(null);U("");}}><option value="">不关联学生</option>{students.data?.map(s=><option key={s.id} value={s.id}>{s.name} · {s.grade}</option>)}</select></label>
      <label>题型<select value={task} onChange={e=>K(e.target.value as TaskType)}>{Object.entries(tasks).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select></label></div>
      {students.error&&<p role="alert">{students.error}</p>}<label>题干与要点<textarea rows={3} required maxLength={30000} value={prompt} onChange={e=>P(e.target.value)}/></label>
      <label>学生作文<textarea rows={7} lang="en" required maxLength={50000} value={essay} onChange={e=>A(e.target.value)}/></label>
      <button className="primary">提交批改</button></fieldset></form>{busy&&submission&&<button onClick={async()=>{try{const response=await fetch("/api/v1/writing/submissions/"+submission+"/cancel",{method:"POST"});if(!response.ok)throw Error("取消失败，请重试。");if((await response.json()).cancelled)U("教师已取消本次批改。")}catch(e){U(String(e))}}}>取消批改</button>}<p role="status">{status}</p></section>
      {result&&<Report result={result}/>}
      {student&&<section><h2>学生历史语法失分</h2>{radar.data?<><p>已批改 {radar.data.submissions} 篇</p><Tags items={radar.data.top}/>
        <h3>最近批改趋势</h3>{radar.data.recent.map(t=><p key={t.submission_id}>{new Date(t.finished_at).toLocaleString()} · {t.errors===null?"归因数据不完整":t.errors+" 处语法修改"}</p>)}</>:<p>{radar.error||"读取中…"}</p>}</section>}</>}
    </div>;
}
