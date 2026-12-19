import { MethodFields } from "./card-fields";
import React,{useState} from "react";
import {Choice,Field,Form,Load,request,useAction,useData,usePreview} from "./shared";
import {Segments} from "./design";

export function AddPoint({subject,onSaved}) {
  const a=useAction();
  return <details><summary>新增章节主题与考点</summary><Form action={(d,form)=>a.run(async()=>{
    const r=await request("/library/"+subject+"/points","POST",Object.fromEntries(d));
    form.reset();onSaved(r.point);return "考点已保存";
  })}><Field label="章节或主题"><input name="topic" required/></Field>
    <Field label="考点名称"><input name="name" required/></Field><button disabled={a.busy}>保存考点</button></Form>{a.notice}</details>;
}

export function Directory({subject,refresh,modules,tree,selection,select}) {
  const a=useAction(),[anchorSet,setAnchors]=useState(null);
  const {mode,version=0,book="",chapter="",module,point=""}=selection;
  const books=tree.data?.[version]?.books||{};
  const volumes=Object.keys(books).filter(k=>(k!=="学科考点" || k===book) && books[k].some(c=>Object.keys(c.points||{}).length));
  const chapters=books[book]||[];
  return <div className="tree"><Segments label="目录视角" value={mode} items={[["module","按知识模块"],["book","按教材册次"]]} onChange={mode=>select({mode})}/>
    {mode==="module"&&module&&<div><button disabled={a.busy} onClick={()=>a.run(async()=>{
      setAnchors({id:module,rows:await request("/library/"+subject+"/modules/"+encodeURIComponent(module)+"/anchors","POST",{})});
    })}>整理考点匹配词</button>{anchorSet?.id===module&&<><p>{anchorSet.rows.map(r=>[r.textbook_unit,...r.keywords].filter(Boolean).join(" · ")).join("；")}</p>
    <button disabled={a.busy} onClick={()=>a.run(async()=>{const r=await request("/library/"+subject+"/modules/"+encodeURIComponent(module)+"/collect","POST",anchorSet.rows);
      refresh();return "新增 "+r.added+" 条考点关联";})}>将匹配题归入模块</button></>}{a.notice}</div>}
    {mode==="module"?<><Load state={modules}/>{!!modules.data?.length&&<button onClick={()=>select({mode})}>全部模块</button>}{modules.data?.map(m=><div key={m.id}>
    <button className="catalog-module" aria-pressed={m.id===module} onClick={()=>select({mode,module:m.id})}>
      <span>{m.name}</span><small>{m.total}题</small>
      <span className="card-tag" data-ready={Boolean(m.card_status)}>{m.card_status ? "已有卡" : "未生成"}</span>
    </button>
    {module===m.id&&m.points.map(p=><button key={p.id} aria-pressed={point===p.id} onClick={()=>select({mode,module:m.id,point:p.id})}>{p.name}</button>)}</div>)}</>:
    <><Load state={tree}/><VolumeEditor key={subject} subject={subject} refresh={refresh} books={books}/>{tree.data?.length>1&&<Choice label="教材版本" value={version} items={tree.data.map((v,i)=>[i,v.title])} onChange={v=>select({mode,version:+v})}/>}
    {!!volumes.length&&<Choice label="教材册次" value={book} items={[["","选择册次"],...volumes.map(v=>[v,v])]} onChange={book=>select({mode,version,book})}/>}
    {book&&<Choice label="单元 / 章节" value={chapter} items={[["","全部单元"],...chapters.flatMap((c,i)=>Object.keys(c.points||{}).length?[[i,c.title]]:[])]} onChange={chapter=>select({mode,version,book,chapter})}/>}
    {chapter!==""&&chapters[chapter]&&<Choice label="考点" value={point} items={[["","本单元全部考点"],...Object.entries(chapters[chapter].points)]} onChange={point=>select({...selection,point})}/>}</>}</div>;
}

export function Methods({root}) {
  const [seq,R]=useState(0), [term,Q]=useState(""), [adding,A]=useState(null);
  const state=useData(root+"/methods",seq), action=useAction();
  const rows=state.data||[];
  function editor(row) {
    return <Form key={row.key+":"+row.revision} action={d=>action.run(async()=>{
      await request(root+"/methods","PUT",{key:row.key,body:JSON.parse(d.get("body")),enabled:!!d.get("enabled"),revision:row.revision});
      A(null);R(n=>n+1);return "方法卡已保存";
    })}><MethodFields initial={row.body}/>
    <label><input name="enabled" type="checkbox" defaultChecked={row.enabled}/>启用</label><button>保存方法卡</button></Form>;
  }
  return <><Load state={state}/><Field label="搜索方法卡"><input type="search" value={term} onChange={e=>Q(e.target.value)}/></Field>
    <strong>共 {rows.length} 张方法卡</strong><div className="actions"><button onClick={()=>A({title:"",principle:"",steps:[]})}>新建方法卡</button>
    <details><summary>高级导入/导出</summary><Field label="导入方法卡"><input type="file" accept=".json" onChange={e=>{const f=e.target.files[0];if(f)action.run(async()=>{A(JSON.parse(await f.text()));return "请核对后保存";});}}/></Field></details></div>
    {adding&&editor({key:"",revision:0,body:adding,enabled:true})}{action.notice}
    {rows.filter(r=>JSON.stringify(r).toLowerCase().includes(term.trim().toLowerCase())).map(r=><details key={r.key}><summary>{r.title} · {r.origin} · {r.layer==="runtime"?"教学中使用":"归档参考"} · {r.enabled?"启用":"停用"}</summary>
    <p>{r.body.principle||r.body.runtime_rule}</p>{editor(r)}</details>)}</>;
}

