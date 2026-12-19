import React, {useEffect, useId, useLayoutEffect, useRef, useState} from "react";
import {flushSync} from "react-dom";

let transitionToken = 0, currentTransition;
export function changeView(action, direction = 1) {
  const token = ++transitionToken;
  currentTransition?.skipTransition();
  if (!document.startViewTransition || matchMedia("(prefers-reduced-motion: reduce)").matches) {
    action();
    return;
  }
  document.documentElement.style.setProperty("--shift", direction < 0 ? "-12px" : "12px");
  currentTransition = document.startViewTransition(() => {
    if (token === transitionToken) flushSync(action);
  });
}

export function Segments({label, items, value, onChange, multiple=false, name, disabled=false}) {
  const host = useRef(null), indicator = useRef(null);
  useLayoutEffect(() => {
    if (multiple) return;
    const node = host.current;
    function align() {
      const selected = node.querySelector('[aria-pressed="true"]');
      if (!selected) return;
      indicator.current.style.width = selected.offsetWidth + "px";
      indicator.current.style.height = selected.offsetHeight + "px";
      indicator.current.style.transform = `translate(${selected.offsetLeft}px,${selected.offsetTop}px)`;
    }
    align();
    const observer = new ResizeObserver(align);
    observer.observe(node);
    return () => observer.disconnect();
  }, [value, items, multiple]);
  return <div className={"segments" + (multiple ? " multi" : "")} role="group" aria-label={label} ref={host}>
    {!multiple && <i ref={indicator} aria-hidden="true"/>}
    {items.map(([id,title]) => {
      const selected = multiple ? value.includes(id) : id === value;
      return <React.Fragment key={id}>
        <button type="button" disabled={disabled} aria-label={title} aria-pressed={selected} onClick={() => onChange(multiple ? selected ? value.filter(v=>v!==id) : [...value,id] : id)}>{title}</button>
        {name && selected && <input type="hidden" name={name} value={id}/>}
      </React.Fragment>;
    })}
  </div>;
}
export function Info({label,children}) {
  const id=useId();
  const button=useRef(null);
  function position(e) {
    if(e.newState!=="open") return;
    const pop=e.currentTarget, anchor=button.current.getBoundingClientRect();
    const {width,height}=pop.getBoundingClientRect();
    pop.style.left=Math.max(12,Math.min(innerWidth-width-12,anchor.left))+"px";
    const below=anchor.bottom+8;
    pop.style.top=(below+height<=innerHeight-12?below:Math.max(12,anchor.top-height-8))+"px";
  }
  return <span className="info"><button ref={button} type="button" popovertarget={id} aria-label={label+"说明"}>?</button>
    <span popover="auto" id={id} onToggle={position}>{children}</span></span>;
}
export function Counter({value}) {
  return <span className="counter"><span key={value}>{value ?? "—"}</span></span>;
}
export function spotlight(e) {
  if (e.pointerType !== "mouse") return;
  const rect=e.currentTarget.getBoundingClientRect();
  e.currentTarget.style.setProperty("--spot-x", e.clientX-rect.left+"px");
  e.currentTarget.style.setProperty("--spot-y", e.clientY-rect.top+"px");
}
export function Modal({label,onClose,children,sheet=false,className="",dismissible=true}) {
  const ref=useRef(null), start=useRef(null), closing=useRef(false), suppressClick=useRef(false);
  function dismiss() {
    if(closing.current || !dismissible) return;
    closing.current=true;
    if(!sheet || matchMedia("(prefers-reduced-motion: reduce)").matches){onClose();return;}
    const node=ref.current;
    node.animate([{transform:getComputedStyle(node).transform,opacity:1},{transform:"translateY(100%)",opacity:.35}],
      {duration:190,easing:"cubic-bezier(.32,.72,0,1)",fill:"forwards"}).finished.then(()=>{if(node.isConnected)onClose();});
  }
  useEffect(()=>{
    const dialog=ref.current, prev=document.activeElement;
    dialog.showModal();
    return ()=>{ dialog.close(); prev?.focus(); };
  },[]);
  return <dialog className={className || (sheet?"sheet":"command")} aria-label={label} ref={ref}
    onCancel={e=>{e.preventDefault();dismiss();}} onClick={e=>{if(e.target===ref.current){const r=ref.current.getBoundingClientRect(); if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)dismiss();}}}>
    {sheet && <button className="grabber" aria-label="下拉或点按关闭" onClick={()=>{if(!suppressClick.current)dismiss();}}
      onPointerDown={e=>{start.current=e.clientY;suppressClick.current=false;e.currentTarget.setPointerCapture(e.pointerId);}}
      onPointerMove={e=>{if(start.current!==null){const dy=e.clientY-start.current;if(Math.abs(dy)>6)suppressClick.current=true;ref.current.style.transform="translateY("+Math.max(0,dy)+"px)";}}}
      onPointerCancel={()=>{start.current=null;ref.current.style.transform="";}}
      onPointerUp={e=>{const delta=e.clientY-start.current;start.current=null;if(delta>45)dismiss();else ref.current.style.transform="";}}><i/></button>}
    {children}
  </dialog>;
}
export function Toasts() {
  const [items,set]=useState([]);
  useEffect(()=>{
    let activeTimer=null;
    function show(e) {
      if(activeTimer){clearTimeout(activeTimer);activeTimer=null;}
      const item={...e.detail,id:crypto.randomUUID()};
      set([item]);
      activeTimer=setTimeout(()=>{set(old=>old.filter(x=>x.id!==item.id));activeTimer=null;},4000);
    }
    window.addEventListener("tutoros-toast",show);
    return ()=>{window.removeEventListener("tutoros-toast",show);if(activeTimer)clearTimeout(activeTimer);};
  },[]);
  return <div className="toasts" aria-label="操作通知">{items.map(x=><div key={x.id} className={x.error?"error":x.kind} role={x.error?"alert":"status"} onClick={()=>set(old=>old.filter(i=>i.id!==x.id))}><span>{x.text}</span><button aria-label="关闭通知" onClick={e=>{e.stopPropagation();set(old=>old.filter(i=>i.id!==x.id));}}>×</button></div>)}</div>;
}
