import React,{useEffect,useRef,useState} from "react";
import {createPortal} from "react-dom";
import {request,useData} from "./shared";
import "./subject-rules.css";

const blocks={blueprint:"题型设计",constraints:"学科约束",distractors:"干扰项设计",rubric:"评分要求",exemplars:"示范题"};
const checks={arithmetic_check:"本机算术验算",chem_balance_check:"化学式守恒检查",orphan_figure_check:"检查缺失题图",strict_option_latex:"规范选项公式"};
const SECTION_TYPES=[
  {value:"reading",label:"阅读理解"},
  {value:"task_reading",label:"任务型阅读"},
  {value:"cloze",label:"完形填空"},
  {value:"word_bank",label:"选词填空"},
  {value:"translation",label:"段落翻译"},
  {value:"grammar",label:"语法填空"},
  {value:"choice",label:"选择题"},
  {value:"fill",label:"填空题"},
  {value:"short_answer",label:"解答与材料题"},
  {value:"writing",label:"书面表达"},
];
const SECTION_LABELS=Object.fromEntries(SECTION_TYPES.map(t=>[t.value,t.label]));
let uidSeed=0;
const nextUid=()=>`bp_${++uidSeed}`;
const formatScore=n=>{
  const rounded=Math.round((Number(n)||0)*100)/100;
  return Number.isInteger(rounded)?String(rounded):String(rounded);
};
const normalizeBlueprint=list=>Array.isArray(list)?list.map(item=>({
  _id:item?._id||nextUid(),
  title:String(item?.title??""),
  section_type:String(item?.section_type||"choice"),
  count:Number.isFinite(Number(item?.count))?Math.max(1,Math.round(Number(item.count))):1,
  score_each:Number.isFinite(Number(item?.score_each))?Math.max(0,Math.round(Number(item.score_each)*100)/100):1,
  instruction:String(item?.instruction??""),
})):[];
const serializeDraft=d=>({
  base_card_id:d.base_card_id,
  custom_notes:d.custom_notes,
  block_overrides:d.block_overrides,
  check_switches:d.check_switches,
  exam_blueprint:(d.exam_blueprint||[]).map(({title,section_type,count,score_each,instruction})=>({
    title:title.trim()||SECTION_LABELS[section_type]||"大题",
    section_type,
    count,
    score_each,
    instruction:instruction.trim(),
  })),
});
const fields=({base_card_id,custom_notes,block_overrides,check_switches,exam_blueprint})=>({
  base_card_id,custom_notes,block_overrides,check_switches,exam_blueprint:normalizeBlueprint(exam_blueprint),
});
const estimateUnits=text=>(String(text||"").match(/[\u3400-\u9fff]|[A-Za-z0-9_]{1,4}|[^\s\w]/g)||[]).length;

export function RuleButton({subject,inline=false,kinds=["choice"],stage="初中"}){
  const [revision,reload]=useState(0),[open,setOpen]=useState(false);
  const path="/library/"+encodeURIComponent(subject)+"/rules";
  const saved=useData(path,revision);
  return <><button type="button" className="rule-trigger" onClick={()=>setOpen(true)}>{inline?"规范："+(saved.data?.base_name||"…")+"（"+(saved.data?.customized?"已定制":"内置")+"）· 调整":"出题规范"}</button>
    {open&&saved.data&&createPortal(<Drawer initial={saved.data} path={path} subject={subject} kinds={kinds} stage={stage} close={()=>{setOpen(false);reload(n=>n+1)}}/>,document.body)}
    {open&&saved.error&&<span role="alert">{saved.error}</span>}</>;
}

