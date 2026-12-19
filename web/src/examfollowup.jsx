import {Advanced} from "./card-fields";
import React, { useState } from "react";
import {
  request,
  Words,
  query,
  useAction,
  useData,
  Form,
  Field,
  Load,
} from "./shared";
import { Progress } from "./prep";

export function ExamFollowup({ student, row, refresh }) {
  const [open, O] = useState(false),
    [seq, R] = useState(0),
    [job, J] = useState(null),
    a = useAction();
  const root = "/students/" + student + "/exam-reviews/" + row.id,
    state = useData(open ? root + "/followup" : null, seq);
  return (
    <details
      onToggle={(e) => {
        if (e.target === e.currentTarget) O(e.currentTarget.open);
      }}
    >
      <summary>答卷识别、考后分析与练习</summary>
      {open && (
        <>
          <Load state={state} />
          <Form
            action={(d) =>
              a.run(async () => {
                const res = await request(
                  root +
                    "/scan?" +
                    query({ top: d.get("top"), bottom: d.get("bottom") }),
                  "POST",
                  d.get("scan"),
                );
                J(res.job_id);
              })
            }
          >
            <Field label="已隐去姓名的答卷图片，或按页排序的图片 ZIP">
              <input
                name="scan"
                type="file"
                required
                accept=".png,.jpg,.jpeg,.webp,.zip"
              />
            </Field>
            <Field label="保留范围起点（页面高度 %）">
              <input
                type="number"
                name="top"
                min="0"
                max="80"
                defaultValue="0"
              />
            </Field>
            <Field label="保留范围终点（%）">
              <input
                type="number"
                name="bottom"
                min="20"
                max="100"
                defaultValue="100"
              />
            </Field>
            <button disabled={a.busy}>识别选中答卷</button>
          </Form>
          {state.data?.scans
            .filter((j) => j.status === "done")
            .map((j) => (
              <Form
                key={j.id}
                action={(d) =>
                  a.run(async () => {
                    const rows = JSON.parse(d.get("rows"));
                    await request(
                      "/students/" + student + "/exam-reviews",
                      "POST",
                      {
                        title: row.title,
                        exam_date: row.exam_date,
                        review_id: row.id,
                        expected_revision: row.revision,
                        score: d.get("score"),
                        wrong: row.facts.wrong.join("、"),
                        points: row.facts.selected_points || row.facts.points,
                        paper_id: row.facts.paper_id,
                        recognized: rows,
                        scan_id: j.id,
                      },
                    );
                    refresh();
                    return "已确认识别记录";
                  })
                }
              >
                <h4>识别稿 #{j.id}</h4>
                <p>{j.result.warnings?.join("、")}</p>
                <Field label="核对总分">
                  <input
                    name="score"
                    defaultValue={row.facts.score || j.result.score}
                  />
                </Field>
                <ScanRows initial={j.result.items}/>
                <button>确认并保存识别结果</button>
              </Form>
            ))}
          <button
            disabled={a.busy}
            onClick={() =>
              a.run(async () => {
                const r = await request(root + "/study", "POST", {});
                J(r.job_id);
              })
            }
          >
            根据已保存事实分析
          </button>
          {state.data?.studies
            .filter((j) => j.status === "done")
            .map((j) => (
              <Form
                key={j.id}
                action={(d) =>
                  a.run(async () => {
                    const r = await request(root + "/study", "POST", {
                      study_id: j.id,
                      points: d.getAll("point"),
                    });
                    J(r.job_id);
                  })
                }
              >
                {j.result.targets?.map((t) => (
                  <label key={t.point}>
                    <input type="checkbox" value={t.point} name="point" />
                    {t.point}　{t.action}
                  </label>
                ))}
                <button>按所选考点生成巩固练习</button>
              </Form>
            ))}
          {state.data?.papers.map((p) => (
            <article key={p.id}>
              <p>练习 #{p.id}　{p.status}　{p.error}</p>
              {p.status === "done" && !p.result?.confirmed_at && <a href="#prep">前往备课与组卷确认稿件 #{p.id}</a>}
              {p.status === "done" && p.result?.confirmed_at && p.result.material && <Words ident={p.id}
                path={"/prep/papers/" + p.id + "/word"} title={p.result.material.title || "考后巩固练习"}
                params={{subject_id:"english", person:student}} />}
            </article>
          ))}
          <Progress job={job} onDone={() => R((x) => x + 1)} />
          {a.notice}
        </>
      )}
    </details>
  );
}

function ScanRows({initial}) {
  const [rows,R]=React.useState(initial);
  const edit=(i,v)=>R(rows.map((r,j)=>i===j?{...r,...v}:r));
  return <><input name="rows" type="hidden" value={JSON.stringify(rows)}/>
  <table><caption>核对识别结果</caption><thead><tr><th>题号</th><th>识别答案</th><th>判分</th></tr></thead>
    <tbody>{rows.map((item,i)=><tr key={i}>
      <td><input aria-label={`第${i+1}行题号`} required type="number" min="1" max="999" value={item.no??""} onChange={e=>edit(i,{no:e.target.value?Number(e.target.value):""})}/></td>
      <td><textarea aria-label={`第${i+1}行答案`} value={item.answer||""} onChange={e=>edit(i,{answer:e.target.value})}/></td>
      <td><select aria-label={`第${i+1}行判分`} value={item.mark||"待核"} onChange={e=>edit(i,{mark:e.target.value})}>
        {["待核","错题","部分得分","正确","未判"].map(mark=><option key={mark}>{mark}</option>)}</select></td></tr>)}</tbody></table>
    <Advanced body={rows} apply={next=>{if(!Array.isArray(next)||!next.every(r=>r&&Number.isInteger(r.no)&&typeof r.answer==="string"&&["待核","错题","部分得分","正确","未判"].includes(r.mark)))throw Error();R(next);}}/></>;
}
