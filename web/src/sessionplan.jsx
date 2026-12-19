import { TypstExport } from "./typst-export";
import React, { useState } from "react";
import {
  request,
  useAction,
  useData,
  Form,
  Field,
  downloadBlob,
  query,
} from "./shared";
import { Progress } from "./prep";

export function SessionPlan({ s, prep, refresh }) {
  const a = useAction(),
    [student, selectStudent] = useState(s.student_ids[0]),
    [job, J] = useState(0),
    [book, B] = useState(s.course_plan?.unit?.book || ""),
    books = useData("/english/books"),
    modules = useData("/english/modules");
  const url = "/english/sessions/" + s.id,
    versions = { session_revision: s.revision, prep_revision: prep.revision };
  const oldKinds =
    s.course_plan?.kinds ||
    (s.modules.some((m) => m.phase === "planned") ? ["module"] : []);
  return (
    <details>
      <summary>调整课型、生成模块备课与课次卷</summary>
      <Form
        action={(d) =>
          a.run(async () => {
            const kinds = d.getAll("kind"),
              selected = kinds.includes("module")
                ? d.getAll("module").map((m) => [m, d.get("role" + m)])
                : [];
            const plan = kinds.length
              ? {
                  kinds,
                  unit: { book, code: d.get("unit") },
                  free_brief: d.get("brief"),
                }
              : null;
            await request(url + "/plan", "PUT", {
              session_date: d.get("date"),
              duration_minutes: +d.get("minutes"),
              modules: selected,
              course_plan: plan,
              expected_revision: s.revision,
              prep_revision: prep.revision,
            });
            refresh();
            return "课次计划已保存";
          })
        }
      >
        <Field label="调整授课日期">
          <input
            type="date"
            name="date"
            required
            defaultValue={s.session_date}
          />
        </Field>
        <Field label="调整课时（分钟）">
          <input
            type="number"
            name="minutes"
            min="1"
            max="720"
            required
            defaultValue={s.duration_minutes}
          />
        </Field>
        {["module", "unit", "free"].map((k, i) => (
          <label key={k}>
            <input
              type="checkbox"
              name="kind"
              value={k}
              defaultChecked={oldKinds.includes(k)}
            />
            {["模块课", "单元课", "自由课"][i]}
          </label>
        ))}
        <details>
          <summary>选择模块和教学用途</summary>
          {modules.data?.map((m) => {
            const old = s.modules.find(
              (v) => v.phase === "planned" && v.module_id === m.id,
            );
            return (
              <div key={m.id}>
                <label>
                  <input
                    type="checkbox"
                    name="module"
                    value={m.id}
                    defaultChecked={!!old}
                  />
                  {m.name}
                </label>
                <select
                  aria-label={m.name + "教学用途"}
                  name={"role" + m.id}
                  defaultValue={old?.role || "teach"}
                >
                  <option value="teach">新讲</option>
                  <option value="review">复习</option>
                </select>
              </div>
            );
          })}
        </details>
        <Field label="计划教材">
          <select value={book} onChange={(e) => B(e.target.value)}>
            <option value="">选择册别</option>
            {Object.keys(books.data || {}).map((b) => (
              <option key={b}>{b}</option>
            ))}
          </select>
        </Field>
        <Field label="计划单元">
          <select
            name="unit"
            key={book}
            defaultValue={s.course_plan?.unit?.code || ""}
          >
            <option value="">选择单元</option>
            {books.data?.[book]?.map((u) => (
              <option key={u.unit_code} value={u.unit_code}>
                {u.title}
              </option>
            ))}
          </select>
        </Field>
        <Field label="自由课要求">
          <textarea name="brief" defaultValue={s.course_plan?.free_brief} />
        </Field>
        <button disabled={a.busy}>保存课次计划</button>
      </Form>
      <button
        disabled={a.busy}
        onClick={() =>
          a.run(async () => {
            J((await request(url + "/generate", "POST", versions)).job_id);
          })
        }
      >
        按已存计划生成 AI 备课
      </button>
      <Progress job={job} onDone={() => {}} />
      <Form
        action={(d) =>
          a.run(async () => {
            await request(url + "/blocks", "POST", {
              ...versions,
              redo: d.get("redo") || null,
              notes: {
                homework: d.get("homework"),
                timing: d.get("timing"),
                vocabulary: d.get("vocab"),
              },
            });
            refresh();
            return "备课板块已保存";
          })
        }
      >
        <Field label="重做板块">
          <select name="redo">
            <option value="">全部模块备课</option>
            {Object.entries({
              guides: "讲解",
              practice: "共同练习",
              personal: "个人练习",
              notes: "教师备注",
            }).map(([k, l]) => (
              <option key={k} value={k}>
                {l}
              </option>
            ))}
          </select>
        </Field>
        {[
          ["vocab", "vocabulary", "词汇"],
          ["timing", "timing", "时间安排"],
          ["homework", "homework", "作业"],
        ].map(([key, field, label]) => (
          <Field label={label} key={key}>
            <input
              name={key}
              defaultValue={prep.blocks?.notes?.[field] || ""}
            />
          </Field>
        ))}
        <button disabled={a.busy}>生成或重做本地备课</button>
      </Form>
      {prep.revision > 0 && (
        <Form
          action={(d) =>
            a.run(async () => {
              const audience = d.get("edition");
              await downloadBlob(
                await request(
                  url +
                    "/word/" +
                    audience +
                    "?" +
                    query({
                      revision: prep.revision,
                      student: d.get("student"),
                    }),
                  "POST",
                  undefined,
                  true,
                ),
                "课次-" + s.id + "-" + audience + ".docx",
              );
            })
          }
        >
          <Field label="课次卷对象">
            <select name="student" value={student} onChange={e => selectStudent(e.target.value)}>
              {s.student_ids.map((id) => (
                <option key={id} value={id}>
                  档案 #{id}
                </option>
              ))}
            </select>
          </Field>
          <Field label="课次卷版本">
            <select name="edition">
              <option value="student">学生卷</option>
              <option value="teacher">普通教师版</option>
              <option value="teacher_quick">教师速讲版</option>
            </select>
          </Field>
          <TypstExport title={"课次-" + s.id} loadWord={v => request(url + "/word/" + v + "?" +
            query({revision: prep.revision, student}), "POST", undefined, true)} />
          <button disabled={a.busy}>生成并登记课次卷</button>
        </Form>
      )}
      {a.notice}
    </details>
  );
}
