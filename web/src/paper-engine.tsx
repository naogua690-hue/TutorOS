import React, { useEffect, useRef, useState } from "react";
import "./paper-engine.css";
import {RuleButton} from "./subject-rules";
import {Formula} from "./formula";
import {downloadBlob} from "./download";
import {WrongVariantsPanel} from "./wrong-variants";
import {BatchJobProgressPanel, ExamOutputs, batchRequest} from "./batch-job-progress";

const difficultyLevels = {
  basic: "偏基础",
  balanced: "适中",
  challenge: "偏拔高",
} as const;
type DifficultyLevel = keyof typeof difficultyLevels;
const sectionTypes:Record<string,string> = {task:"task_reading",solution:"short_answer",vocabulary:"fill",other_fill:"fill"};
type SourceMode = "prefer" | "only" | "new";

type Metric = { kp_id: string; target: number; actual: number };
type Result = {
  questions: {id:number;score:number;qtype:string;stem:string;options:string[];answers:string[];explanation:string;points:string[];passage:string}[];
  status: string; question_ids: number[];
  ai_ready_ids:number[]; ai_unverified_ids:number[]; remaining:Record<string,number>;
  report: { kp_radar: Metric[]; difficulty_histogram: {lower:number;upper:number;count:number}[];
    estimated_duration_min:number; conflict_pair_count:number; solve_time_ms:number };
  diagnostic: { stage:string; human_summary:string; solver_status:string;
    quota_shortfalls:Record<string,number>; kp_shortfalls:Record<string,number> };
};
type Check = {status:string;reason:string;matches:{question_id:number;score:number;stem:string}[]};
const engine = "/api/v3/paper-engine";
const kinds:Record<string,string> = {choice:"单选",cloze:"完形",reading:"阅读",grammar:"语法填空",vocabulary:"词汇",writing:"写作",other_fill:"其他填空",fill:"填空",task:"任务型",solution:"解答"};
const grades = ["七年级","八年级","九年级","毕业总复习","未知年级"];
async function api<T>(path:string, method="GET", body?:unknown):Promise<T> {
  const response=await fetch(path,{method,cache:"no-store",headers:body===undefined?{}:{"Content-Type":"application/json"},
    body:body===undefined?undefined:JSON.stringify(body)});
  const data=await response.json();
  if (!response.ok) throw Error(data.detail || "操作未完成");
  return data;
}
export function PaperEngine({subject,quick=false,prepUnit}:{subject:string;quick?:boolean;prepUnit?:{title?:string;book?:string;version?:string;module?:string}}) {
  const english=subject==="english";
  const [quotas,setQuotas]=useState<Record<string,number>>(english?{choice:17,cloze:15,reading:8,grammar:10,vocabulary:0,writing:0,other_fill:0,task:0}:{choice:10,fill:5,solution:5});
  const [stage,setStage]=useState("初中");
  const [grade,G]=useState(""),[edition,E]=useState(""),[student,S]=useState(""),[days,D]=useState(90);
  const [includeReady,setReady]=useState(true);
  const [sourceMode,setSourceMode]=useState<SourceMode>("prefer"), [model,setModel]=useState("");
  const [fixedQuotas,setFixedQuotas]=useState(false);
  const [marks,setMarks]=useState<Record<string,number>>({});
  const [previousPreview,setPreviousPreview]=useState<Result|null>(null);
  const [replaced,setReplaced]=useState<number[]>([]);
  const storageKey="tutoros:batch-exam:"+subject;
  const [job,setJob]=useState<string|null>(()=>localStorage.getItem(storageKey));
  const forgetJob=React.useCallback((id:string)=>{
    if(localStorage.getItem(storageKey)===id)localStorage.removeItem(storageKey);
    setJob(old=>old===id?null:old);
  },[storageKey]);
  const initialScope=prepUnit?.book&&prepUnit?.version&&prepUnit?.title?"单元":prepUnit?.module?"模块":"一句话";
  const initialPoint=prepUnit?.book&&prepUnit?.version&&prepUnit?.title?[prepUnit.version,prepUnit.book,prepUnit.title].join("/"):prepUnit?.module||"";
  const [scope,setScope]=useState(initialScope),[point,setPoint]=useState(initialPoint),[topic,setTopic]=useState("");
  const [moduleRows,setModules]=useState<{id:string;name:string;points:{id:string;name:string}[]}[]>([]);
  const [unitRows,setUnits]=useState<{id:string;name:string;points:string[];title:string;book:string;version:string}[]>([]);
  const [formatEdition,setFormatEdition]=useState("both");
  const [highlight,setHighlight]=useState(0),[answers,showAnswers]=useState(false);
  const [title,setTitle]=useState(""),[heading,setHeading]=useState("姓名________　班级________　日期________　用时________　得分________");
  const [rewrite,setRewrite]=useState<Record<number,string>>({});
  const [spacing,setSpacing]=useState("compact");
  const [edits,setEdits]=useState<Record<number,{stem?:string;score?:number;answers?:string[]}>>({});
  function editQuestion(id:number, change:{stem?:string;score?:number;answers?:string[]}) {
    setEdits(old=>({...old,[id]:{...old[id],...change}}));
  }
  const [generation,setGeneration]=useState("");
  useEffect(()=>{if(!highlight)return;const timer=setTimeout(()=>setHighlight(0),1600);return ()=>clearTimeout(timer)},[highlight]);
  const [difficultyLevel,setDifficultyLevel]=useState<DifficultyLevel>("balanced"),[duration,M]=useState(45),[bankOnlyView,setBankOnlyView]=useState(false);
  const [weights,W]=useState<{id:string;value:number}[]>([]),[points,P]=useState<{id:string;name:string}[]>([]);
  const [students,U]=useState<{id:number;name:string}[]>([]);
  const [paper,R]=useState<Result|null>(null),[err,X]=useState(""),[busy,B]=useState(false),lock=useRef(false);
  const [qid,Q]=useState(""),[stem,H]=useState(""),[options,O]=useState(""),[passage,V]=useState("");
  const [check,C]=useState<Check|null>(null),[ignored,I]=useState<Record<number,string>>({}),[note,N]=useState("");
  useEffect(()=>{let active=true; const id=encodeURIComponent(subject);
    Promise.all([api<{id:number;name:string}[]>("/api/v1/students?subject_id="+id),
      api<{id:string;name:string;points:{id:string;name:string}[]}[]>("/api/v1/library/"+id+"/modules"),
      api<{title:string;books:Record<string,{title:string;points:Record<string,string>}[]>}[]>("/api/v1/library/"+id+"/tree")])
      .then(([s,m,t])=>{if(active){U(s);P(m.flatMap(x=>x.points));setModules(m);
        setUnits(t.flatMap(v=>Object.entries(v.books).flatMap(([book,rows])=>rows.map(u=>({
          id:[v.title,book,u.title].join("/"),name:book+" · "+u.title,title:u.title,book,version:v.title,points:Object.keys(u.points||{})})))));}}).catch(e=>{if(active) X(e.message)});
    return ()=>{active=false};
  },[subject]);
  async function act(fn:()=>Promise<void>) {
    if(lock.current)return;lock.current=true;B(true);X("");
    try{await fn();}catch(e){X(e instanceof Error?e.message:"操作未完成");}
    finally{lock.current=false;B(false);}
  }
  const unit=scope==="单元"?unitRows.find(x=>x.id===point):undefined;
  const module=scope!=="单元"?moduleRows.find(x=>x.id===point):undefined;
  const scopePoints=unit?.points||module?.points.map(p=>p.id)||[];
  function constraints(exclude:number[]=[],keep:number[]=[]) {
    const kp_targets:Record<string,number>={};
    for(const w of weights){const id=w.id.trim();if(!id||id in kp_targets)throw Error("请为每行选择不同考点");kp_targets[id]=w.value;}
    if(point&&!scopePoints.length)throw Error("所选范围尚未关联库存考点，可选择全部新出。");
    const matches=points.filter(p=>topic.includes(p.name)&&(!scopePoints.length||scopePoints.includes(p.id)));
    return {strict_filters:true,grade:english?grade||null:null,edition:english?edition||null:null,
      include_ai_ready:includeReady,point_ids:matches.length?matches.map(p=>p.id):scopePoints,
      exclude_question_ids:exclude,keep_question_ids:keep,student_id:student?Number(student):null,
      exclude_days:days,kp_targets,difficulty_level:difficultyLevel,
      target_duration_min:duration,max_time_in_seconds:3};
  }
  async function assemble(exclude:number[]=[],keep:number[]=[]) {
    const limits=Object.fromEntries(Object.entries(quotas).filter(([,n])=>n>0));
    if(!Object.keys(limits).length)throw Error("请至少设置一道题");
    return api<Result>(engine+"/assemble","POST",{subject_id:subject,quotas:limits,...constraints(exclude,keep)});
  }
  async function previewStock(){
    const next=await assemble();
    const draftEdits:Record<number,{score:number}>={};
    for(const q of next.questions){
      if(fixedQuotas&&marks[q.qtype]!=null)draftEdits[q.id]={score:marks[q.qtype]};
    }
    setEdits(draftEdits);
    setReplaced([]);
    setPreviousPreview(null);
    R(next);
  }
  const [generationJob,setGenerationJob]=useState<number|null>(null);
  async function draft<T>(input:object):Promise<T>{
    const job=await api<{job_id:number}>(engine+"/generation-jobs","POST",input);
    setGenerationJob(job.job_id);
    try{
      for(;;){
        const state=await api<{status:string;error:string;result:T}>(engine+"/generation-jobs/"+job.job_id);
        if(state.status==="done")return state.result;
        if(state.status==="cancelled")throw Error("已取消本次补题。");
        if(state.status==="failed")throw Error(state.error||"未能完成本次补题。");
        await new Promise(resolve=>setTimeout(resolve,500));
      }
    }finally{setGenerationJob(null)}
  }
  async function submitPaper(fill=false){
    const keep=fill&&paper?paper.question_ids:[];
    if(point&&!unit&&!module)throw Error("所选范围尚未加载，请检查当前教材或模块。");
    const source=fill?"prefer":sourceMode==="prefer"&&point&&!scopePoints.length?"new":sourceMode;
    const fixed=fill||fixedQuotas;
    if(fixed&&!entries.length)throw Error("请至少设置一道题。");
    const sections=fixed?entries.map(([k,count])=>({
      title:kinds[k],section_type:sectionTypes[k]||k,count,score_each:marks[k]??1
    })):undefined;
    const selectedUnit=unit?{title:unit.title,book:unit.book,version:unit.version}:
      module?{title:module.name,module:module.id}:undefined;
    const advanced=fill||point||student||grade||edition||weights.length||!includeReady||
      difficultyLevel!=="balanced"||duration!==45||days!==90;
    const bank=source!=="new"&&advanced?constraints(fill?replaced:[],keep):undefined;
    const emphasis=weights.map(w=>(points.find(p=>p.id===w.id)?.name||w.id)+"（权重 "+w.value+"）");
    const scopeLabel=[english?grade:stage,edition,unit?.name||module?.name,...emphasis].filter(Boolean).join(" · ");
    const paperInput={
      subject_id:subject,exam_title:title.trim()||"课堂练习",preview_first:true,paper_mode:"custom",
      brief:topic.trim()||"按所选范围生成课堂练习",students:student?[Number(student)]:[],
      scope:scopeLabel,difficulty:difficultyLevels[difficultyLevel],unit:selectedUnit,
      source_mode:source,model:source!=="only"&&model?model:undefined,sections,
      bank_constraints:bank,
      bank_edits:fill?Object.fromEntries(keep.flatMap(id=>{
        const question=paper?.questions.find(q=>q.id===id);
        const edit=edits[id];
        return edit||question?.score!==1?[[id,{score:question?.score,...edit}]]:[];
      })):undefined,
    };
    const answer=await batchRequest("/api/exams/batch-generate",{papers:[paperInput]});
    setJob(answer.job_id);
    localStorage.setItem(storageKey,answer.job_id);
    setPreviousPreview(fill?paper:null);
    R(null);
  }
  async function download(format:string){
    if(!paper)return;
    const res=await fetch(engine+"/export",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({subject_id:subject,question_ids:paper.question_ids,format,edition:formatEdition,title,heading,spacing,edits,student_id:student?Number(student):null})});
    if(!res.ok){
      const data=await res.json().catch(()=>null);
      throw Error(typeof data?.detail==="string"?data.detail:"无法导出试卷，请核对所选题目。");
    }
    const label=formatEdition==="both"?"师生双版":formatEdition==="student"?"学生卷":"教师解析";
    await downloadBlob(await res.blob(),(title.trim()||"课堂练习")+"-"+label+"."+(formatEdition==="both"?"zip":format));
  }
  const number=(label:string,value:number,set:(n:number)=>void,max:number,step=1,min=0)=><label key={label}>{label}<input type="number" required min={min} max={max} step={step} value={value} onChange={e=>set(Number(e.target.value))}/></label>;
  const entries=Object.entries(quotas).filter(([,n])=>n>0);
  const grouped=new Map<string,Result["questions"]>();
  for(const id of paper?.question_ids||[]){
    const q=paper?.questions.find(row=>row.id===id);
    if(q)grouped.set(q.qtype,[...(grouped.get(q.qtype)||[]),q]);
  }
  let serial=0;
  async function swap(old:number){
    if(!paper)return;
    const keep=paper.question_ids.filter(id=>id!==old),next=await assemble([...replaced,old],keep);
    const added=next.question_ids.find(id=>!keep.includes(id));
    if(!added||next.question_ids.length!==paper.question_ids.length||!keep.every(id=>next.question_ids.includes(id)))throw Error("暂无同类替换题，已保留原题。");
    setReplaced([...replaced,old]);
    R({...next,question_ids:paper.question_ids.map(id=>id===old?added:id)});setHighlight(added);
  }
  async function rewriteOne(q:Result["questions"][number]) {
    if(!paper||!rewrite[q.id]?.trim())throw Error("请填写这道题的修改要求。");
    if(!["choice","fill","solution"].includes(q.qtype))throw Error("此题组可换题或手工编辑。");
    const made=await draft<{ids:number[]}>({subject_id:subject,point_id:q.points[0]||null,count:1,qtype:q.qtype,stage,topic:(rewrite[q.id]+"。原题："+q.stem).slice(0,600)});
    if(!made.ids.length)throw Error("新题未通过检查，保留原题。");
    const next=await assemble([...replaced,q.id],[...paper.question_ids.filter(id=>id!==q.id),made.ids[0]]);
    if(!next.question_ids.includes(made.ids[0])||!paper.question_ids.every(id=>id===q.id||next.question_ids.includes(id)))throw Error("新题已入库，当前试卷未改动。");
    setReplaced([...replaced,q.id]);
    R({...next,question_ids:paper.question_ids.map(id=>id===q.id?made.ids[0]:id)});setHighlight(made.ids[0]);
  }
  async function generate(){
    const pool=scopePoints.length?points.filter(p=>scopePoints.includes(p.id)):points;
    const anchor=pool.find(p=>topic.includes(p.name))||pool[0];

    if(!entries.length)throw Error("请至少设置一道题。");
    if(entries.some(([kind,n])=>!["choice","fill","solution"].includes(kind)||n>20))throw Error("补题支持单选、填空和解答，每种一次最多 20 题。");
    let total=0;
    for(const [qtype,count] of entries){
      const made=await draft<{added:number}>({subject_id:subject,point_id:anchor?.id,qtype,count,topic,stage});
      total+=made.added;setGeneration("已入库 "+total+" 题 · "+(anchor?.name||"综合练习"));
    }
  }
  const segment=(label:string,items:string[][],selected:string,onSelect:(s:string)=>void)=><div className="pe-segments" role="group" aria-label={label}>{items.map(([value,name])=><button type="button" key={value} aria-pressed={selected===value} onClick={()=>onSelect(value)}>{name}</button>)}</div>;
  const toggle=(label:string,value:boolean,set:(x:boolean)=>void)=><label className="pe-toggle"><input type="checkbox" checked={value} onChange={e=>set(e.target.checked)}/>{label}</label>;
  return <div className="pe"><h1>{quick?"极速出题与备课":"智能组卷工作台"}</h1>{err&&<p role="alert" className="pe-error">{err}</p>}
    <form onSubmit={e=>{e.preventDefault();void act(()=>submitPaper());}} onChange={()=>{R(null);setPreviousPreview(null);setGeneration("")}}><fieldset disabled={busy} className="panel"><div className="rule-title"><h2>出卷指令</h2><RuleButton subject={subject} inline kinds={fixedQuotas?entries.map(([k])=>k):[]} stage={stage}/></div>
      {segment("组卷范围",[["一句话","一句话按需"],["模块","按知识模块"],["单元","按教材册次"]],scope,v=>{setScope(v);setPoint("");R(null);setPreviousPreview(null);setGeneration("")})}
      <label className="pe-instruction">教学要求<textarea maxLength={600} value={topic} onChange={e=>setTopic(e.target.value)}
        placeholder={english?"例如，九年级，阅读理解 12 题每题 2 分，完形 10 题，不要作文。":"例如，围绕平均速度出一份课前练习，包含单位换算。"}/></label>
      <div className="pe-grid">
        <label>{scope==="一句话"?"归档模块":scope==="单元"?"教材单元":"知识模块"}<select value={point} onChange={e=>setPoint(e.target.value)}><option value="">全部</option>{(scope==="单元"?unitRows:moduleRows).map(x=><option key={x.id} value={x.id}>{x.name}</option>)}</select></label>
        <label>题源<select value={sourceMode} onChange={e=>setSourceMode(e.target.value as SourceMode)}>
          <option value="prefer">题库优先，AI 补缺</option><option value="only">仅用题库</option><option value="new">全部新出</option>
        </select></label>
        {sourceMode!=="only"&&<label>生成模型<select value={model} onChange={e=>setModel(e.target.value)}>
          <option value="">跟随 API 设置</option><option value="deepseek-v4-flash">DeepSeek V4 Flash</option>
          <option value="deepseek-v4-pro">DeepSeek V4 Pro</option></select></label>}
        <label>试卷难度<select value={difficultyLevel} onChange={e=>setDifficultyLevel(e.target.value as DifficultyLevel)}>
          {Object.entries(difficultyLevels).map(([k,label])=><option key={k} value={k}>{label}</option>)}</select></label>
      </div>
      <details className="pe-advanced"><summary>自选题量与题库试排{fixedQuotas?" · 共 "+entries.reduce((n,[,v])=>n+v,0)+" 题":""}</summary>
        {toggle("按下方题量出卷",fixedQuotas,setFixedQuotas)}
        <div className="pe-controls">{Object.keys(quotas).map(k=>number(kinds[k],quotas[k],n=>{
          setFixedQuotas(true);setQuotas({...quotas,[k]:n});
        },100))}</div>
        {fixedQuotas&&<div className="pe-controls">{entries.map(([k])=>number(
          kinds[k]+"每题分值",marks[k]??1,n=>setMarks({...marks,[k]:n}),100,1,1))}</div>}
        <div className="pe-actions"><button type="button" onClick={()=>void act(previewStock)}>仅题库试排</button>
          <button type="button" onClick={()=>void act(generate)}>仅 AI 补题入库</button></div>
      </details>
      <details className="pe-advanced"><summary>高级配额与排重（可选）</summary><div className="pe-grid">{!english&&<label>学段<select aria-label="学段" value={stage} onChange={e=>setStage(e.target.value)}>{["小学","初中","高中"].map(s=><option key={s}>{s}</option>)}</select></label>}{english&&<><label>年级<select aria-label="年级" value={grade} onChange={e=>G(e.target.value)}><option value="">全部年级</option>{grades.map(x=><option key={x}>{x}</option>)}</select></label>
      <label>教材版本<select aria-label="教材版本" value={edition} onChange={e=>E(e.target.value)}><option value="">全部版本</option>{["浙教版","人教版","外研版"].map(x=><option key={x}>{x}</option>)}</select></label></>}<label>学生<select aria-label="学生" value={student} onChange={e=>S(e.target.value)}><option value="">不限学生</option>{students.map(s=><option key={s.id} value={s.id}>{s.name}</option>)}</select></label>
      {number("排除最近天数",days,D,36500)}
      {number("目标分钟",duration,M,10000,.5)}</div>
      {toggle("库存不足时允许历史 AI 题",includeReady,setReady)}
      <h3>考点权重</h3>
      {weights.map((w,i)=><div className="pe-weight" key={i}><label>考点<select value={w.id} required onChange={e=>W(weights.map((x,j)=>j===i?{...x,id:e.target.value}:x))}><option value="">选择考点</option>{points.map(p=><option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
        {number("权重",w.value,n=>W(weights.map((x,j)=>j===i?{...x,value:n}:x)),10000,.1)}
        <button type="button" onClick={()=>{W(weights.filter((_,j)=>j!==i));R(null);}}>移除</button></div>)}
      <button type="button" onClick={()=>{W([...weights,{id:"",value:1}]);R(null);}}>添加考点</button>
</details>
      <div className="pe-submit"><button className="primary" type="submit">按要求组卷</button></div>
      {busy&&<p className="pe-busy-bar" role="status"><span>正在处理出题任务…</span>{generationJob&&<button type="button" onClick={()=>void api("/api/v1/jobs/"+generationJob+"/cancel","POST").catch(e=>X(e.message))}>停止 / 取消出题</button>}</p>}
      {generation&&<p role="status">{generation}</p>}</fieldset></form>
    {job&&!paper&&<BatchJobProgressPanel key={job} jobId={job} onMissing={forgetJob}
      renderOutput={(item,jobId)=><ExamOutputs item={item} jobId={jobId}/>}/>}
    {previousPreview&&!paper&&<button onClick={()=>R(previousPreview)}>返回补缺前的题库试排</button>}
    {paper&&<>{Object.values(paper.remaining).some(n=>n>0)&&<div className="pe-shortfall"><span>还缺 {Object.entries(paper.remaining).filter(([,v])=>v>0).map(([k,n])=>kinds[k]+" "+n+" 题").join("、")}</span>
      <button disabled={busy} onClick={()=>void act(()=>submitPaper(true))}>保留已选题，AI 补缺</button></div>}
      <div className="pe-results"><section className="panel pe-sheet"><div className="pe-heading"><h2>{paper.status==="COMPLETE"?"完整试卷":"部分试卷"} · {paper.question_ids.length} 题</h2><div className="actions">{toggle("仅看原库/真题",bankOnlyView,setBankOnlyView)}{toggle("显示答案与解析",answers,showAnswers)}</div></div>
      {[...grouped].map(([kind,allRows],i)=>{
        const rows = bankOnlyView ? allRows.filter(q=>!paper.ai_unverified_ids.includes(q.id)&&!paper.ai_ready_ids.includes(q.id)) : allRows;
        if(!rows.length)return null;
        return <section key={kind}><h3>{"一二三四五六七八九十"[i]}、{kinds[kind]||kind}</h3>{rows.map((q,j)=>{
          const isAi=paper.ai_unverified_ids.includes(q.id)||paper.ai_ready_ids.includes(q.id);
          return <article key={q.id} data-id={q.id} className={highlight===q.id?"pe-changed":""}>
        <div className="pe-heading"><span className="source-tag" data-kind={isAi?"ai":"bank"}>{paper.ai_unverified_ids.includes(q.id)?"AI 题 · 待验算":paper.ai_ready_ids.includes(q.id)?"AI 题 · 已检":"原库真题"}</span><button disabled={busy} onClick={()=>void act(()=>swap(q.id))}>换一题</button></div>
        {q.passage&&q.passage!==rows[j-1]?.passage&&<p>{q.passage}</p>}<p><b>{++serial}. </b><Formula>{edits[q.id]?.stem??q.stem}</Formula></p>
        <div className={q.options.length===4 && q.options.every(o=>o.length<=18 && !/\\(?:frac|sqrt|begin)/.test(o))?"pe-options-short":""}>{q.options.map((o,index)=><div key={index}>{String.fromCharCode(65+index)}. <Formula>{o}</Formula></div>)}</div>
        <details><summary>修改本卷题目</summary><label>题目分值<input type="number" min="1" max="100" value={edits[q.id]?.score??q.score} onChange={e=>editQuestion(q.id,{score:Number(e.target.value)})}/></label>
        <label>题干<textarea value={edits[q.id]?.stem??q.stem} onChange={e=>editQuestion(q.id,{stem:e.target.value})}/></label>
        <label>答案（每行一项）<textarea value={(edits[q.id]?.answers??q.answers).join("\n")} onChange={e=>editQuestion(q.id,{answers:e.target.value.split("\n")})}/></label><label>一句话修改要求<input value={rewrite[q.id]||""} onChange={e=>setRewrite(old=>({...old,[q.id]:e.target.value}))}/></label><button disabled={busy||!rewrite[q.id]?.trim()} onClick={()=>void act(()=>rewriteOne(q))}>AI 重写并入库</button></details>
        {answers&&<div className="pe-answer"><b>答案　<Formula>{(edits[q.id]?.answers??q.answers).join(" / ")}</Formula></b><p><Formula>{q.explanation}</Formula></p></div>}</article>;})}</section>;})}</section>
      <aside><section className="panel pe-export"><h2>导出试卷</h2><label>试卷标题<input value={title} maxLength={120} onChange={e=>setTitle(e.target.value)}/></label><label>卷头<textarea value={heading} onChange={e=>setHeading(e.target.value)}/></label><label>答题留白<select value={spacing} onChange={e=>setSpacing(e.target.value)}><option value="compact">紧凑</option><option value="loose">宽松</option></select></label><p>总分 {paper.questions.reduce((sum,q)=>sum+(edits[q.id]?.score??q.score),0)} 分</p>{segment("下载版本",[["student","学生卷"],["teacher","教师解析"],["both","师生双版"]],formatEdition,setFormatEdition)}
      <div className="pe-formats">{["pdf","docx"].map(f=><button key={f} disabled={busy||!paper.question_ids.length} onClick={()=>void act(()=>download(f))}>{f==="pdf"?"PDF":"Word"}</button>)}</div></section>
      <section className="panel pe-health"><h2>试卷体检</h2><h3>难度分布</h3><div className="pe-hist">{paper.report.difficulty_histogram.map(b=><div key={b.lower}><small>{b.count}</small><i style={{height:36*b.count/Math.max(1,...paper.report.difficulty_histogram.map(x=>x.count))}}/><small>{b.upper}</small></div>)}</div>
      <p>考点覆盖　{new Set(paper.questions.flatMap(q=>q.points)).size} 项</p><p>预计用时　{paper.report.estimated_duration_min} 分钟</p><p>组卷耗时　{Math.round(paper.report.solve_time_ms)} 毫秒</p><p>相似排重　{paper.report.conflict_pair_count} 对</p>
      <details><summary>组卷说明</summary><p>{paper.diagnostic.human_summary}</p>{paper.report.kp_radar.map(m=><p key={m.kp_id}>{points.find(p=>p.id===m.kp_id)?.name || "未命名考点"}　{m.actual} / {m.target}</p>)}</details></section></aside></div></>}
    <WrongVariantsPanel subject={subject} students={students} student={student} onSelectStudent={S} />
    <details className="panel pe-maintenance"><summary>相似题核对与互斥维护</summary>
    <form onChange={()=>{C(null);I({});N("");}} onSubmit={e=>{e.preventDefault();void act(async()=>{
      C(await api<Check>(engine+"/dedup/check","POST",qid?{question_id:Number(qid),subject_id:subject}:
        {stem,options:options.split("\n").map(s=>s.trim()).filter(Boolean),passage,subject_id:subject}));I({});N("");
    });}}><fieldset disabled={busy} className="panel">
    <label>已有题号<input type="number" min="1" step="1" value={qid} onChange={e=>Q(e.target.value)} placeholder="填写题号可核对并豁免"/></label>
    {!qid&&<><label>待查题干<textarea required value={stem} onChange={e=>H(e.target.value)}/></label><details><summary>选项与共用语篇</summary>
      <label>选项（每行一项）<textarea value={options} onChange={e=>O(e.target.value)}/></label><label>共用语篇<textarea value={passage} onChange={e=>V(e.target.value)}/></label></details></>}
    <div className="pe-actions"><button type="submit">查找相似题</button><button type="button" onClick={()=>void act(async()=>{
      const data=await api<{conflict_pair_count:number}>(engine+"/dedup/rebuild-conflicts?subject_id="+encodeURIComponent(subject),"POST");N("排重索引已更新，共识别相似题 "+data.conflict_pair_count+" 对");R(null);
    })}>更新相似题排重</button></div>{note&&<p role="status">{note}</p>}
    {check&&<div aria-label="相似候选"><p>{check.reason}</p>{check.matches.map(m=><div className="pe-match" key={m.question_id}>
      <strong>#{m.question_id} · {(m.score*100).toFixed(1)}%</strong><p>{m.stem}</p>
      {qid&&<button type="button" disabled={!!ignored[m.question_id]} onClick={()=>void act(async()=>{
        const x=await api<{effective_conflict:boolean}>(engine+"/dedup/conflicts/"+qid+"/"+m.question_id+"/ignored","PUT");
        I({...ignored,[m.question_id]:x.effective_conflict?"已放行自动相似判定，保留人工互斥":"已放行此对相似判定"});R(null);
      })}>{ignored[m.question_id]||"允许同卷出现"}</button>}</div>)}</div>}
    </fieldset></form></details>{busy&&<p role="status">正在处理… {generationJob&&<button onClick={()=>void api("/api/v1/jobs/"+generationJob+"/cancel","POST").catch(e=>X(e.message))}>停止 / 取消出题</button>}</p>}</div>;
}
