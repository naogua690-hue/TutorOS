import React,{useEffect,useRef,useState} from "react";
import {request} from "./shared";

function loadImage(src){
  return new Promise((resolve,reject)=>{const img=new Image();img.onload=()=>resolve(img);img.onerror=()=>reject(Error("题图读取失败，请重新选择。"));img.src=src});
}

export async function imageSheet(urls){
  if(!urls.length)return undefined;
  const images=await Promise.all(urls.map(loadImage));
  const width=Math.min(1500,Math.max(...images.map(i=>i.naturalWidth)));
  const heights=images.map(img=>Math.round(img.naturalHeight*Math.min(1,width/img.naturalWidth)));
  const canvas=document.createElement("canvas");canvas.width=width;
  canvas.height=heights.reduce((a,b)=>a+b,0)+images.length*32;
  if(canvas.width*canvas.height>16000000)throw Error("题图过大，请缩小选区。");
  const ctx=canvas.getContext("2d");ctx.fillStyle="white";ctx.fillRect(0,0,width,canvas.height);
  ctx.font="19px sans-serif";ctx.fillStyle="black";let y=0;
  images.forEach((img,i)=>{ctx.fillText("图 "+(i+1),4,y+23);y+=32;ctx.drawImage(img,0,y,Math.min(width,img.naturalWidth),heights[i]);y+=heights[i]});
  return canvas.toDataURL("image/png").split(",")[1];
}

export function ScanQuestions({file,subject,pages,add}){
  const [page,P]=useState(1),[url,U]=useState(""),[box,B]=useState(null),[material,M]=useState(null);
  const [number,N]=useState("1"),[error,E]=useState("");const image=useRef(null),start=useRef(null);
  useEffect(()=>{let live=true,src;U("");B(null);E("");
    request("/library/"+subject+"/page-preview?page="+page,"POST",file,true).then(blob=>{
      if(live){src=URL.createObjectURL(blob);U(src)}
    }).catch(e=>{if(live)E(e.message)});return()=>{live=false;if(src)URL.revokeObjectURL(src)};
  },[file,subject,page]);
  function position(e){
    const r=e.currentTarget.getBoundingClientRect();
    return [Math.min(1,Math.max(0,(e.clientX-r.left)/r.width)),Math.min(1,Math.max(0,(e.clientY-r.top)/r.height))];
  }
  function useBox(shared){
    const img=image.current;if(!img||!box)return;
    const [x,y,w,h]=box,canvas=document.createElement("canvas");canvas.width=Math.round(w*img.naturalWidth);canvas.height=Math.round(h*img.naturalHeight);
    if(canvas.width<3||canvas.height<3){E("请框选完整的材料或题目。");return}
    canvas.getContext("2d").drawImage(img,x*img.naturalWidth,y*img.naturalHeight,canvas.width,canvas.height,0,0,canvas.width,canvas.height);
    const crop={src:canvas.toDataURL("image/png"),page};B(null);E("");
    if(shared){M(crop);return}
    add({number:number.trim(),stem:"请根据题图作答。",options:[],answer:"",explanation:"",qtype:"solution",point:"",score:"",selected:true,
      figures:material?[material.src,crop.src]:[crop.src],location:"第"+page+"页"+(material?"，公共材料第"+material.page+"页":"")});
    N(String((parseInt(number)||0)+1));
  }
  return <section><label>原卷页码<input type="number" min="1" max={pages||undefined} value={page} onChange={e=>P(Math.max(1,Math.min(pages||999,Number(e.target.value))))}/></label>
    {url&&<div style={{position:"relative",display:"inline-block",touchAction:"none",cursor:"crosshair",maxWidth:"100%"}}
       onPointerDown={e=>{start.current=position(e);e.currentTarget.setPointerCapture(e.pointerId);B(null)}}
       onPointerMove={e=>{if(!start.current)return;const [x,y]=start.current,[a,b]=position(e);B([Math.min(x,a),Math.min(y,b),Math.abs(x-a),Math.abs(y-b)])}}
       onPointerUp={()=>{start.current=null}} onPointerCancel={()=>{start.current=null;B(null)}}>
       <img ref={image} src={url} draggable={false} alt={"原卷第"+page+"页"} style={{width:"100%",display:"block",userSelect:"none"}}/>
       {box&&<span style={{position:"absolute",pointerEvents:"none",border:"2px solid #1f4d36",background:"#1f4d361a",left:box[0]*100+"%",top:box[1]*100+"%",width:box[2]*100+"%",height:box[3]*100+"%"}}/>}</div>}
    <p>在原页框选材料或题目，避开答案区。公共材料会附到接下来添加的题目。</p>
    <button disabled={!box} onClick={()=>useBox(true)}>用选区作为公共材料</button>
    {material&&<button onClick={()=>M(null)}>移除第 {material.page} 页公共材料</button>}
    <label>原题号<input value={number} onChange={e=>N(e.target.value)} maxLength={30}/></label>
    <button disabled={!number.trim()||!box} onClick={()=>useBox(false)}>将选区添加为此题</button>{error&&<p role="alert">{error}</p>}
  </section>;
}
