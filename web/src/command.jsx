import React,{useState} from "react";
import {Modal} from "./design";
import {useData} from "./shared";
export function Commands({subject,open,onClose}) {
  const [q,Q]=useState(""),[cursor,C]=useState(0);
  const students=useData("/students?subject_id="+subject),tree=useData("/library/"+subject+"/tree");
  const rows=[
    {title:"发起出题",page:"prep",target:{compose:true}},
    {title:"开启扫码速记",page:"home",target:{pair:true}},
    ...(students.data||[]).map(s=>({title:s.name+" · "+s.grade,page:"students",target:{student:s.id}})),
    ...(tree.data||[]).flatMap((edition,v)=>Object.entries(edition.books||{}).flatMap(([book,chapters])=>chapters.flatMap((ch,c)=>Object.keys(ch.points||{}).length?[{title:book+" · "+ch.title,page:"library",target:{unit:{v,book,c}}}]:[])))
  ].filter(r=>r.title.toLowerCase().includes(q.trim().toLowerCase())).slice(0,45);
  const select=i=>{if(rows[i]){onClose();open(rows[i].page,rows[i].target);}};
  return <Modal label="快捷搜索" onClose={onClose}><h2>快捷搜索</h2>
    <input autoFocus aria-label="搜索学生、单元或操作" placeholder="搜索学生、单元或操作…" value={q} onChange={e=>{Q(e.target.value);C(0);}} onKeyDown={e=>{
      if(e.key==="Enter"){e.preventDefault();select(cursor);}
      if(["ArrowDown","ArrowUp"].includes(e.key)){e.preventDefault();const idx=Math.max(0,Math.min(rows.length-1,cursor+(e.key==="ArrowDown"?1:-1)));C(idx);document.getElementById("cmd-"+idx)?.scrollIntoView({block:"nearest"});}
    }}/>
    <div className="command-list">{rows.map((r,i)=><button id={"cmd-"+i} key={r.page+":"+JSON.stringify(r.target)} aria-current={i===cursor} onClick={()=>select(i)}>{r.title}<small>{{prep:"备课",home:"扫码",students:"学生",library:"单元"}[r.page]}</small></button>)}{!rows.length && <p>没有匹配的结果。</p>}</div>
  </Modal>;
}
