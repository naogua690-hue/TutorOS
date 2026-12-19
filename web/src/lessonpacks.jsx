import { TypstExport } from "./typst-export";
import React, { useState } from "react";
import {
  request,
  query,
  base,
  useAction,
  useData,
  Form,
  Field,
  Load,
  Choice,
} from "./shared";

function EditPack({ id, seq, refresh }) {
  const path = "/english/plans/" + id,
    record = useData(path, seq),
    a = useAction(),
    [answer, A] = useState(null),
    [review, V] = useState(null);
  const p = record.data,
    token = p?.revision;
  return (
    <article>
      <Load state={record} />
      {p && (
        <>
          <h3>
            备课包 #{id} · {p.target_date}
          </h3>
          <details>
            <summary>已保存的备课提示词</summary>
            <p>{p.prompt_text}</p>
          </details>
          {!p.archived && (
            <>
              <button
                disabled={a.busy}
                onClick={() =>
                  a.run(async () => {
                    const r = await request(path + "/generate", "POST");
                    A(r.text);
                    V(r.review);
                    return "模型已生成，请核对正文和审题意见";
                  })
                }
              >
                生成并审题
              </button>
              {review && (
                <details open>
                  <summary>审题意见</summary>
                  <p>{review.summary}</p>
                  {review.issues?.map((v, i) => (
                    <p key={i}>
                      {v.issue || v.description || JSON.stringify(v)}
                    </p>
                  ))}
                </details>
              )}
              <Form
                action={(d) =>
                  a.run(async () => {
                    await request(path, "PUT", {
                      text: d.get("text"),
                      status: d.get("status"),
                      expected_revision: token,
                    });
                    A(null);
                    refresh();
                    return "已确认并保存";
                  })
                }
              >
                <textarea
                  hidden
                  readOnly
                  key={id + "-" + token + "-" + (answer !== null)}
                  name="text"
                  value={
                    answer ??
                    (p.plan_body ? JSON.stringify(p.plan_body, null, 2) : "")
                  }
                />
                {answer == null && !p.plan_body && (
                  <p className="muted">旧版生 JSON 手动粘贴入口已隐藏，请点击上方「生成并审题」或前往「备课与组卷」。</p>
                )}
                <Field label="备课状态">
                  <select
                    name="status"
                    defaultValue={
                      p.status === "completed" ? "completed" : "ready"
                    }
                  >
                    <option value="ready">待授课</option>
                    <option value="completed">已授课</option>
                  </select>
                </Field>
                <label>
                  <input type="checkbox" required />
                  已核对题目、答案及教学内容
                </label>{" "}
                <button disabled={a.busy}>确认保存备课</button>
              </Form>
              {p.status !== "draft" && (
                <div className="actions">
                  <TypstExport title={"单元备课包-" + id} loadWord={v =>
                    request(path + "/word/" + (v === "teacher" ? "combined" : v) + "?revision=" + token, "GET", undefined, true)} />
                  {Object.entries({
                    student: "学生卷",
                    teacher: "教师版",
                    combined: "合订版",
                  }).map(([v, n]) => (
                    <a
                      key={v}
                      download
                      href={base + path + "/word/" + v + "?revision=" + token}
                    >
                      {n} · 备课包 #{id}
                    </a>
                  ))}
                </div>
              )}
            </>
          )}
          <button
            disabled={a.busy}
            onClick={() =>
              a.run(async () => {
                await request(
                  path +
                    "/archived?" +
                    query({ archived: !p.archived, revision: token }),
                  "PUT",
                );
                refresh();
                return p.archived ? "已恢复" : "已作废";
              })
            }
          >
            {p.archived ? "恢复备课包" : "作废备课包"}
          </button>
        </>
      )}
      {a.notice}
    </article>
  );
}
export function LessonPacks() {
  const [seq, R] = useState(0),
    refresh = () => R((n) => n + 1),
    [archive, T] = useState(false),
    [id, S] = useState(null),
    [checked, C] = useState([]),
    a = useAction();
  const [book, B] = useState(""),
    [unit, U] = useState(""),
    books = useData("/english/books"),
    ppl = useData("/students?subject_id=english");
  const chosenBook = book || Object.keys(books.data || {})[0] || "",
    units = books.data?.[chosenBook] || [],
    code = unit || units[0]?.unit_code || "";
  const words = useData(
    code
      ? "/english/vocabulary?" + query({ book: chosenBook, unit: code })
      : null,
  );
  const list = useData("/english/plans?archived=" + archive, seq);
  return (
    <details className="panel">
      <summary>教材单元备课包</summary>
      <Form
        action={(d) =>
          a.run(async () => {
            const r = await request("/english/plans", "POST", {
              student_ids: d.getAll("student").map(Number),
              target_date: d.get("date"),
              duration: +d.get("duration"),
              mode: d.get("mode"),
              book: chosenBook,
              unit: code,
              words: d.getAll("word"),
              notes: d.get("notes"),
              token: crypto.randomUUID(),
            });
            S(r.id);
            refresh();
            return "备课草稿及提示词已保存";
          })
        }
      >
        <fieldset>
          <legend>备课学生（1～2 位）</legend>
          {ppl.data?.map((s) => (
            <label key={s.id}>
              <input name="student" type="checkbox" value={s.id} />
              {s.name}
            </label>
          ))}
        </fieldset>
        <Field label="目标日期">
          <input name="date" type="date" required />
        </Field>
        <Field label="时长（分钟）">
          <input
            name="duration"
            type="number"
            min="30"
            max="360"
            defaultValue="120"
          />
        </Field>
        <Field label="授课模式">
          <select name="mode">
            <option value="standard">标准综合</option>
            <option value="vocab_heavy">词汇攻坚</option>
          </select>
        </Field>
        <Choice
          label="教材册别"
          value={chosenBook}
          onChange={(x) => {
            B(x);
            U("");
          }}
          items={Object.keys(books.data || {}).map((s) => [s, s])}
        />
        <Choice
          label="教材单元"
          value={code}
          onChange={U}
          items={units.map((u) => [u.unit_code, u.title])}
        />
        <details>
          <summary>选择本课词汇</summary>
          <p>
            {words.data?.source}　{words.data?.notice}
          </p>
          {words.data?.words?.map((w, i) => (
            <label key={i}>
              <input type="checkbox" value={w.en} name="word" />
              {w.en} · {w.cn}　
            </label>
          ))}
        </details>
        <Field label="教学要求">
          <textarea name="notes" />
        </Field>
        <button disabled={a.busy}>保存草稿并生成提示词</button>
      </Form>
      <h3>已存单元备课包</h3>
      <label>
        <input
          checked={archive}
          type="checkbox"
          onChange={(e) => {
            T(e.target.checked);
            C([]);
          }}
        />
        查看已作废备课包
      </label>
      {list.data?.map((p) => (
        <p key={p.id}>
          {archive && (
            <input
              type="checkbox"
              aria-label={"清理备课包 #" + p.id}
              checked={checked.includes(p.id)}
              onChange={(e) =>
                C(
                  e.target.checked
                    ? [...checked, p.id]
                    : checked.filter((i) => i !== p.id),
                )
              }
            />
          )}
          <button onClick={() => S(p.id)}>
            备课包 #{p.id} · {p.target_date}
          </button>
        </p>
      ))}
      {archive && checked.length > 0 && (
        <button
          onClick={() =>
            a.run(async () => {
              if (!confirm("确认清理勾选的备课包？有引用的稿件会保留追溯。"))
                return;
              const r = await request(
                "/english/plans/clear-trash",
                "POST",
                checked,
              );
              S(null);
              C([]);
              refresh();
              return (
                "删除 " + r.deleted + " 份，保留追溯 " + r.retained + " 份"
              );
            })
          }
        >
          清理勾选备课包
        </button>
      )}
      {id && <EditPack key={id} id={id} seq={seq} refresh={refresh} />}{" "}
      {a.notice}
    </details>
  );
}
