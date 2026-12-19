import React, { useState } from "react";
import {
  request,
  query,
  useAction,
  useData,
  Field,
  Form,
  Choice,
  Load,
} from "./shared";
import { Progress } from "./prep";

export function ClassSession({ s, student, refresh }) {
  const [open, O] = useState(false),
    [seq, R] = useState(0),
    [paper, P] = useState(""),
    [job, J] = useState(0),
    a = useAction();
  const root = "/english/sessions/" + s.id,
    notes = useData(open ? root + "/capture" : null, seq);
  const view = useData(
    open
      ? root + "/retests/" + student + "?" + query({ paper_id: paper })
      : null,
    seq,
  );
  const reload = () => R((v) => v + 1),
    pending = notes.data?.pending,
    parsed = pending?.parsed || notes.data?.blank;
  return (
    <details
      onToggle={(e) => {
        if (e.target === e.currentTarget) O(e.currentTarget.open);
      }}
    >
      <summary>课次 #{s.id} · 课堂复测与课后记录</summary>
      {open && (
        <>
          <Load state={view} />
          {view.data && (
            <>
              <Choice
                label="本课学生卷"
                value={view.data.paper_id || ""}
                onChange={P}
                items={Object.entries(view.data.papers)}
              />
              {view.data.paper_id && (
                <Form
                  key={view.data.paper_id + JSON.stringify(view.data.version)}
                  action={(d) =>
                    a.run(async () => {
                      await request(root + "/retests/" + student, "PUT", {
                        paper_id: view.data.paper_id,
                        numbers: d.getAll("no").map(Number),
                        version: view.data.version,
                      });
                      reload();
                      return "待复测题号已保存";
                    })
                  }
                >
                  {Object.entries(view.data.questions).map(([no, item]) => (
                    <label key={no}>
                      <input
                        type="checkbox"
                        name="no"
                        value={no}
                        defaultChecked={view.data.observations.some(
                          (v) =>
                            v.paper_id === view.data.paper_id &&
                            v.no === +no &&
                            v.outcome === "retest",
                        )}
                      />
                      第 {no} 题　{item.question?.stem}
                    </label>
                  ))}
                  <button>保存待复测题号</button>
                </Form>
              )}
              {view.data.followups.map((item) => (
                <article key={item.source.id}>
                  <p>
                    {item.source.point}　
                    {item.question?.stem || "本地题库暂缺变题"}
                  </p>
                  {item.question &&
                    [true, false].map((ok) => (
                      <button
                        key={String(ok)}
                        onClick={() =>
                          a.run(async () => {
                            await request(
                              root +
                                "/retests/" +
                                student +
                                "/" +
                                item.source.id,
                              "PUT",
                              {
                                question_id: item.question.id,
                                expected_version: item.record?.version || 0,
                                passed: ok,
                              },
                            );
                            reload();
                          })
                        }
                      >
                        {ok ? "独立答对" : "仍需巩固"}
                      </button>
                    ))}
                </article>
              ))}
            </>
          )}
          <Load state={notes} />
          {notes.data && (
            <Form
              key={pending?.id || 0}
              action={(d) =>
                a.run(async () => {
                  const answer = await request(root + "/capture", "POST", {
                    text: d.get("raw"),
                    organize: !!d.get("organize"),
                    expected_revision: s.revision,
                  });
                  J(answer.job_id || 0);
                  reload();
                  return "课后原文已保存";
                })
              }
            >
              <Field label="本课原始速记">
                <textarea
                  required
                  name="raw"
                  defaultValue={pending?.raw_text || ""}
                />
              </Field>
              <label>
                <input type="checkbox" name="organize" />
                用模型按学生代号整理
              </label>
              <button disabled={a.busy}>保存课后原文</button>
            </Form>
          )}
          {pending && (
            <Form
              key={pending.id + JSON.stringify(parsed)}
              action={(d) =>
                a.run(async () => {
                  const data = {
                    ...parsed,
                    homework: d.get("homework"),
                    next_focus: d.get("next_focus"),
                    students: { ...parsed.students },
                  };
                  for (const alias of Object.keys(data.students))
                    data.students[alias] = {
                      performance: d.get(alias),
                      weak_points: d
                        .get(alias + "Points")
                        .split(/[、,\s]+/)
                        .filter(Boolean),
                      homework_status: d.get(alias + "Work"),
                    };
                  data.modules = d
                    .get("modules")
                    .split(/[、,\s]+/)
                    .filter(Boolean)
                    .map((pair) => {
                      const [id, role] = pair.split("/");
                      return { id, role };
                    });
                  await request(
                    root + "/capture/" + pending.id + "/confirm",
                    "POST",
                    data,
                  );
                  refresh();
                  reload();
                  return "已确认并关联课堂";
                })
              }
            >
              {Object.entries(parsed.students).map(([alias, v]) => (
                <fieldset key={alias}>
                  <legend>{alias}</legend>
                  <Field label="课堂表现">
                    <textarea name={alias} defaultValue={v.performance} />
                  </Field>
                  <Field label="已观察到的薄弱考点编号">
                    <input
                      name={alias + "Points"}
                      defaultValue={v.weak_points.join("、")}
                    />
                  </Field>
                  <Field label="作业检查">
                    <select
                      name={alias + "Work"}
                      defaultValue={v.homework_status}
                    >
                      {["", "完成", "部分完成", "未完成", "未检查"].map((x) => (
                        <option key={x}>{x}</option>
                      ))}
                    </select>
                  </Field>
                </fieldset>
              ))}
              <Field label="本课模块与用途（例 M01/teach，多项用顿号隔开）">
                <input
                  name="modules"
                  defaultValue={parsed.modules
                    .map((m) => m.id + "/" + m.role)
                    .join("、")}
                />
              </Field>
              <Field label="共同作业">
                <textarea name="homework" defaultValue={parsed.homework} />
              </Field>
              <Field label="下次重点">
                <textarea name="next_focus" defaultValue={parsed.next_focus} />
              </Field>
              <p>{parsed.unclear?.join("、")}</p>
              <button disabled={a.busy}>确认并关联本课</button>
            </Form>
          )}
          <Progress job={job} onDone={reload} />
          {a.notice}
        </>
      )}
    </details>
  );
}
