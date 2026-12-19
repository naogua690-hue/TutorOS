import React,{useEffect,useRef,useState} from "react";
import {Formula} from "./formula";
import {Info} from "./design";

export function PaperPreview({slots,material,render,onChange,onSave,active,busy}) {
  const [order,setOrder]=useState(()=>slots.map(s=>s.slot_id));
  const [draft,setDraft]=useState({}), [ratio,setRatio]=useState(38), [drag,setDrag]=useState(null);
  const host=useRef(null), resizing=useRef(false);
  const byId=new Map(slots.map(s=>[s.slot_id,s]));
  function move(from,to) {
    if (from===to || !order.includes(from) || !order.includes(to)) return;
    setOrder(old=>{const list=old.filter(id=>id!==from);list.splice(old.indexOf(to),0,from);return list;});
  }
  function field(id,key,value){setDraft(old=>({...old,[id]:{...old[id],[key]:value}}));}
  function score(slot,q) {
    const [ch,bl]=slot.slot_id.split(":").map(Number);
    return q.points_value ?? q.score ?? q.payload?.score ?? material.chapters?.[ch]?.blocks?.[bl]?.score_each ?? "";
  }
  const scores={};
  let invalid=false;
  for(const slot of slots)slot.questions.forEach((q,j)=>{
    const key=slot.slot_id+"/"+j, value=draft[key]?.score;
    if(value===undefined)return;
    const n=Number(value);
    if(value==="" || !Number.isFinite(n) || n<0)invalid=true;
    else if(score(slot,q)==="" || n!==Number(score(slot,q)))scores[key]=n;
  });
  const changed=Object.keys(scores).length>0 || order.some((id,i)=>id!==slots[i]?.slot_id);
  const dirty=changed || Object.keys(draft).length>0;
  const layout=changed?{order,scores}:null;
  const signature=JSON.stringify({layout,invalid});
  useEffect(()=>{onChange({layout,invalid});},[signature,onChange]);

  return <div className="preview-area">
    <h3>排题预览 <Info label="排题预览">拖动目录中的题组调整顺序，也可使用上下箭头。中间分隔条可拖动或用左右方向键调整。</Info></h3>
    <p className="preview-note">三版 Word 按当前题序和分值下载。保存为新版可下次继续使用，题旁反馈仅供本页参考。</p>
    {invalid && <p role="alert">请输入大于或等于零的有效分值。</p>}
    <div className="paper-split" ref={host} style={{"--left":ratio+"%"}}>
      <div className="outline"><h3>题目顺序</h3>{order.map((id,i)=>{
        const slot=byId.get(id);
        return <div className={"order-row"+(drag===id?" dragging":"")} key={id} draggable={active && !busy}
          onDragStart={e=>{setDrag(id);e.dataTransfer.setData("text/plain",id);e.dataTransfer.effectAllowed="move";}}
          onDragEnd={()=>setDrag(null)} onDragOver={e=>{if(drag!==null)e.preventDefault();}}
          onDrop={e=>{e.preventDefault();move(drag,id);setDrag(null);}}>
          <span aria-hidden="true">⠿</span><div><small>{slot.passage?"题组":"题目"} {i+1}</small><div><Formula>{slot.stem}</Formula></div></div>
          <span className="reorder"><button type="button" disabled={!active || busy || i===0} aria-label="向上移" onClick={()=>move(id,order[i-1])}>↑</button><button type="button" disabled={!active || busy || i===order.length-1} aria-label="向下移" onClick={()=>move(id,order[i+1])}>↓</button></span>
        </div>;
      })}<button disabled={!active || busy || !changed || invalid} onClick={()=>onSave(layout)}>保存为新版</button> <button disabled={!dirty || busy} onClick={()=>{setOrder(slots.map(s=>s.slot_id));setDraft({});}}>恢复原稿</button></div>
      <div className="resizer" role="separator" tabIndex="0" aria-label="预览双栏宽度" aria-orientation="vertical" aria-valuemin="25" aria-valuemax="60" aria-valuenow={ratio}
        onKeyDown={e=>{if(["ArrowLeft","ArrowRight"].includes(e.key)){e.preventDefault();setRatio(Math.max(25,Math.min(60,ratio+(e.key==="ArrowLeft"?-2:2))));}}}
        onPointerDown={e=>{resizing.current=true;e.currentTarget.setPointerCapture(e.pointerId);}}
        onPointerMove={e=>{if(resizing.current){const r=host.current.getBoundingClientRect();setRatio(Math.max(25,Math.min(60,100*(e.clientX-r.left)/r.width)));}}}
        onPointerUp={()=>resizing.current=false} onLostPointerCapture={()=>resizing.current=false}/>
      <div className="preview-scroll">{order.map((id,i)=>{
        const slot=byId.get(id);
        return <div key={id}>{render(slot,i)}{slot.questions.map((q,j)=>{
          const key=id+"/"+j;
          return <div className="inline-edit" key={key}><label>第 {i+1}{slot.questions.length>1?"."+(j+1):""} 题分值 <input disabled={!active || busy} type="number" min="0" step="any" value={draft[key]?.score??score(slot,q)} onChange={e=>field(key,"score",e.target.value)}/></label>
            <label>反馈文案 <input placeholder="添加课堂反馈" value={draft[key]?.feedback??""} onChange={e=>field(key,"feedback",e.target.value)}/></label></div>;
        })}</div>;
      })}</div>
    </div>
  </div>;
}
