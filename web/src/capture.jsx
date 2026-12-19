import React, { useState, useEffect, useRef } from "react";
import { request, query, useAction, usePreview, Form, Field, Choice, useData } from "./shared";

import {PaperImport} from './paper-import';
import {AddPoint} from "./library-directory";
import {Segments} from "./design";
import {Formula} from "./formula";

const captureTypes = ["image/png", "image/jpeg", "image/webp", "application/pdf"];
const dragHasFiles = event => event.dataTransfer.types.includes("Files");

export function Capture({ subject, openVision }) {
  const settings = useData("/system/api-settings");
  const vision = settings.data?.vision;
  const visionAvailable = vision && settings.data.providers[vision.provider]?.models.find(m=>m.id===vision.model)?.vision !== false;
  const [file, F] = useState(null), [page, P] = useState(1);
  const [generation, nextFile] = useState(0);
  const requestId=useRef(0), [identifying,setIdentifying]=useState(false);
  const files = useRef(new Map()), drafts = useRef(new Map()), previous = useRef(null);
  const picker = useRef(null), fileNumber = useRef(0), dragDepth = useRef(0);
  const [queue, setQueue] = useState([]), [active, setActive] = useState(null);
  const [dragging, setDragging] = useState(false), [fileError, setFileError] = useState("");

  async function choose(entry) {
    const ticket=++requestId.current;
    setActive(entry?.id ?? null);
    if (!entry) {
      F(null);
      drafts.current = new Map();
      previous.current = null;
      P(1);
      setIdentifying(false);
      nextFile(n => n + 1);
      return;
    }
    const { file: f, pasted } = entry;
    setIdentifying(true);
    let id=entry.id;
    if (!pasted) {
      try {
        const digest=await crypto.subtle.digest("SHA-256",await f.arrayBuffer());
        id=Array.from(new Uint8Array(digest),byte=>byte.toString(16).padStart(2,"0")).join("");
      } catch { /* Each unreadable file gets a separate preview and its own error. */ }
    }
    if(ticket!==requestId.current) return;
    setIdentifying(false);
    if (!files.current.has(id)) files.current.set(id,new Map());
    drafts.current = files.current.get(id);
    previous.current = null;
    F(f);
    P(1);
    nextFile(n => n + 1);
  }

  function addFiles(incoming, pasted = false) {
    const batch = Array.from(incoming).filter(Boolean);
    const accepted = batch.filter(f => pasted || captureTypes.includes(f.type) ||
      (!f.type && /\.(png|jpe?g|webp|pdf)$/i.test(f.name)));
    setFileError(accepted.length < batch.length ? "只可加入 PNG、JPG、WebP 图片或 PDF。" : "");
    if (!accepted.length) return;
    const entries = accepted.map(f => ({ id: ++fileNumber.current, file: f, pasted }));
    setQueue(old => [...old, ...entries]);
    choose(entries[0]);
  }

  function remove(entry) {
    const rest = queue.filter(item => item.id !== entry.id);
    setQueue(rest);
    if (active === entry.id) choose(rest[0]);
  }

  useEffect(() => {
    const paste = (e) => {
      const f = [...e.clipboardData.items].find(i => i.type.startsWith("image/"));
      if (f) {
        e.preventDefault();
        addFiles([f.getAsFile()], true);
      }
    };
    window.addEventListener("paste", paste);
    return () => window.removeEventListener("paste", paste);
  }, []);
  return <><h1>识题切图入库</h1><PaperImport subject={subject}/><section className="capture-upload">{settings.data && !visionAvailable && <p>{vision ? "当前模型不支持识图。" : "尚未配置识图模型。"}<button onClick={openVision}>配置试卷识图与解析</button></p>}
    <div className="capture-drop" data-dragging={dragging}
      onDragEnter={event => {
        if (!dragHasFiles(event)) return;
        event.preventDefault();
        dragDepth.current++;
        setDragging(true);
      }}
      onDragOver={event => {
        if (!dragHasFiles(event)) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = "copy";
      }}
      onDragLeave={() => {
        dragDepth.current = Math.max(0, dragDepth.current - 1);
        if (!dragDepth.current) setDragging(false);
      }}
      onDrop={event => {
        event.preventDefault();
        dragDepth.current = 0;
        setDragging(false);
        addFiles(event.dataTransfer.files);
      }}>
      <div className="capture-drop-copy">
        <strong role="status">{dragging ? "松开即可加入识图" : "拖入图片或 PDF"}</strong>
        <small>支持多选，也可直接粘贴截图</small>
      </div>
      <button type="button" className="capture-pick" onClick={()=>picker.current?.click()}>添加图片或 PDF</button>
      <input ref={picker} hidden aria-label="上传截图或 PDF" type="file" multiple accept={captureTypes.join(",")}
        onChange={event => {
          addFiles(event.target.files);
          event.target.value = "";
        }} />
    </div>
    {fileError && <p role="alert">{fileError}</p>}
    {!!queue.length && <ul className="capture-queue" aria-label="待识图文件">
      {queue.map((entry, index) => {
        const name = entry.pasted ? `粘贴截图 ${index + 1}` : entry.file.name;
        return <li key={entry.id}>
          <button type="button" aria-pressed={active === entry.id} onClick={() => active !== entry.id && choose(entry)}>{name}</button>
          <button type="button" className="capture-remove" aria-label={`移除 ${name}`} onClick={() => remove(entry)}>×</button>
        </li>;
      })}
    </ul>}
    {(file?.type==="application/pdf" || file?.name.toLowerCase().endsWith(".pdf")) &&
      <Field label="PDF 页码"><input type="number" min="1" value={page} onChange={e=>{
        const n=Number(e.target.value);
        if(Number.isInteger(n) && n>0 && n!==page){previous.current=page;P(n);}
      }}/></Field>}
    </section>{identifying?<p role="status">正在读取文件…</p>:<PageEditor key={generation+":"+page} {...{subject,file,page}} drafts={drafts.current} previous={previous.current}/>}</>;
}

