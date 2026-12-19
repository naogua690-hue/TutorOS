import { BatchJobProgressPanel, ExamOutputs } from "./batch-job-progress";
import { TypstExport } from "./typst-export";
import { Formula } from "./formula";
import React, { useState } from "react";
import { ExamFollowup } from "./examfollowup";
import {
  base,
  request,
  query,
  useAction, usePreview,
  useData,
  Form,
  Field,
  Load,
  Choice,
  Tree,
} from "./shared";

export function Intake({ done, active }) {
  const preview=usePreview();
  const [raw, F] = useState(""),
    [rows, R] = useState(null),
    [token, T] = useState(""),
    a = useAction();
  return (
    <details className="panel">
      <summary>一段话建档</summary>
      <Field label="学生介绍或聊天片段">
        <textarea
          placeholder="例如，小林 七年级 英语 阅读流畅，写作常漏时态。每行一位。"
          value={raw}
          onChange={(e) => {
            F(e.target.value);
            R(null);
          }}
        />
      </Field>
      <div className="actions">{[[true,"AI 整理"],[false,"本机整理"]].map(([useAI,label]) =>
        <button key={label} disabled={a.busy || !raw.trim()} onClick={() =>
          a.run(async () => {
            R(useAI ? await preview.run("/intake/preview",{raw_text:raw,use_ai:true,course:active}) : await request("/intake/preview","POST",{raw_text:raw,course:active}));
            T(crypto.randomUUID());
          })}>{label}</button>)}{preview.button}</div>
      <small>姓名、年级放在开头，便于本机替换姓名。AI 整理前请去掉无关个人信息。</small>
      {rows && (
        <Form
          action={(d) =>
            a.run(async () => {
              const result = await request("/intake/confirm", "POST", {
                raw_text: raw,
                rows,
                token,
                allow_same_name: !!d.get("same"),
              });
              R(null);
              F("");
              done();
              return "已建立 " + result.ids.length + " 份档案";
            })
          }
        >
          {rows.map((r, i) => (
            <fieldset key={i}>
              <legend>第 {i + 1} 位</legend>
              {Object.entries({
                name: "姓名",
                grade: "年级",
                subjects: "科目",
                summary: "学习情况",
              }).map(([k, label]) => (
                <Field key={k} label={label}>
                  {k==="summary" ? <textarea rows={4} value={r[k]}
                    onChange={e=>R(rows.map((v,j)=>j===i?{...v,summary:e.target.value}:v))}/> :
                  <input
                    value={r[k]}
                    onChange={(e) =>
                      R(
                        rows.map((v, j) =>
                          j === i ? { ...v, [k]: e.target.value } : v,
                        ),
                      )
                    }
                  />}
                </Field>
              ))}
            </fieldset>
          ))}
          <label>
            <input type="checkbox" name="same" />
            已核对同名，另建档案
          </label>
          <button disabled={a.busy}>确认建档</button>
        </Form>
      )}
      {a.notice}
    </details>
  );
}

export function StageReports({ id, subject }) {
  const [seq, R] = useState(0),
    [r, S] = useState(null),
    [text, F] = useState(""),
    a = useAction(),
    root = "/students/" + id + "/stage-reports",
    suffix = "?subject_id=" + subject;
  const list = useData(root + suffix, seq);
  function open(item) {
    S(item);
    F(item.draft);
  }
  return (
    <details className="panel">
      <summary>阶段学习报告</summary>
      <Form
        action={(d) =>
          a.run(async () => {
            open(await request(root + suffix, "POST", Object.fromEntries(d)));
            R(seq + 1);
          })
        }
      >
        <Field label="开始日期">
          <input type="date" name="start" required />
        </Field>
        <Field label="结束日期">
          <input type="date" name="end" required />
        </Field>
        <button disabled={a.busy}>汇总本阶段事实</button>
      </Form>
      <Load state={list} />
      {list.data?.map((item) => (
        <p key={item.id}>
          <button onClick={() => open(item)}>
            {item.period_start} 至 {item.period_end} ·{" "}
            {item.confirmed ? "已确认" : "草稿"}
          </button>
        </p>
      ))}
      {r && (
        <>
          <Field label="阶段报告正文">
            <textarea value={text} onChange={(e) => F(e.target.value)} />
          </Field>
          <button
            disabled={a.busy}
            onClick={() =>
              a.run(async () => {
                await request(root + "/" + r.id + suffix, "PUT", {
                  text,
                  expected_revision: r.revision,
                  confirm: true,
                });
                const rows = await request(root + suffix);
                open(rows.find((v) => v.id === r.id));
                R(seq + 1);
                return "报告已确认";
              })
            }
          >
            确认保存报告
          </button>
          {!!r.confirmed && (
            <a
              download
              href={
                base +
                "/students/" +
                id +
                "/stage-report-word?" +
                query({
                  subject_id: subject,
                  start: r.period_start,
                  end: r.period_end,
                  revision: r.revision,
                })
              }
            >
              下载阶段报告 Word
            </a>
          )}
        </>
      )}
      {a.notice}
    </details>
  );
}

