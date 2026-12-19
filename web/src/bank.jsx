import {statusLabel,jobMessage} from "./job-labels";
import React, { useState } from "react";
import {
  request,
  query,
  useData,
  useAction,
  Form,
  Field,
  Load,
} from "./shared";
import { Progress } from "./prep";

export function QuestionEditor({ question: q, refresh, subject="english" }) {
  const a = useAction(),
    root = "/"+subject+"/bank/questions/" + q.id;
  return (
    <details>
      <summary>审校与修改此题</summary>
      <p>
        可信等级　
        {
          {
            teacher: "教师已确认",
            unverified: "待核对",
            flagged: "存疑",
            printed: "印刷答案",
            ai_verified: "已通过盲解",
          }[q.trust]
        }
      </p>
      <Form
        key={q.revision}
        action={(d) =>
          a.run(async () => {
            const fields = Object.fromEntries(d);
            for (const name of ["options", "answers"])
              fields[name] = fields[name]
                .split(/\r?\n/)
                .map((t) => t.trim())
                .filter(Boolean);
            await request(root, "PUT", {
              ...fields,
              expected_revision: q.revision,
            });
            refresh();
            return "题目已保存";
          })
        }
      >
        {[
          ["stem", "题干"],
          ["options", "选项（每行一项）"],
          ["answers", "答案（每行一项）"],
          ["explanation", "解析"],
        ].map(([k, l]) => (
          <Field key={k} label={l}>
            <textarea
              name={k}
              defaultValue={Array.isArray(q[k]) ? q[k].join("\n") : q[k]}
            />
          </Field>
        ))}
        <button disabled={a.busy}>教师核对并保存</button>
      </Form>
      <button
        disabled={a.busy}
        onClick={() =>
          a.run(async () => {
            await request(root + "/verify", "POST");
            refresh();
            return "已完成本题盲解流程";
          })
        }
      >
        双模型盲解
      </button>
      <button
        disabled={a.busy}
        onClick={() =>
          a.run(async () => {
            await request(
              root +
                "/archived?" +
                query({ archived: !q.archived, revision: q.revision }),
              "PUT",
            );
            refresh();
          })
        }
      >
        {q.archived ? "恢复此题" : "作废此题"}
      </button>
      {a.notice}
    </details>
  );
}

export function BankTools({ refresh, subjectName, subject }) {
  const [open, O] = useState(true),
    [seq, R] = useState(0),
    [job, J] = useState(0),
    a = useAction(),
    root = "/"+subject+"/bank",
    state = useData(open ? root : null, seq),
    info = state.data;
  const reload = () => {
    R((x) => x + 1);
    refresh();
  };
  return (
    <section><h3>{subjectName}资料收件箱与批量建库</h3>
      {open && (
        <>
          <Load state={state} />
          <Form
            action={(d) =>
              a.run(async () => {
                let count = 0;
                for (const f of d.getAll("pdf")) {
                  const res = await request(
                    root +
                      "/import?" +
                      query({
                        kind: d.get("kind"),
                        title: f.name.replace(/\.pdf$/i, ""),
                      }),
                    "POST",
                    f,
                  );
                  if (res.job_id) {
                    J(res.job_id);
                    count++;
                  }
                }
                reload();
                return "已排队 " + count + " 份，其余已入库。";
              })
            }
          >
            <Field label="公开试题或讲义 PDF（可多选）">
              <input
                type="file"
                name="pdf"
                accept="application/pdf"
                multiple
                required
              />
            </Field>
            <Field label="资料类型">
              <select name="kind">
                <option value="real_exam">真题</option>
                <option value="workbook">练习册</option>
                <option value="handout">讲义</option>
              </select>
            </Field>
            <button disabled={a.busy}>导入所选资料</button>
          </Form>
          {info && (
            <>
              {info.materials.filter(m => m.failed_pages?.length).map(m => (
                <div key={m.id}>
                  《{m.title}》第 {m.failed_pages.join("、")} 页待识别，已入库 {m.question_count} 题。
                  <button type="button" disabled={a.busy} onClick={() => a.run(async () => {
                    const res = await request(root + "/materials/" + m.id + "/retry", "POST");
                    J(res.job_id);
                    reload();
                    return "已安排重试 " + res.failed_pages.length + " 页。";
                  })}>仅重试失败页</button>
                </div>
              ))}
              <details>
                <summary>已导入资料（{info.materials.length}）</summary>
                {info.materials.map((m) => (
                  <p key={m.id}>
                    {m.title} · {m.page_count} 页 · {statusLabel(m.status)}
                    {m.note && <small>　{m.note}</small>}
                  </p>
                ))}
              </details>
              <details>
                <summary>按考点建库</summary>
                {[
                  ["draft_card", "missing", "起草缺少的讲解卡"],
                  ["fill_point", "gaps", "按已确认讲解卡补足题库"],
                ].map(([kind, key, label]) => (
                  <Form
                    key={kind}
                    action={(d) =>
                      a.run(async () => {
                        const ids = d.getAll("id");
                        if (!ids.length) throw Error("请选择要处理的项目。");
                        const res = await request(
                          root + "/build/" + kind,
                          "POST",
                          { ids },
                        );
                        J(res.ids[0]);
                        reload();
                        return "已排队 " + res.ids.length + " 项";
                      })
                    }
                  >
                    <fieldset>
                      <legend>
                        {label}（{info[key].length} 项）
                      </legend>
                      <button
                        type="button"
                        onClick={(e) =>
                          e.currentTarget.form
                            .querySelectorAll("[name=id]")
                            .forEach((el) => (el.checked = true))
                        }
                      >
                        全选
                      </button>
                      {info[key].map((id) => (
                        <label key={id}>
                          <input type="checkbox" name="id" value={id} />
                          {id}
                        </label>
                      ))}
                    </fieldset>
                    <button disabled={a.busy || !info[key].length}>
                      {label}
                    </button>
                  </Form>
                ))}
                <details>
                  <summary>各考点题量</summary>
                  {Object.entries(info.coverage).map(([id, v]) => (
                    <p key={id}>
                      {id}　{v.total} 道
                    </p>
                  ))}
                </details>
              </details>
              <details>
                <summary>待审题目（{info.review_count}）</summary>
                {info.review.map((q) => (
                  <article key={q.id}>
                    <p>
                      #{q.id}　{q.stem}
                    </p>
                    <QuestionEditor subject={subject} question={q} refresh={reload} />
                  </article>
                ))}
              </details>
              {info.jobs.map((j) => (
                <div key={j.id}>
                  <button onClick={() => J(j.id)}>任务 #{j.id}</button>　
                  {statusLabel(j.status)}　{jobMessage(j.error,j.progress)}
                  {j.error&&<details><summary>错误详情</summary><code>{j.error}</code></details>}
                  {j.status === "queued" && (
                    <button
                      onClick={() =>
                        a.run(async () => {
                          await request(
                            root + "/jobs/" + j.id + "/cancel",
                            "POST",
                          );
                          reload();
                        })
                      }
                    >
                      取消排队
                    </button>
                  )}
                </div>
              ))}
            </>
          )}
          <Progress job={job} onDone={reload} />
          {a.notice}
        </>
      )}
    </section>
  );
}
