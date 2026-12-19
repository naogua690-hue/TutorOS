import React from "react";
import { request, useAction, Form, Field } from "./shared";

export function ManualEdit({
  id, subject="english", slotId,
  detail,
  meta,
  question: q,
  chapter,
  block,
  position,
  onSaved,
  types,
}) {
  const a = useAction();
  return (
    <details>
      <summary>{q ? "手工修改此题" : "手工补一道题"}</summary>
      <Form
        action={(d) =>
          a.run(async () => {
            const fields = Object.fromEntries(d);
            for (const k of ["answers", "options"])
              fields[k] = fields[k]
                .split(/\r?\n/)
                .map((x) => x.trim())
                .filter(Boolean);
            const r = await request(
              "/prep/papers/" + id + "/manual-edit",
              "POST",
              {
                subject_id:subject, slot_id:slotId,
                version: detail.version,
                chapter:chapter || 0,
                block: block || 0,
                position: position || 0,
                fields,
                session_revision: meta.session_revision,
                prep_revision: meta.prep_revision,
              },
            );
            onSaved(r.job_id);
          })
        }
      >
        {!q && (
          <Field label="补题题型">
            <select name="qtype">
              {types.map((t) => (
                <option key={t} value={t}>
                  {t === "choice" ? "选择" : "填空"}
                </option>
              ))}
            </select>
          </Field>
        )}
        {[
          ["stem", "题干"],
          ["options", "选项（每行一项）"],
          ["answers", "答案（每行一项）"],
          ["explanation", "解析"],
        ].map(([k, l]) => (
          <Field key={k} label={l}>
            <textarea
              name={k}
              defaultValue={
                Array.isArray(q?.[k]) ? q[k].join("\n") : q?.[k] || ""
              }
            />
          </Field>
        ))}
        {q && <Field label="分值"><input name="score" type="number" min="0.01" step="any" defaultValue={q.points_value}/></Field>}
        <button disabled={a.busy}>保存为新稿</button>
      </Form>
      {a.notice}
    </details>
  );
}