const blank={origin:"教师自编",point:"",stem:"",opts:"",answers:"",explanation:"",score:"3",kind:"teacher",type:"fill",expression:"",expected:""};
function PageEditor({subject,file,page,drafts,previous}) {
  const root="/library/"+subject, a=useAction(), preview=usePreview();
  const [url,U]=useState(""), [loadError,E]=useState("");
  const [box, B] = useState(null),
    start = useRef(null),
    image = useRef(null),
    [asset, A] = useState("");
  const [draft, setDraft]=useState(()=>({...blank,...drafts.get(page)}));
  const {type,stem,opts,origin,point}=draft;
  const [model,M]=useState(""), [saved,Done]=useState(()=>drafts.get(page)?.saved||null);
  const cropRevision=useRef(0);
  function changeContext(changes){cropRevision.current++;A("");update(changes); }
  useEffect(()=>()=>{cropRevision.current++;},[]);
  function update(changes) {
    const value={...blank,...drafts.get(page),...changes,saved:null};
    drafts.set(page,value);
    setDraft(value);
    Done(null);
  }
  useEffect(() => {
    let active = true,
      objectUrl;
    U("");
    A("");
    B(null);
    M("");
    E("");
    if (file)
      request(root + "/page-preview?page=" + page, "POST", file, true)
        .then((blob) => {
          if (active) {
            objectUrl = URL.createObjectURL(blob);
            U(objectUrl);
          }
        })
        .catch((e) => {
          if (active) E(e.message);
        });
    return () => {
      active = false;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [file, page, subject]);
  function coords(e) {
    const img = image.current,
      r = img.getBoundingClientRect();
    return [
      Math.max(
        0,
        Math.min(
          img.naturalWidth,
          Math.round(((e.clientX - r.left) * img.naturalWidth) / r.width),
        ),
      ),
      Math.max(
        0,
        Math.min(
          img.naturalHeight,
          Math.round(((e.clientY - r.top) * img.naturalHeight) / r.height),
        ),
      ),
    ];
  }
  function drag(e) {
    if (!start.current || a.busy) return;
    const [x, y] = coords(e),
      [i, j] = start.current;
    const selection=[Math.min(x,i), Math.min(y,j), Math.max(x,i), Math.max(y,j)];
    B(selection);
    drafts.set(page,{...drafts.get(page),box:selection,saved:null});
    Done(null);
    cropRevision.current++;
    A("");
    M("");
  }
  async function saveCrop() {
    if (!url || !image.current?.complete || !box || box[2]<=box[0] || box[3]<=box[1]) throw Error("请等待原页加载并选取有效题图。");
    if (asset) return asset;
    if (!file || !box) throw Error("请先上传截图并选取题图范围。");
    const revision=cropRevision.current;
    const [left, top, right, bottom] = box;
    const r = await request(
      root +
        "/crop?" +
        query({ left, top, right, bottom, page, title: "题图", origin, point }),
      "POST",
      file,
    );
    if(revision!==cropRevision.current) throw Error("选区已变化，请核对当前题图。");
    A(r.asset_id);
    return r.asset_id;
  }
  const activeSubject = useData("/packs/current");
  const rules = useData("/library/" + encodeURIComponent(subject) + "/rules");
  const stemBaseCards = new Set(["math", "physics", "chemistry", "biology", "zj_science", "science"]);
  const activeName = (activeSubject.data?.id === subject ? activeSubject.data?.name : "") || "";
  const canVerify = stemBaseCards.has(subject)
    || stemBaseCards.has(rules.data?.base_card_id)
    || (!activeName.includes("社会") && ["数学", "科学", "物理", "化学", "生物"].some(k => activeName.trim().endsWith(k)));
  function readSpec() {
    if (!canVerify || (!draft.expression && !draft.expected)) return null;
    if (!draft.expression?.trim() || !draft.expected?.trim())
      throw Error("请填写表达式和期望值。");
    return {kind:"arithmetic", expression:draft.expression.trim(), expected:draft.expected.trim()};
  }
  const [catalogSeq,refreshCatalog]=useState(0);
  const catalog=useData(root+"/tree",catalogSeq);
  const labels=Object.assign({},...(catalog.data||[]).flatMap(v=>Object.values(v.books).flat().map(c=>c.points)));
  const img = image.current;
  return (
    <>
      <section>
        {drafts.has(previous) && <button onClick={()=>update(Object.fromEntries(Object.keys(blank).map(key=>[key,drafts.get(previous)[key]??blank[key]])))}>沿用上一页内容</button>}
        {loadError && <p role="alert">{loadError}</p>}
        {url && (
          <>
            <p>在原页拖出题目范围。只将框内内容发送给视觉模型。</p>
            <div
              className="crop"
              onPointerDown={(e) => {
                if(a.busy || !image.current?.complete) return;
                e.currentTarget.setPointerCapture(e.pointerId);
                start.current = coords(e);
                drag(e);
              }}
              onPointerMove={drag}
              onPointerUp={(e) => {
                drag(e);
                start.current = null;
              }}
              onPointerCancel={() => {
                start.current = null;
              }}
            >
              <img
                alt="待裁剪原页"
                src={url}
                ref={image}
                draggable="false"
                onLoad={(e) =>
                  B(drafts.get(page)?.box || [0, 0, e.target.naturalWidth, e.target.naturalHeight])
                }
              />
              {box && img?.naturalWidth > 0 && (
                <span
                  className="rect"
                  style={{
                    left: (100 * box[0]) / img.naturalWidth + "%",
                    top: (100 * box[1]) / img.naturalHeight + "%",
                    width: (100 * (box[2] - box[0])) / img.naturalWidth + "%",
                    height: (100 * (box[3] - box[1])) / img.naturalHeight + "%",
                  }}
                />
              )}
            </div>
            <p>
              {box &&
                "原图选区 " +
                  (box[2] - box[0]) +
                  " × " +
                  (box[3] - box[1]) +
                  " 像素"}
            </p>
          </>
        )}
        <Field label="题目来源">
          <input
            value={origin}
            onChange={(e) => {
              changeContext({origin:e.target.value});
            }}
          />
        </Field>
        {Object.keys(labels).length>0?<Choice label="归属考点" value={point} items={[["","未分类"],...Object.entries(labels)]} onChange={p=>{changeContext({point:p});}}/>:<p>未分类</p>}
        <AddPoint subject={subject} onSaved={p=>{refreshCatalog(n=>n+1);changeContext({point:p});}}/>
        <div className="actions">
          <button
            disabled={!box || a.busy}
            onClick={() =>
              a.run(async () => {
                await saveCrop();
                return "高清题图已保存";
              })
            }
          >
            保存高清题图
          </button>
          <button
            disabled={!box || a.busy}
            onClick={() =>
              a.run(async () => {
                const revision=cropRevision.current;
                const [left,top,right,bottom]=box;
                const r=await preview.run(root+"/transcribe-crop?"+query({left,top,right,bottom,page}),file);
                if(revision!==cropRevision.current) return;
                update({stem:r.stem,opts:r.options.join("\n")});
                M(r.model);
              })
            }
          >
            视觉识题
          </button>{preview.button}
        </div>
        {asset && <p>素材编号 {asset}</p>}
        {model && <p>{model} 已转录，请核对题干、公式和答案。</p>}
      </section>
      <section>
        <h2>核对并入库</h2>
        <Form
          action={(d) =>
            a.run(async () => {
              const lines = (x) =>
                  x
                    .split("\n")
                    .map((s) => s.trim())
                    .filter(Boolean),
                id = file ? await saveCrop() : null;
              const r = await request(root + "/questions", "POST", {
                stem,
                options: type === "choice" ? lines(opts) : [],
                answers: lines(d.get("answers")),
                explanation: d.get("explanation"),
                qtype: d.get("type"),
                score: +d.get("score"),
                point,
                origin,
                asset_id: id,
                source_kind: d.get("kind"),
                verification: readSpec(),
              });
              drafts.set(page,{...drafts.get(page),saved:r});
              Done(r);
              return "题目已保存到当前学科";
            })
          }
        >
          <Field label="题干">
            <textarea
              required
              value={stem}
              onChange={(e) => {
                update({stem:e.target.value});
                Done(null);
              }}
            />
          </Field>
          {stem.includes("$") && <p aria-label="题干预览"><Formula>{stem}</Formula></p>}
          {type === "choice" && <Field label="选项（每行一个）">
            <textarea value={opts} onChange={(e) => update({opts:e.target.value})} />
          </Field>}
          <fieldset><legend>题型</legend><Segments label="题型" name="type" value={type} onChange={type=>update({type})} items={[["fill","填空题"],["choice","选择题"],["solution","解答题"]]}/></fieldset>
          <Field label="参考答案">
            <textarea required name="answers" value={draft.answers} onChange={e=>update({answers:e.target.value})} />
          </Field>
          <Field label="解析 / 采分依据">
            <textarea name="explanation" value={draft.explanation} onChange={e=>update({explanation:e.target.value})} />
          </Field>
          <Field label="分值">
            <input
              name="score"
              required
              type="number"
              min="1"
              max="100"
              value={draft.score} onChange={e=>update({score:e.target.value})}
            />
          </Field>
          <Field label="来源类型">
            <select name="kind" value={draft.kind} onChange={e=>update({kind:e.target.value})}>
              <option value="teacher">教师母题</option>
              <option value="real">校本真题</option>
            </select>
          </Field>
          {canVerify && <details>
            <summary>数理验算</summary>
            <Field label="表达式"><input value={draft.expression || ""} onChange={e=>update({expression:e.target.value})}/></Field>
            <Field label="期望值"><input value={draft.expected || ""} onChange={e=>update({expected:e.target.value})}/></Field>
            <button
              type="button"
              disabled={!draft.expression || !draft.expected || a.busy}
              onClick={() =>
                a.run(async () => {
                  const r = await request(root + "/verify", "POST", readSpec());
                  return r.message;
                })
              }
            >
              本机预验算
            </button>
          </details>}
          <button className="primary" disabled={a.busy || !!saved || (!!file && (!box || box[2]<=box[0] || box[3]<=box[1]))}>
            保存到本学科题库
          </button>
        </Form>
        {saved && <p>已入库 · 题目 #{saved.id}</p>}
        {a.notice}
      </section>
    </>
  );
}

