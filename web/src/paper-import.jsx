import {ScanQuestions,imageSheet} from "./scan-questions";
import React, {useRef, useState} from "react";
import {useAction, useData, request} from "./shared";

const qtypeNames = { choice: "选择题", fill: "填空题", solution: "解答题" };

function textOf(nodes,figure) {
  return nodes.map(node => {
    if(node.type==="inline_image")return figure(node.asset_id);
    if (node.type === "text") return node.text;
    if (node.type === "blank") return (node.question_no ? "___"+node.question_no+"___" : "____") + (node.clue || "");
    if (node.type === "math" && node.latex) return "$" + node.latex + "$";
    if (node.type === "annotation") return node.base_text+"（"+node.annotation+"）";
    throw Error("含插图、注音或未转写公式，请用画框识题保留原貌。");
  }).join("");
}

function blockText(block,figure) {
  if(block.type==="image")return figure(block.image.asset_id);
  if(block.type==="inline_image")return figure(block.asset_id);
  if(block.type==="paragraph")return textOf(block.inlines,figure);
  if(block.type==="answer_box")return "";
  if(block.type==="table")return block.rows.map(row=>row.map(c=>textOf(c.inlines,figure)).join("　｜　")).join("\n");
  if(block.type==="stimulus")return [block.title,...block.blocks.map(b=>blockText(b,figure))].filter(Boolean).join("\n");
  throw Error("此题含图片，请用画框识题保留图形。");
}

function preview(q, points, common=[],paper,subject) {
  try {
    const figures=[];
    function figure(id){
      const url="/api/v3/exam-engine/"+encodeURIComponent(paper)+"/figures/"+encodeURIComponent(id)+(subject?"?"+new URLSearchParams({subject_id:subject}):"");
      if(!figures.includes(url))figures.push(url);
      return "〔图 "+(figures.indexOf(url)+1)+"〕";
    }
    const type = {single_choice:"choice",fill_blank:"fill",short_answer:"solution"}[q.type];
    if (!type) throw Error("此题型请在原卷中核对。");
    const body = [...common,...q.blocks,...q.side_media].map(b=>blockText(b,figure)).filter(Boolean).join("\n");
    const stem = q.anchor_blank_id ? body+"\n请作答第 "+q.number+" 空。" : body;
    const matches = points.filter(p=>q.analysis.knowledge_tags.includes(p.name) || (p.name.length>1 && stem.includes(p.name)));
    return {number:q.number,stem,options:q.options.map(o=>textOf(o.inlines,figure)),answer:q.analysis.answer,
      explanation:q.analysis.explanation,qtype:type,point:matches.length===1?matches[0].id:"",
      figures,score:q.extra?.score || "",selected:false};
  } catch(err) { return {number:q.number,issue:err.message,selected:false}; }
}

function sectionRows(section,points,paper,subject) {
  let common=section.stimuli.filter(s=>s.before_question_index==null);
  return section.questions.flatMap((q,index)=>{
    const starts=section.stimuli.filter(s=>s.before_question_index===index);
    if(starts.length)common=starts;
    if(q.extra?.import_issue)return [{number:q.number,issue:q.extra.import_issue,selected:false}];
    if(!q.sub_questions.length)return [preview(q,points,common,paper,subject)];
    return q.sub_questions.map(child=>preview({...child,number:q.number+"（"+child.number+"）"},points,[...common,...q.blocks,...q.side_media],paper,subject));
  });
}

function mergeRetry(previous, incoming) {
  const remaining = new Set(previous);
  const merged = incoming.map(row => {
    const old = previous.find(r => remaining.has(r) && r.sourceKey === row.sourceKey);
    if (!old) return row;
    remaining.delete(old);
    return old.issue ? row : old;
  });
  // 手动框选、已保存以及老师改过的行不随一次页面重试丢失。
  return [...merged,...Array.from(remaining).filter(r=>!r.sourceKey||r.saved||r.edited)];
}

