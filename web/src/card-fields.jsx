import React, {useState} from "react";
import {Field} from "./shared";

export const generalCardFields = [
  ["core_explanation", "核心精讲"], ["exam_focus", "本地考法与切入点"],
  ["pitfalls", "高频易错与避坑"], ["strategy_template", "解题模板或记忆支架"],
  ["worked_example", "代表例题与精析"],
];

export function Advanced({body, apply}) {
  const [raw, setRaw] = useState(null), [error, setError] = useState("");
  return <details><summary>高级导入/导出</summary>
    <Field label="导入/导出文本"><textarea rows="8" value={raw ?? JSON.stringify(body,null,2)} onChange={e=>setRaw(e.target.value)}/></Field>
    <button type="button" onClick={()=>{
      try { const next=JSON.parse(raw ?? JSON.stringify(body)); apply(next); setRaw(null); setError(""); }
      catch { setError("请核对导入格式，当前表单已保留。"); }
    }}>载入表单</button>{error&&<p role="alert">{error}</p>}
  </details>;
}
function Text({label,value,change}) {
  return <Field label={label}><textarea value={value??""} onChange={e=>change(e.target.value)}/></Field>;
}
function ObjectRows({rows,fields,change,label}) {
  return <fieldset><legend>{label}</legend>{rows.map((row,i)=><div key={i}>
    {fields.map(([k,title])=><Text key={k} label={title} value={row[k]} change={v=>change(rows.map((r,j)=>i===j?{...r,[k]:v}:r))}/>)}
    <button type="button" onClick={()=>change(rows.filter((_,j)=>i!==j))}>移除此组</button></div>)}
    <button type="button" onClick={()=>change([...rows,{}])}>添加{label}</button></fieldset>;
}
export function KnowledgeFields({initial,points}) {
  const [body,set]=useState(initial);
  if (initial.subject_category) return <>
    <input type="hidden" name="body" value={JSON.stringify(body)}/>
    {generalCardFields.map(([key, label]) => <Text key={key} label={label} value={body[key]}
      change={value => set({...body, [key]: value})} />)}
  </>;
  const remaining=points.filter(p=>!body.sections.some(s=>s.point_id===p.id));
  return <><input type="hidden" name="body" value={JSON.stringify(body)}/>
    <Text label="模块概述" value={body.overview} change={overview=>set({...body,overview})}/>
    {body.sections.map((s,i)=>{
      const patch=v=>set({...body,sections:body.sections.map((r,j)=>i===j?{...r,...v}:r)});
      return <fieldset key={s.point_id}><legend>{points.find(p=>p.id===s.point_id)?.name || s.title}</legend>
        <Text label="细分点规则（每行一条）" value={s.rules?.join("\n")} change={v=>patch({rules:v.split("\n")})}/>
        <Text label="口诀" value={s.mnemonic} change={mnemonic=>patch({mnemonic})}/>
        <ObjectRows label="例题" fields={[[ "en","例句或例题"],["cn","释义或解法"]]} rows={s.examples||[]} change={examples=>patch({examples})}/>
        <ObjectRows label="正反例" fields={[["wrong","误例"],["right","正例"],["why","原因"]]} rows={s.contrasts||[]} change={contrasts=>patch({contrasts})}/>
        <Text label="易错点（每行一条）" value={s.pitfalls?.join("\n")} change={v=>patch({pitfalls:v?v.split("\n"):[]})}/>
      </fieldset>;
    })}
    {remaining.map(p=><button type="button" key={p.id} onClick={()=>set({...body,sections:[...body.sections,{point_id:p.id,rules:[],examples:[{}]}]})}>添加「{p.name}」</button>)}
    <Advanced body={body} apply={next=>{if(!Array.isArray(next?.sections)||!next.sections.every(s=>s&&typeof s==="object"&&["rules","examples","contrasts","pitfalls"].every(k=>!s[k]||Array.isArray(s[k]))))throw Error();set(next);}}/>
  </>;
}
export function MethodFields({initial}) {
  const [body,set]=useState(initial);
  const change=(k,v)=>set({...body,[k]:v});
  return <><input type="hidden" name="body" value={JSON.stringify(body)}/>
    <Text label="标题" value={body.title} change={v=>change("title",v)}/>
    <Text label="教学原则" value={body.principle??body.runtime_rule} change={v=>set({...body,principle:v,...(body.runtime_rule!==undefined?{runtime_rule:v}:{})})}/>
    {["steps","cautions"].map((k,i)=>{
      const values=body[k]||[], title=["步骤","注意事项"][i];
      if(!Array.isArray(values))return <Text key={k} label={title} value={String(values)} change={v=>change(k,v)}/>;
      return <fieldset key={k}><legend>{title}</legend>{values.map((r,j)=>{
        const patch=v=>change(k,values.map((old,n)=>n===j?v:old));
        return typeof r==="string"?<Text key={j} label={title+(j+1)} value={r} change={patch}/>:<div key={j}>{Object.entries(r).filter(([,v])=>typeof v==="string").map(([field,v])=><Text key={field} label={title+(j+1)} value={v} change={t=>patch({...r,[field]:t})}/>)}</div>;
      })}<button type="button" onClick={()=>change(k,[...values,""])}>添加{title}</button></fieldset>;
    })}
    <Field label="层级"><select value={body.layer||"kb_archive"} onChange={e=>change("layer",e.target.value)}><option value="kb_archive">归档参考</option><option value="runtime">教学中使用</option></select></Field>
    <Advanced body={body} apply={next=>{if(!next||typeof next.title!=="string")throw Error();set(next);}}/>
  </>;
}
