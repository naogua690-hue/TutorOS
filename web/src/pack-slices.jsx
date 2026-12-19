import React,{useRef,useState} from "react";
import {request,useAction,useData} from "./shared";
import {Progress} from "./prep";
import "./pack-slices.css";

function unitLabel(row){
  return `${row.book} · ${row.title}（${row.cards} 卡，${row.questions} 题）`;
}

export function PackSlices({subject}){
  const root="/library/"+subject+"/slices", storage="tutoros:slices:"+subject;
  const [revision,setRevision]=useState(0),[index,choose]=useState(0),[mode,setMode]=useState("all");
  const [job,setJob]=useState(()=>Number(sessionStorage.getItem(storage))||null);
  const [done,setDone]=useState(!job), action=useAction(), state=useData(root,revision);
  const rows=state.data||[], unit=rows[index];
  const [cal,setCal]=useState(null);
  const chooser=useRef(null);
  const next=rows.filter(r=>r.questions<r.target_questions||r.cards<r.target_cards).slice(0,2);
  const total=key=>next.reduce((sum,row)=>sum+row.remaining[key],0);
  function submit(units,mode){
    return action.run(async()=>{
      const result=await request(root,"POST",{units:units.map(r=>[r.book,r.index]),tier:units[0].tier,mode});
      sessionStorage.setItem(storage,String(result.job_id));setJob(result.job_id);setDone(false);
    });
  }
  function selectUnit(i){
    choose(i);
    chooser.current.open=false;
    chooser.current.querySelector("summary").focus();
  }
  return <details className="pack-slices"><summary>按单元继续建设学科包</summary>
    {state.error&&<p role="alert">{state.error}</p>}
    {unit && <><div className="slice-controls">
    <details className="slice-unit" ref={chooser}><summary><small>单元</small><span>{unitLabel(unit)}</span></summary>
      <div className="slice-unit-options" role="group" aria-label="选择单元">
        {rows.map((row,i)=><button type="button" key={row.book+":"+row.index} aria-pressed={i===index} onClick={()=>selectUnit(i)}>{unitLabel(row)}</button>)}
      </div>
    </details>
    <label className="field"><span>补全内容</span><select value={mode} onChange={e=>setMode(e.target.value)}><option value="cards">只补知识卡</option><option value="questions">只补题</option><option value="all">卡和题</option></select></label>
    <button disabled={!done||action.busy} onClick={()=>submit([unit],mode)}>补全此单元</button>
    </div><div className="actions">
    <button disabled={!done||action.busy} onClick={()=>action.run(async()=>setCal(await request("/library/"+subject+"/calibration")))}>校准教材目录</button>
    <button disabled={!done||action.busy||!next.length} onClick={()=>submit(next,"all")}>继续下 {next.length} 个待补单元</button>
    {!!next.length&&<small>下批待补 {total("cards")} 卡、{total("questions")} 题，约 {total("token_min")}–{total("token_max")} Token，{total("minute_min")}–{total("minute_max")} 分钟。</small>}
    </div>
    {cal&&<fieldset><legend>按手中教材核对单元和考点</legend>{Object.entries(cal.books).map(([book,units])=><details key={book}><summary>{book}</summary>{units.map((u,i)=>{
      const change=patch=>setCal(old=>({...old,books:{...old.books,[book]:old.books[book].map((x,j)=>j===i?{...x,...patch}:x)}}));
      return <section key={i}><label className="field"><span>单元名称</span><input value={u.title} onChange={e=>change({title:e.target.value})}/></label>
        <fieldset><legend>单元考点</legend><div className="slice-points">{Object.entries(cal.points).map(([key,name])=><label key={key}>
          <input type="checkbox" checked={u.points.includes(key)} onChange={e=>change({points:Object.keys(cal.points).filter(id=>id===key?e.target.checked:u.points.includes(id))})}/>
          <span>{name}</span>
        </label>)}</div></fieldset>
      </section>;
    })}</details>)}<button onClick={()=>setCal(null)}>取消</button><button onClick={()=>action.run(async()=>{await request("/library/"+subject+"/calibration","PUT",{reference:cal.reference,books:cal.books});setCal(null);setRevision(n=>n+1);return "已保存校准版本";})}>保存校准版本</button></fieldset>}
    </>}
    {job&&!done&&<button onClick={()=>action.run(()=>request("/packs/jobs/"+job+"/cancel","POST"))}>取消补全</button>}
    <Progress job={job} onDone={()=>{setDone(true);sessionStorage.removeItem(storage);setRevision(n=>n+1)}}/>{action.notice}</details>;
}