function Drawer({initial,path,subject,kinds,stage,close}){
  const dialog=useRef(null),confirmRef=useRef(null),templates=useData("/rule-templates");
  const [draft,setDraft]=useState(()=>fields(initial)),[view,setView]=useState(initial),[busy,setBusy]=useState(false);
  const [message,tell]=useState(""),[sample,setSample]=useState(""),[confirm,setConfirm]=useState(false);
  const [editing,edit]=useState({}),[suggestion,setSuggestion]=useState(null);
  const kindsKey=kinds.join(",");
  useEffect(()=>{dialog.current.showModal();const el=dialog.current;return ()=>el.close()},[]);
  useEffect(()=>{if(confirm)confirmRef.current?.scrollIntoView({block:"nearest",behavior:"smooth"})},[confirm]);
  useEffect(()=>{
    let active=true;
    const timer=setTimeout(()=>request(path+"/preview","POST",{...serializeDraft(draft),kinds:kindsKey.split(","),stage}).then(r=>{if(active)setView(r)}).catch(e=>{if(active)tell(e.message)}),140);
    return ()=>{active=false;clearTimeout(timer)};
  },[path,draft,kindsKey,stage]);
  const change=(key,value)=>setDraft(d=>({...d,[key]:value}));
  const setBlock=(key,value)=>setDraft(d=>({...d,block_overrides:{...d.block_overrides,[key]:value}}));
  async function act(fn){setBusy(true);tell("");try{await fn()}catch(e){tell(e.message)}finally{setBusy(false)}}
  return <dialog ref={dialog} className="rule-drawer" aria-labelledby="rule-title" onCancel={close}><header><h2 id="rule-title">出题规范</h2><button onClick={close} aria-label="关闭规范">关闭</button></header>
    <section className="rule-body">
    <div className="rule-note"><p>这里保存学科默认规范。出卷时指定的题型、题数、分值和顺序优先。</p></div>
    <label>继承底座<select value={draft.base_card_id} onChange={e=>{
      const next=templates.data.find(t=>t.id===e.target.value);
      setDraft(d=>({...d,base_card_id:next.id,check_switches:next.switches,...(!d.exam_blueprint.length&&Array.isArray(next.exam_blueprint)?{exam_blueprint:normalizeBlueprint(next.exam_blueprint)}:{})}));tell("已切换底座，保留已填写的专属要求与规范块。");
    }}>{templates.data?.map(t=><option key={t.id} value={t.id}>{t.name}</option>)}</select></label>
    <button type="button" className="rule-link" onClick={()=>setConfirm(true)}>恢复默认</button>{confirm&&<section ref={confirmRef} className="rule-confirm">清空已保存的专属要求、蓝图调整和覆写，恢复当前底座的默认配置？
      <div><button type="button" onClick={()=>setConfirm(false)}>取消</button><button type="button" disabled={busy} onClick={()=>act(async()=>{
        const r=await request(path+"/reset","POST");setDraft(fields(r));setView(r);setConfirm(false);edit({});setSuggestion(null);tell("已恢复默认。");
      })}>确认恢复</button></div></section>}
    <label>我的专属要求<textarea aria-label="我的专属要求" rows="4" maxLength={4000} value={draft.custom_notes} onChange={e=>change("custom_notes",e.target.value)} placeholder={subject==="english"?"例如：英语默认按「1. 选词填空（5 选 5）→ 2. 段落翻译（10 题，段落形式）→ 3. 语法填空（10 题）」，需要调整可在此补充。":"比如，希望孩子先画线段图，再写算式。"}/></label>
    <BlueprintEditor items={draft.exam_blueprint} onChange={next=>change("exam_blueprint",next)} onReset={()=>setConfirm(true)}/>
    <details><summary>粘贴好题，AI 帮我提炼规范</summary><label>样题（最多两道，以空行分隔）<textarea value={sample} onChange={e=>setSample(e.target.value)} rows="4"/></label>
    <button disabled={busy||!sample.trim()} onClick={()=>act(async()=>{setSuggestion(await request(path+"/suggest","POST",{base_card_id:draft.base_card_id,samples:sample.trim().split(/\n\s*\n/)}))})}>提炼规范</button>
    {suggestion&&<div className="rule-suggestion"><p>{suggestion.custom_notes}</p><p>{suggestion.exemplars}</p><button onClick={()=>{
      setDraft(d=>({...d,custom_notes:[d.custom_notes,suggestion.custom_notes].filter(Boolean).join("\n"),block_overrides:{...d.block_overrides,exemplars:[d.block_overrides.exemplars ?? view.blocks.exemplars,suggestion.exemplars].filter(Boolean).join("\n")}}));setSuggestion(null);tell("建议已回填，保存后生效。");
    }}>回填要求与示范</button></div>}</details>
    <details><summary>高级设置</summary>{Object.entries(checks).map(([key,label])=><label key={key} className="rule-switch">{label}<input type="checkbox" role="switch" checked={draft.check_switches[key]} onChange={e=>change("check_switches",{...draft.check_switches,[key]:e.target.checked})}/></label>)}
    {Object.entries(blocks).map(([key,label])=><section key={key} className="rule-block"><strong>{label}</strong> <small>{draft.block_overrides[key]?"已覆写":"继承"}</small>
    <details><summary>查看底座原文</summary><p>{view.blocks[key]}</p></details><button onClick={()=>edit({...editing,[key]:!editing[key]})}>{editing[key]?"收起编辑":"编辑"+label}</button>
    {draft.block_overrides[key]&&<button onClick={()=>{setDraft(d=>{const overrides={...d.block_overrides};delete overrides[key];return {...d,block_overrides:overrides}});edit({...editing,[key]:false})}}>单块还原</button>}
    {editing[key]&&<textarea aria-label={label} rows="3" value={draft.block_overrides[key] ?? view.blocks[key]} onChange={e=>setBlock(key,e.target.value)} placeholder={view.blocks[key]}/>}</section>)}</details></section>
    <footer>{message&&<p role="status">{message}</p>}{(()=>{
      const threshold=view.custom_notes_warning_threshold ?? 900;
      const notesTokens=estimateUnits(draft.custom_notes.trim());
      const level=notesTokens>threshold*1.5?"red":notesTokens>threshold?"yellow":"green";
      return <div className="rule-meter" data-level={level} role="status">
        {notesTokens>0&&<progress aria-label="专属要求长度" max={threshold} value={Math.min(notesTokens,threshold)}/>}
        <small><i className="rule-dot" aria-hidden="true"/>
          {notesTokens===0?"标准基线 · 长度正常":"专属要求约 "+notesTokens+" Token"}
          {level!=="green"&&"，建议精简至 "+threshold+" Token 以内"}
        </small>
      </div>;
    })()}<button className="primary" disabled={busy} onClick={()=>act(async()=>{await request(path,"PUT",serializeDraft(draft));close()})}>保存规范</button></footer>
    </dialog>;
}