export function PackSettings({root, state, refresh}) {
  const a = useAction();
  const data = state.data;
  if (!data) return <Load state={state}/>;
  return <Form action={fields=>a.run(async()=>{
    const constitution = Object.fromEntries(Object.keys(data.labels).map(key=>[key, fields.get(key)]));
    const assessments = Object.fromEntries(Object.entries(data.assessments).map(([name, preset], i) => [
      fields.get("name-"+i).trim(), {
        minutes: Number(fields.get("minutes-"+i)),
        sections: preset.sections.map((_, j) => Object.fromEntries(["type","count","score","lines"].map(key => {
          const value = fields.get([key,i,j].join("-"));
          return [key,key==="type" ? value : Number(value)];
        }))),
      },
    ]));
    await request(root+"/pack-settings","PUT",{reference:data.reference, constitution, assessments,
      layout:{preset:fields.get("preset")}});
    refresh();
    return "学科设置已保存";
  })}>
    <Field label="Word 排版"><select name="preset" defaultValue={data.layout.preset}>
      <option value="primary_grid">小学 · 大行距</option>
      <option value="standard_a4">初中 · 标准 A4</option>
      <option value="dense_a4">高中 · 紧凑 A4</option>
    </select></Field>
    <h3>学科宪法</h3>
    <div className="constitution-fields">{Object.entries(data.labels).map(([key,label]) =>
      <Field key={key} label={label}><textarea name={key} defaultValue={data.constitution[key]}
        required maxLength={1800} rows={3}/></Field>)}</div>
    <h3>组卷模板</h3>
    {Object.entries(data.assessments).map(([name, preset], i) => <fieldset key={name}>
      <legend>{name}</legend>
      <div className="pack-template-fields">
        <Field label="模板名称"><input name={"name-"+i} defaultValue={name} required maxLength={50}/></Field>
        <Field label="用时（分钟）"><input type="number" name={"minutes-"+i} defaultValue={preset.minutes} required min={1} max={180}/></Field>
      </div>
      {preset.sections.map((row,j)=><div key={j} className="pack-template-fields">
        <Field label="题型"><select name={["type",i,j].join("-")} defaultValue={row.type}>
          <option value="choice">选择题</option><option value="fill">填空题</option><option value="solution">解答题</option>
        </select></Field>
        {[["count","题量",1,40],["score","每题分值",1,100],["lines","作答留白（行）",0,20]].map(([key,label,min,max])=>
          <Field key={key} label={label}><input type="number" name={[key,i,j].join("-")} defaultValue={row[key]} required min={min} max={max}/></Field>)}
      </div>)}
    </fieldset>)}
    <button className="primary" disabled={a.busy}>保存学科设置</button>
    {a.notice}
  </Form>;
}

function VolumeEditor({subject,refresh,books}) {
  const [stage,setStage]=useState("初中"),[edition,setEdition]=useState("");
  const [book,B]=useState(""), [source,S]=useState(""), [rows,R]=useState(null), [version,V]=useState(null);
  const a=useAction(),preview=usePreview(),root="/library/"+subject;
  function reset(set,value){set(value);R(null);V(null);}
  return <details><summary>补充单册目录</summary><Field label="册次"><input value={book} onChange={e=>reset(B,e.target.value)}/></Field>
    <Field label="学段"><select value={stage} onChange={e=>reset(setStage,e.target.value)}>{["小学","初中","高中"].map(s=><option key={s}>{s}</option>)}</select></Field>
    <Field label="教材版本"><input value={edition} onChange={e=>reset(setEdition,e.target.value)}/></Field>
    <Field label="拍摄或选择目录照片"><input type="file" accept="image/*" capture="environment" onChange={e=>{
      const file=e.target.files?.[0];if(file)a.run(async()=>{
        const r=await preview.run(root+"/volume-photo",file);reset(S,r.text);
      });
    }}/></Field>{preview.button}
    <Field label="粘贴教材目录（手工可每行填写“单元｜考点、考点”）"><textarea value={source} onChange={e=>reset(S,e.target.value)}/></Field>
    <button disabled={a.busy||!source.trim()||!book.trim()} onClick={()=>a.run(async()=>{
      R(await request(root+"/volume-draft","POST",{book,text:source,stage,edition}));V(null);
    })}>AI 起草本册单元与考点</button>
    <button disabled={a.busy||!book.trim()||!source.trim()} onClick={()=>{R(source.trim().split(/\r?\n/).map(line=>{
      const [title,points]=line.split(/[|｜]/);return {title,points:(points||title).split("、")};
    }));V(null);}}>手工整理目录</button>
    {rows&&<section><h3>目录预览 · {book}</h3><p>原版 {books[book]?.length||0} 个单元 · 新版 {rows.length} 个单元</p>
    {rows.map((r,i)=><fieldset key={i}><Field label="新增单元"><input disabled={!!version} value={r.title} onChange={e=>R(rows.map((v,j)=>j===i?{...v,title:e.target.value}:v))}/></Field>
    <Field label="考点（每行一个）"><textarea disabled={!!version} value={r.points.join("\n")} onChange={e=>R(rows.map((v,j)=>j===i?{...v,points:e.target.value.split("\n")}:v))}/></Field></fieldset>)}
    {!version?<button disabled={a.busy} onClick={()=>a.run(async()=>{V(await request(root+"/volume-version","POST",{book,chapters:rows,replace:Boolean(books[book])}));return "新版本已保存";})}>保存为新包版本</button>:
    <button disabled={a.busy} onClick={()=>a.run(async()=>{await request("/packs/activate","POST",version);refresh();R(null);V(null);return "已激活新目录";})}>确认激活新版本</button>}</section>}{a.notice}</details>;
}
