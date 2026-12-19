import { TypstExport } from "./typst-export";
import { KnowledgeFields, generalCardFields } from "./card-fields";
import { Formula } from "./formula";
import React, { useState } from "react";
import {
  request,
  query,
  useAction,
  useData,
  Form,
  Field,
  Load,
  Choice,
  downloadBlob,
} from "./shared";

export function Knowledge({module, subject, onSaved}) {
  const a=useAction(), [seq,R]=useState(0);
  const [count, setCount] = useState("6"), [session, setSession] = useState("");
  const mid=module?.id;
  const path=subject==="english" && !mid?.startsWith("local-module-")?"/english/modules/"+mid:"/library/"+subject+"/modules/"+mid;
  const card=useData(mid?path+"/card":null,seq);
  const entry = card.data?.card,
    general = entry?.body?.subject_category,
    empty = module?.subject_category ? {subject_category: module.subject_category, generated_mode: "manual"} : module
      ? {
          overview: "",
          sections: [
            {
              point_id: module.points[0]?.id,
              rules: [""],
              examples: [{ en: "", cn: "" }],
            },
          ],
        }
      : {};
  return (
    <>
      <h3>{module?.name || "请选择知识模块"}</h3>
        {mid && (
          <>
            <Load state={card} />
            <button
              disabled={a.busy}
              onClick={() =>
                a.run(async () => {
                  await request(path + "/draft", "POST");
                  R(seq + 1);
                  onSaved?.();
                  return "讲解卡草稿已保存，请审阅";
                })
              }
            >
              AI 起草讲解卡
            </button>
            {card.data && (
              <Form
                key={mid + "-" + entry?.revision}
                action={(d) =>
                  a.run(async () => {
                    let body;
                    try {
                      body = JSON.parse(d.get("body"));
                    } catch {
                      throw Error("讲解卡格式有误，请核对 JSON。");
                    }
                    await request(path + "/card", "PUT", {
                      body,
                      expected_revision: entry?.revision,
                      confirm: !!d.get("confirmed"),
                    });
                    R(seq + 1);
                    onSaved?.();
                    return "讲解卡已保存";
                  })
                }
              >
                <h3>
                  {entry?.status === "confirmed"
                    ? "已确认讲解卡"
                    : "讲解卡草稿"}
                </h3>
                {general && <>
                  <div className="actions">
                    <span className="card-tag">{({language:"语言",stem:"数理化生",humanities:"人文"})[general]}</span>
                    <span className="card-tag">{({prefilled:"首批预填",on_demand:"按需补齐",manual:entry.status==="confirmed"?"教师定稿":"教师草稿"})[entry.body.generated_mode]}</span>
                  </div>
                  <dl className="knowledge-parts">{generalCardFields.map(([key,label]) =>
                    <div key={key}><dt>{label}</dt><dd><Formula>{entry.body[key]}</Formula></dd></div>)}</dl>
                </>}
                {entry?.body?.overview && <p><Formula>{entry.body.overview}</Formula></p>}
                {entry?.body?.sections?.map((s) => (
                  <article key={s.point_id}>
                    <strong>{s.title || module?.points.find(p=>p.id===s.point_id)?.name || s.point_id}</strong>
                    <ul>{s.rules?.map((rule,i)=><li key={i}><Formula>{rule}</Formula></li>)}</ul>
                    {s.mnemonic&&<p>口诀 · {s.mnemonic}</p>}
                    {s.table&&<table><thead><tr>{s.table.headers.map((v,i)=><th key={i}>{v}</th>)}</tr></thead><tbody>{s.table.rows.map((row,i)=><tr key={i}>{row.map((v,j)=><td key={j}>{v}</td>)}</tr>)}</tbody></table>}
                    {s.contrasts?.map((c,i)=><p key={i}>误例 · {c.wrong}<br/>正例 · {c.right}<br/>{c.why}</p>)}
                    {[["易错点",s.pitfalls],["待核实",s.uncertain],["与教师讲义的出入",s.diffs]].map(([title,items])=>items?.length>0&&<div key={title}><strong>{title}</strong><ul>{items.map((v,i)=><li key={i}>{v}</li>)}</ul></div>)}
                    {s.examples?.map((ex, i) => (
                      <p key={i}>
                        <Formula>{ex.en}</Formula>　<Formula>{ex.cn}</Formula>{ex.note&&<small>　{ex.note}</small>}
                      </p>
                    ))}
                  </article>
                ))}
                {entry?.review && (
                  <details>
                    <summary>模型审查意见</summary>
                    <p>{entry.review.summary}</p>{entry.review.issues?.map((issue,i)=><p key={i}>{[issue.location,issue.problem,issue.fix].filter(Boolean).join(" · ")}</p>)}
                  </details>
                )}
                <details key={entry?.status} open={entry?.status !== "confirmed"}><summary>编辑讲解卡</summary>
                <KnowledgeFields initial={entry?.body || empty} points={module.points}/>

                <label>
                  <input type="checkbox" name="confirmed" />
                  教师已审核，确认为定稿
                </label>{" "}
                <button disabled={a.busy}>保存讲解卡</button></details>
              </Form>
            )}
            <details>
              <summary>讲解卡历史</summary>
              {card.data?.history.map((r) => (
                <p key={r.revision}>
                  版本 {r.revision} · {r.status==="confirmed"?"已确认":"草稿"} · {r.saved_at}
                </p>
              ))}
            </details>
            {entry?.status==="confirmed" && <TypstExport title={module.name + "讲义"} loadWord={v =>
              request("/library/" + subject + "/modules/" + mid + "/handout/" + v + "?revision=" + entry.revision,
                "GET", undefined, true)} />}
            {entry?.status==="confirmed" && !general && <MemoryDraft key={subject+mid+entry.revision} subject={subject} mid={mid}/>}
            {subject==="english" && <Form
              action={(d) =>
                a.run(async () =>
                  downloadBlob(
                    await request(
                      "/english/modules/" + mid + "/training",
                      "POST",
                      {
                        per_point: +d.get("per"),
                        session_id: d.get("sid") ? +d.get("sid") : null,
                      },
                      true,
                    ),
                    "模块训练卷.zip",
                  ),
                )
              }
            >
              <Field label="每考点题数">
                <input
                  type="number"
                  name="per"
                  value={count} onChange={e => setCount(e.target.value)}
                  min="1"
                  max="15"
                />
              </Field>
              <Field label="关联课次编号（可选）">
                <input type="number" name="sid" min="1" value={session} onChange={e => setSession(e.target.value)} />
              </Field>
              <TypstExport title={module.name + "专项训练"} disabled={entry?.status !== "confirmed"}
                loadWord={v => request("/english/modules/" + mid + "/training?edition=" + v, "POST",
                  {per_point: Number(count), session_id: session ? Number(session) : null}, true)} />
              <button disabled={a.busy || entry?.status !== "confirmed"}>
                导出模块训练卷
              </button>
            </Form>}
          </>
        )}
      {a.notice}
    </>
  );
}
export function Diagram({ subject, point, refresh }) {
  const a = useAction();
  return (
    <details>
      <summary>声明式画图</summary>
      <Form
        action={(d) =>
          a.run(async () => {
            let spec;
            try {
              spec = JSON.parse(d.get("spec"));
            } catch {
              throw Error("请核对图形 JSON。");
            }
            const r = await request("/library/" + subject + "/draw", "POST", {
              spec,
              title: d.get("title"),
              point,
            });
            refresh();
            return "已保存素材 " + r.asset_id;
          })
        }
      >
        <Field label="素材标题">
          <input name="title" required />
        </Field>
        <Field label="图形规格 JSON">
          <textarea
            name="spec"
            defaultValue='{"kind":"triangle","points":[[0,0],[3,0],[0,4]],"labels":["A","B","C"]}'
          />
        </Field>
        <button disabled={a.busy}>绘图并保存</button>
      </Form>
      {a.notice}
    </details>
  );
}

function MemoryDraft({subject,mid}) {
  const a=useAction(), [cards,C]=useState([]), root="/library/"+subject;
  return <section><button disabled={a.busy} onClick={()=>a.run(async()=>{
    C((await request(root+"/modules/"+mid+"/memory-draft","POST")).map((card,id)=>({...card,id,selected:true})));
  })}>提炼记忆／公式卡</button>
    {cards.map(c=><label key={c.id}><input type="checkbox" checked={c.selected} onChange={e=>C(cards.map(r=>r.id===c.id?{...r,selected:e.target.checked}:r))}/>
      {c.front} · {c.meaning}　{c.pitfall}</label>)}
    {!!cards.length&&<button disabled={a.busy||!cards.some(c=>c.selected)} onClick={()=>a.run(async()=>{
      for(const {id,selected,...card} of cards.filter(c=>c.selected)){
        await request(root+"/cards","POST",card); C(rows=>rows.filter(c=>c.id!==id));
      }
      return "所选双面卡已保存";
    })}>保存勾选卡片</button>}{a.notice}</section>;
}