function NumInput({value,min=0,step=1,integer=false,onChange,...props}){
  const [text,setText]=useState(String(value));
  const focused=useRef(false);
  useEffect(()=>{if(!focused.current)setText(String(value))},[value]);
  const parse=raw=>{
    const n=integer?parseInt(raw,10):parseFloat(raw);
    return Number.isFinite(n)?Math.max(min,integer?Math.round(n):Math.round(n*100)/100):null;
  };
  return <input {...props} type="number" min={min} step={step} value={text}
    onFocus={()=>{focused.current=true}}
    onChange={e=>{const raw=e.target.value;setText(raw);const n=parse(raw);if(n!==null)onChange(n);}}
    onBlur={()=>{focused.current=false;const n=parse(text);const next=n===null?min:n;setText(String(next));onChange(next);}}/>;
}

function BlueprintEditor({items,onChange,onReset}){
  const total=items.reduce((sum,item)=>sum+item.count*item.score_each,0);
  const updateAt=(idx,patch)=>onChange(items.map((item,i)=>(i===idx?{...item,...patch}:item)));
  const moveAt=(idx,delta)=>{
    const target=idx+delta;
    if(target<0||target>=items.length)return;
    const next=[...items];
    [next[idx],next[target]]=[next[target],next[idx]];
    onChange(next);
  };
  const removeAt=idx=>onChange(items.filter((_,i)=>i!==idx));
  const addRow=()=>onChange([...items,{_id:nextUid(),title:SECTION_LABELS.choice,section_type:"choice",count:5,score_each:2,instruction:""}]);

  return <section className="rule-blueprint" aria-label="标准整卷蓝图">
    <div className="rule-bp-head">
      <div><strong>标准整卷蓝图</strong><small>按大题顺序设置默认题型、题量与分值</small></div>
      <span className="rule-bp-total" aria-live="polite">{items.length?`共 ${items.length} 大题 · 合计 ${formatScore(total)} 分`:"暂无大题"}</span>
    </div>
    {items.length===0?<div className="rule-bp-empty">
      <p>当前尚未配置标准整卷大题，可添加大题或恢复学科默认蓝图。</p>
      <div className="rule-bp-empty-actions"><button type="button" onClick={addRow}>+ 添加大题</button><button type="button" onClick={onReset}>恢复默认</button></div>
    </div>:<>
      <div className="rule-bp-list">{items.map((item,idx)=>{
        const subtotal=item.count*item.score_each;
        const knownType=item.section_type in SECTION_LABELS;
        return <article key={item._id} className="rule-bp-card">
          <div className="rule-bp-top">
            <span className="rule-bp-index">第 {idx+1} 大题</span>
            <span className="rule-bp-subtotal">{formatScore(subtotal)} 分</span>
            <div className="rule-bp-actions">
              <button type="button" disabled={idx===0} aria-label={`上移第 ${idx+1} 大题`} title="上移" onClick={()=>moveAt(idx,-1)}>↑</button>
              <button type="button" disabled={idx===items.length-1} aria-label={`下移第 ${idx+1} 大题`} title="下移" onClick={()=>moveAt(idx,1)}>↓</button>
              <button type="button" className="rule-bp-del" aria-label={`删除第 ${idx+1} 大题`} onClick={()=>removeAt(idx)}>删除</button>
            </div>
          </div>
          <div className="rule-bp-grid">
            <label className="rule-bp-title"><span>大题名称</span><input type="text" maxLength={80} value={item.title} placeholder="如：阅读理解" onChange={e=>updateAt(idx,{title:e.target.value})}/></label>
            <label className="rule-bp-type"><span>题型</span><select value={item.section_type} onChange={e=>{
              const nextType=e.target.value;
              const prevLabel=SECTION_LABELS[item.section_type]||"";
              const nextLabel=SECTION_LABELS[nextType]||"";
              const syncTitle=!item.title.trim()||item.title.trim()===prevLabel;
              updateAt(idx,{section_type:nextType,...(syncTitle&&nextLabel?{title:nextLabel}:{})});
            }}>{!knownType&&<option value={item.section_type}>{item.section_type}</option>}{SECTION_TYPES.map(t=><option key={t.value} value={t.value}>{t.label}</option>)}</select></label>
            <label><span>题量</span><NumInput min={1} step={1} integer value={item.count} aria-label={`第 ${idx+1} 大题题量`} onChange={count=>updateAt(idx,{count})}/></label>
            <label><span>每题分值</span><NumInput min={0} step={0.5} value={item.score_each} aria-label={`第 ${idx+1} 大题每题分值`} onChange={score_each=>updateAt(idx,{score_each})}/></label>
          </div>
          <label className="rule-bp-inst"><span>形式说明</span><input type="text" maxLength={240} value={item.instruction} placeholder="简短说明题型形式、篇章数或作答要求（选填）" onChange={e=>updateAt(idx,{instruction:e.target.value})}/></label>
        </article>;
      })}</div>
      <button type="button" className="rule-bp-add" onClick={addRow}>+ 添加大题</button>
    </>}
  </section>;
}