export function Exams({ id, subject }) {
  const root = "/students/" + id + "/exam-reviews",
    suffix = "?" + query({subject_id: subject}),
    [seq, R] = useState(0),
    list = useData(root + suffix, seq),
    a = useAction(),
    [point, P] = useState(""),
    [edit, E] = useState(null);
  const [variant,setVariant]=useState(null);
  return (
    <section className="panel">
      <h2>考试复盘与错题变式</h2>
      {variant && <BatchJobProgressPanel key={variant} jobId={variant}
        renderOutput={(item,jobId)=><ExamOutputs item={item} jobId={jobId}/>}/>}
      {list.data?.papers.map(p=><HistoryMistakes key={p.id} paper={p} root={root+suffix} saved={()=>R(n=>n+1)}/>)}
      <Form
        key={edit?.id || "new"}
        action={(d) =>
          a.run(async () => {
            const val = Object.fromEntries(d);
            val.paper_id = val.paper_id ? +val.paper_id : null;
            val.points = point ? [point] : edit?.facts?.points || [];
            if (edit)
              Object.assign(val, {
                review_id: edit.id,
                expected_revision: edit.revision,
              });
            await request(root + suffix, "POST", val);
            E(null);
            P("");
            R(seq + 1);
            return "考试事实已保存";
          })
        }
      >
        <Field label="考试名称">
          <input name="title" required defaultValue={edit?.title} />
        </Field>
        <Field label="考试日期">
          <input
            type="date"
            required
            name="exam_date"
            defaultValue={edit?.exam_date}
          />
        </Field>
        <Field label="已确认成绩">
          <input name="score" defaultValue={edit?.facts?.score} />
        </Field>
        <Field label="已确认错题号">
          <input name="wrong" defaultValue={edit?.facts?.wrong?.join?.("、")} />
        </Field>
        <Field label="关联卷面">
          <select name="paper_id" defaultValue={edit?.facts?.paper_id || ""}>
            <option value="">未关联</option>
            {list.data?.papers.map((p) => (
              <option value={p.id} key={p.id}>
                P{p.id} · {p.title}
              </option>
            ))}
          </select>
        </Field>
        <Tree key={edit?.id || "new"} subject={subject} onPoint={P} />
        <button disabled={a.busy}>保存复盘</button>
      </Form>
      {list.data?.reviews.map((r) => (
        <article key={r.id}>
          <div className="pe-heading">
            <strong>
              {r.title}　{r.exam_date}
              {r.facts?.wrong?.length ? ` · 错题 ${r.facts.wrong.length} 道` : ""}
            </strong>
            <div className="actions">
              {!!r.facts.wrong?.length && <button className="primary" disabled={a.busy} onClick={()=>a.run(async()=>{
                if (r.facts.paper_id) {
                  const job=await request(root+"/"+r.id+"/variant-paper"+suffix,"POST");
                  setVariant(job.job_id);
                  requestAnimationFrame(()=>document.querySelector(".paper-progress")?.scrollIntoView({block:"start"}));
                  return;
                }
                const blob=await request(root+"/"+r.id+"/variants"+suffix,"POST",undefined,true);
                const url=URL.createObjectURL(blob),link=document.createElement("a");link.href=url;link.download=r.title+"变式练习.docx";link.click();setTimeout(()=>URL.revokeObjectURL(url),2000);
                return "已导出变式练习";
              })}>生成错题变式练习</button>}
              <button onClick={() => { E(r); P(""); }}>修改复盘</button>
            </div>
          </div>
          <p>{r.feedback}</p>
          <Form
            action={(d) =>
              a.run(async () => {
                await request(root + "/" + r.id + "/feedback" + suffix, "PUT", {
                  text: d.get("text"),
                  expected_revision: r.revision,
                });
                R(seq + 1);
                return "反馈已确认";
              })
            }
          >
            <Field label="复盘反馈">
              <textarea
                key={r.revision}
                name="text"
                defaultValue={r.feedback}
              />
            </Field>
            <button>确认反馈</button>
          </Form>
          {!!r.facts.wrong?.length && <TypstExport notebookOnly
            loadAST={() => request(root + "/" + r.id + "/notebook" + suffix)} />}
          {subject==="english" && <ExamFollowup student={id} row={r} refresh={() => R(seq + 1)} />}
        </article>
      ))}
      {a.notice}
    </section>
  );
}

function HistoryMistakes({paper,root,saved}) {
  const [numbers,setNumbers]=useState([]),a=useAction();
  const day=new Date();
  const today=[day.getFullYear(),String(day.getMonth()+1).padStart(2,"0"),String(day.getDate()).padStart(2,"0")].join("-");
  return <details><summary>{paper.title}</summary>
    {paper.questions.map(q=><label key={q.no}><input type="checkbox" checked={numbers.includes(q.no)}
      onChange={e=>setNumbers(old=>e.target.checked?[...old,q.no]:old.filter(n=>n!==q.no))}/>第 {q.no} 题　<Formula>{q.stem}</Formula></label>)}
    <button disabled={a.busy||!numbers.length} onClick={()=>a.run(async()=>{
      await request(root,"POST",{title:paper.title.slice(0,80),exam_date:today,paper_id:paper.id,wrong:numbers.join("、")});
      setNumbers([]);saved();return "错题已登记";
    })}>将勾选题登记为错题</button>{a.notice}</details>;
}
