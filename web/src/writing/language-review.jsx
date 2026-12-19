import React,{useState} from "react";
import {request,useData,useAction} from "../shared";
import {Progress} from "../prep";

export function LanguageWriting({subject}){
  const root="/library/"+subject;
  const [term,search]=useState(""),[ids,setIds]=useState([]),[essay,write]=useState(""),[instruction,setInstruction]=useState("");
  const [job,setJob]=useState(null),[result,setResult]=useState(""),[pending,setPending]=useState(false);
  const data=useData(root+"/writing-corpus?term="+encodeURIComponent(term)),action=useAction();
  return <section className="writing-work language-writing"><h1>作文批改与语料</h1><label>作文要求<textarea rows={3} placeholder="题目、字数和本次批改重点" value={instruction} maxLength={3000} onChange={e=>setInstruction(e.target.value)}/></label>
    <label>作文原文<textarea rows={9} placeholder="粘贴作文，保留原有段落" value={essay} maxLength={16000} onChange={e=>write(e.target.value)}/></label>
    <details><summary>从本学科语料中选参考</summary><label>检索词语或例句<input value={term} onChange={e=>{search(e.target.value);setIds([])}}/></label>
      {data.data?.map(r=><label key={r.id}><input type="checkbox" checked={ids.includes(r.id)} onChange={e=>setIds(e.target.checked?[...ids,r.id]:ids.filter(id=>id!==r.id))}/>{r.front}　{r.example||r.meaning}</label>)}
      {data.data?.length===0&&<p>没有匹配语料。可在本学科知识库添加记忆卡或更换检索词。</p>}</details>
    <button className="primary" disabled={action.busy||pending||!essay.trim()||!instruction.trim()} onClick={()=>action.run(async()=>{
      const r=await request(root+"/writing-review","POST",{essay,instruction,query:term,examples:ids});setJob(r.job_id);setPending(true);setResult("");
    })}>{pending ? "正在批改…" : "生成作文反馈"}</button>
    <Progress job={job} onDone={e=>{setPending(false);if(e.status==="done")action.run(async()=>setResult((await request(root+"/writing-review/"+job)).feedback))}}/>
    {action.notice}{result&&<p style={{whiteSpace:"pre-wrap"}}>{result}</p>}</section>;
}