export function PaperImport({subject}) {
  const action=useAction(), modules=useData("/library/"+subject+"/modules");
  const [rows,setRows]=useState([]), [source,setSource]=useState(""), [notes,setNotes]=useState([]);
  const [scan,setScan]=useState(null);
  const [dragging,setDragging]=useState(false);
  const dragDepth=useRef(0), fileInput=useRef(null);
  const points=(modules.data||[]).flatMap(m=>m.points);
  function update(index, values) { setRows(old=>old.map((row,i)=>i===index?{...row,...values,edited:true}:row)); }
  function handleFile(file) {
    if (!file) return;
    const lower = file.name.toLowerCase();
    if (!lower.endsWith(".docx") && !lower.endsWith(".pdf")) return;
    action.run(() => choose(file));
  }
  async function choose(file,retry=false) {
    if(!file)return;
    if(!retry){setRows([]);setNotes([]);setScan(null);setSource(file.name);}
    const base="/api/v3/exam-engine";
    const subjectHeaders=subject?{"X-TutorOS-Subject":subject}:undefined;
    const subjectParams=subject?{subject_id:subject}:{};
    const reply=await fetch(base+"/import?"+new URLSearchParams({filename:file.name,...subjectParams}),{method:"POST",headers:subjectHeaders,body:file});
    const result=await reply.json();
    if(reply.ok&&file.name.toLowerCase().endsWith(".pdf")){
      setScan({file,pages:result.pages,failed:result.failed_pages,scanned:result.status==="unavailable"});
      if(result.status==="unavailable"){setNotes([result.detail]);return}
    }
    if(!reply.ok || result.status!=="imported")throw Error(result.detail || "试卷读取失败。");
    const response=await fetch(base+"/"+encodeURIComponent(result.paper_id)+"/ast?"+new URLSearchParams(subjectParams),{headers:subjectHeaders});
    if(!response.ok)throw Error("未能读取试卷预览。");
    const ast=await response.json();
    const incoming=ast.sections.flatMap(s=>sectionRows(s,points,result.paper_id,subject).map(r=>({
      ...r,sourceKey:JSON.stringify([s.title,r.number,r.stem,r.options,r.figures])
    })));
    setRows(old=>retry?mergeRetry(old,incoming):incoming);
    setNotes(ast.parse_warnings.map(w=>[w.location,w.message].filter(Boolean).join(" ")));

  }
  async function save() {
    let added=0,failed=0;
    for (const [i,r] of rows.entries()) {
      if(!r.selected || r.saved || r.issue)continue;
      try {
        await request("/library/"+subject+"/questions","POST",{stem:r.stem,options:r.options,
          answers:r.answer.split("\n").map(x=>x.trim()).filter(Boolean),explanation:r.explanation,qtype:r.qtype,
          point:r.point,score:Number(r.score),source_kind:"real",image_png:await imageSheet(r.figures||[]),origin:source+" "+(r.location||"")+" 第"+r.number+"题"});
        update(i,{saved:true,selected:false,error:""});added++;
      } catch(e) { update(i,{error:e.message});failed++; }
    }
    return "已入库 "+added+" 题"+(failed?"，另有 "+failed+" 题待核对。":"。");
  }
  const selectableIndices = rows.map((r, i) => (!r.issue && !r.saved ? i : -1)).filter(i => i >= 0);
  const selectedCount = rows.filter(r => r.selected).length;
  const allSelected = selectableIndices.length > 0 && selectableIndices.every(i => rows[i].selected);
  return <details className="panel pi-panel"><summary>整卷拆题与批量入库</summary><fieldset className="pi-fieldset" disabled={action.busy}>
    <div className="capture-drop pi-drop" data-dragging={dragging}
      onDragEnter={e=>{if(!e.dataTransfer?.types?.includes("Files"))return;e.preventDefault();dragDepth.current++;setDragging(true);}}
      onDragOver={e=>{if(!e.dataTransfer?.types?.includes("Files"))return;e.preventDefault();e.dataTransfer.dropEffect="copy";}}
      onDragLeave={()=>{dragDepth.current=Math.max(0,dragDepth.current-1);if(!dragDepth.current)setDragging(false);}}
      onDrop={e=>{e.preventDefault();dragDepth.current=0;setDragging(false);handleFile(e.dataTransfer.files?.[0]);}}>
      <div className="capture-drop-copy">
        <strong role="status">{dragging ? "松开即可读取试卷" : source ? `已选择：${source}` : "拖入 Word（.docx）或 PDF 试卷"}</strong>
        <small>支持整卷自动拆题，或对扫描件 PDF 框选入库</small>
      </div>
      <input ref={fileInput} hidden className="pi-file-hidden" type="file" accept=".docx,.pdf" onChange={e=>{const file=e.target.files[0];e.target.value="";handleFile(file);}}/>
      <button type="button" className="pi-upload-btn" onClick={()=>fileInput.current?.click()}>选择 Word / PDF</button>
    </div>
    {scan?.failed?.length>0&&<p>第 {scan.failed.join("、")} 页待识别。
      <button type="button" onClick={()=>action.run(()=>choose(scan.file,true))}>仅重试失败页</button>
    </p>}
    {scan&&<details open={scan.scanned}><summary>按原页框选材料与题目</summary><ScanQuestions file={scan.file} pages={scan.pages} subject={subject} add={row=>setRows(old=>[...old,row])}/></details>}
    {notes.map((n,i)=><p key={i} className="muted">{n}</p>)}
    {!!rows.length&&<div className="pi-toolbar">
      <span>共拆出 {rows.length} 题 · 已选 {selectedCount} 题</span>
      <div className="actions">
        {selectableIndices.length>0&&<button type="button" onClick={()=>setRows(old=>old.map(r=>!r.issue&&!r.saved?{...r,selected:!allSelected}:r))}>{allSelected?"取消全选":"全选可入库题"}</button>}
        <button type="button" className="primary" disabled={!selectedCount} onClick={()=>action.run(save)}>核对后将勾选题入库（{selectedCount}）</button>
      </div>
    </div>}
    {rows.map((r,i)=><article key={i} className="pi-card" data-saved={Boolean(r.saved)}>
      <div className="pi-card-head">
        <label className="pi-check"><input type="checkbox" disabled={!!r.issue||r.saved} checked={r.selected} onChange={e=>update(i,{selected:e.target.checked})}/><strong>第 {r.number} 题</strong></label>
        <div className="pi-card-tags">
          {r.qtype&&<span className="source-tag" data-kind="bank">{qtypeNames[r.qtype]||r.qtype}</span>}
          {r.saved&&<span className="pi-status" data-state="saved">已入库</span>}
          {r.issue&&<span className="pi-status" data-state="issue">需核对</span>}
        </div>
      </div>
      {r.issue?<p role="status" className="muted">{r.issue}</p>:<div className="pi-card-body">
        <label className="field pi-stem"><span>题干</span><textarea rows={3} disabled={r.saved} value={r.stem} onChange={e=>update(i,{stem:e.target.value})}/></label>
        {r.location&&<p className="muted">{r.location}</p>}
        {!!r.figures?.length&&<div className="pi-figures">{r.figures.map((src,j)=><img key={j} src={src} alt={"第"+r.number+"题 图"+(j+1)}/>)}</div>}
        {!!r.options?.length&&<div className="pi-options">{r.options.map((o,j)=><div key={j}><span>{String.fromCharCode(65+j)}.</span><span>{o}</span></div>)}</div>}
        <div className="pi-meta-grid pi-meta-top">
          <label className="field"><span>对应考点</span><select disabled={r.saved} value={r.point} onChange={e=>update(i,{point:e.target.value})}><option value="">未分类</option>{points.map(p=><option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
          <label className="field"><span>分值</span><input type="number" min="1" max="100" disabled={r.saved} value={r.score} onChange={e=>update(i,{score:e.target.value})}/></label>
        </div>
        <div className="pi-meta-grid pi-meta-bottom">
          <label className="field"><span>答案</span><textarea rows={2} disabled={r.saved} value={r.answer} onChange={e=>update(i,{answer:e.target.value})}/></label>
          <label className="field"><span>解析或采分依据</span><textarea rows={2} disabled={r.saved} value={r.explanation} onChange={e=>update(i,{explanation:e.target.value})}/></label>
        </div>
        {r.error&&<p role="alert">{r.error}</p>}
      </div>}
    </article>)}
    {!!rows.length&&<div className="pi-footer"><button type="button" className="primary" disabled={!selectedCount} onClick={()=>action.run(save)}>核对后将勾选题入库（{selectedCount}）</button></div>}</fieldset>{action.notice}</details>;
}
