import { OutlinePDF } from "./typst-export";
import React, { useEffect, useState } from "react";
import { useEscapeBack } from "./navigation";
import { SessionPlan } from "./sessionplan";
import {
  request,
  query,
  useAction,
  useData,
  Form,
  Field,
  Choice,
  Load,
} from "./shared";

export function Route({ id, subject = "english" }) {
  const [seq, R] = useState(0),
    [module, M] = useState(""),
    a = useAction(),
    root = "/students/" + id,
    subjectQuery = subject ? "?" + query({ subject_id: subject }) : "";
  useEffect(() => {
    M("");
  }, [id, subject]);
  const route = useData(root + "/route" + subjectQuery, seq),
    all = useData(
      subject === "english"
        ? "/english/modules"
        : "/library/" + encodeURIComponent(subject) + "/modules",
    ),
    learning = useData(root + "/learning" + subjectQuery, seq),
    facts = useData(
      module
        ? root + "/learning/" + encodeURIComponent(module) + "/evidence" + subjectQuery
        : null,
      seq,
    );
  const moduleRows = Array.isArray(all.data) ? all.data : [];
  const learningRows = Array.isArray(learning.data) ? learning.data : [];
  const current = learningRows.find((r) => r?.module?.id === module);
  const labels = Object.fromEntries([
    ...learningRows
      .filter((r) => r?.module?.id)
      .map((r) => [r.module.id, r.module.name || r.module.id]),
    ...moduleRows
      .filter((m) => m?.id)
      .map((m) => [m.id, m.name || m.id]),
  ]);
  const moduleOptions = Object.entries(labels);
  const routeRecord = route.data?.route;
  const routeModules = Array.isArray(routeRecord?.modules) ? routeRecord.modules : [];
  const routeRevision = routeRecord?.revision ?? 0;
  const recommendations = Array.isArray(route.data?.recommendations)
    ? route.data.recommendations
    : [];
  const exams = Array.isArray(route.data?.exams) ? route.data.exams : [];
  const evidenceRows = Array.isArray(facts.data) ? facts.data : [];
  return (
    <details className="panel">
      <summary>个人学习路线与学情明细</summary>
      <Load state={route} />
      {route.data === null && !route.error && (
        <p className="empty-state">
          当前学科尚无学习路线记录，可在完成学科建库或授课后配置授课顺序与考试日期。
        </p>
      )}
      {route.data && (
        <>
          <h3>下一课建议</h3>
          {recommendations.length > 0 ? (
            recommendations.map((r) => (
              <p key={r.module_id}>
                {labels[r.module_id] || r.module_id}　{r.reason}
              </p>
            ))
          ) : (
            <p className="empty-state">
              当前学科暂无下一课建议，保存授课顺序或累计学情后将自动生成。
            </p>
          )}
          {routeModules.length === 0 && moduleOptions.length === 0 && all.data !== undefined ? (
            <p className="empty-state">
              当前学科暂未配置知识模块，可先到「学科知识库」添加模块后再编排路线。
            </p>
          ) : (
            <>
              {routeModules.length === 0 && (
                <p className="empty-state">
                  当前学科尚未保存学习路线，可在下方填写模块编号保存。
                </p>
              )}
              <Form
                action={(d) =>
                  a.run(async () => {
                    await request(root + "/route" + subjectQuery, "PUT", {
                      modules: d
                        .get("order")
                        .split(/[、,\s]+/u)
                        .filter(Boolean),
                      expected_revision: routeRevision,
                      subject_id: subject,
                    });
                    R(seq + 1);
                    return "路线已保存";
                  })
                }
              >
                <Field label="授课顺序（模块编号）">
                  <textarea
                    key={subject + ":" + routeRevision}
                    name="order"
                    placeholder="填写模块编号，可用顿号或逗号分隔"
                    defaultValue={routeModules.join("、")}
                  />
                </Field>
                <button>保存路线</button>
              </Form>
            </>
          )}
          <h3>考试日期</h3>
          {exams.length > 0 ? (
            exams.map((e) => (
              <p key={e.id}>
                {e.exam_date}　{e.title}{" "}
                <button
                  onClick={() =>
                    a.run(async () => {
                      await request(
                        root + "/exam-dates/" + e.id + subjectQuery,
                        "DELETE",
                      );
                      R(seq + 1);
                    })
                  }
                >
                  移除日期
                </button>
              </p>
            ))
          ) : (
            <p className="empty-state">当前学科暂无已登记的考试日期。</p>
          )}
          <Form
            action={(d) =>
              a.run(async () => {
                await request(
                  root + "/exam-dates" + subjectQuery,
                  "POST",
                  { ...Object.fromEntries(d), subject_id: subject },
                );
                R(seq + 1);
                return "考试日期已保存";
              })
            }
          >
            <Field label="考试名称">
              <input required name="title" />
            </Field>
            <Field label="考试日期">
              <input name="exam_date" type="date" required />
            </Field>
            <button>保存考试日期</button>
          </Form>
        </>
      )}
      <h3>考点学情与证据</h3>
      {learning.error && <p role="alert">{learning.error}</p>}
      {moduleOptions.length > 0 ? (
        <Choice
          label="查看考点证据"
          value={module}
          onChange={M}
          items={[
            ["", "选择模块"],
            ...moduleOptions.map(([k, n]) => [k, k === n ? k : k + "　" + n]),
          ]}
        />
      ) : (
        all.data !== undefined &&
        learning.data !== undefined &&
        !learning.error && (
          <p className="empty-state">
            当前学科暂无可选知识模块与学情记录，建库或授课后可在此查看考点证据。
          </p>
        )
      )}
      {current && (
        <Form
          action={(d) =>
            a.run(async () => {
              await request(
                root + "/learning/" + encodeURIComponent(module) + subjectQuery,
                "PUT",
                {
                  status: d.get("status"),
                  expected_updated_at: current.updated_at || "",
                  subject_id: subject,
                },
              );
              R(seq + 1);
              return "已保存教师判断";
            })
          }
        >
          <Field label="教师确认状态">
            <select
              key={subject + ":" + module + ":" + (current.status || "new")}
              name="status"
              defaultValue={current.status}
            >
              {Object.entries({
                new: "未学",
                learned: "学过",
                mastered: "掌握",
                weak: "薄弱",
                skipped: "跳过",
              }).map(([k, n]) => (
                <option value={k} key={k}>
                  {n}
                </option>
              ))}
            </select>
          </Field>
          <button>保存学情判断</button>
        </Form>
      )}
      {module && <Load state={facts} />}
      {module && facts.data !== undefined && !facts.error && evidenceRows.length === 0 && (
        <p className="empty-state">该模块暂无学情证据记录。</p>
      )}
      {evidenceRows.map((f) => (
        <p key={f.id}>
          {f.happened_on}　{{lesson:"课堂",attempt:"作答",exam:"考试",teacher:"老师确认"}[f.kind] || "学习记录"}　{f.result?.text || current?.module?.points?.find(p=>p.id===f.point_id)?.name || labels[module] || module}
        </p>
      ))}
      {a.notice}
    </details>
  );
}
export function Reviews({ id, subject }) {
  const [kind, K] = useState("history"),
    [seq, R] = useState(0),
    [edit, E] = useState(null),
    a = useAction(),
    path = "/students/" + id + "/reviews/" + kind + "?subject_id=" + subject,
    state = useData(path, seq);
  return (
    <details className="panel">
      <summary>历史回顾与分析复盘</summary>
      <Choice
        label="记录类型"
        value={kind}
        onChange={(v) => {
          K(v);
          E(null);
        }}
        items={[
          ["history", "历史回顾"],
          ["analysis", "分析复盘"],
        ]}
      />
      {state.data && (
        <Form
          key={kind + "-" + (edit?.id || "new") + "-" + seq}
          action={(d) =>
            a.run(async () => {
              const body = Object.fromEntries(d);
              if (kind === "analysis") body.confirmed = !!body.confirmed;
              await request(path, "POST", {
                body,
                record_id: edit?.id,
                expected_revision: edit?.revision,
                request_token: crypto.randomUUID(),
              });
              E(null);
              R(seq + 1);
              return "已保存记录";
            })
          }
        >
          {Object.entries(state.data.fields).map(([k, n]) => (
            <Field key={k} label={n}>
              {k === "certainty" ? (
                <select name={k} defaultValue={edit?.body[k]}>
                  <option>约略</option>
                  <option>明确</option>
                </select>
              ) : (
                <input
                  type={
                    k === "analysis_date"
                      ? "date"
                      : k.endsWith("_month")
                        ? "month"
                        : "text"
                  }
                  name={k}
                  defaultValue={edit?.body[k] || ""}
                />
              )}
            </Field>
          ))}
          {kind === "analysis" && (
            <label>
              <input name="confirmed" required type="checkbox" />
              已核对事实与措辞
            </label>
          )}
          <button>保存记录</button>
        </Form>
      )}
      {state.data?.rows.map((r) => (
        <article key={r.id}>
          <strong>
            {r.body.title} · {r.body.period}
            {r.archived ? "（已作废）" : ""}
          </strong>
          <p>{r.body.summary || r.body.content}</p>
          {!r.archived && <button onClick={() => E(r)}>编辑此记录</button>}{" "}
          <button
            onClick={() =>
              a.run(async () => {
                await request(
                  "/students/" +
                    id +
                    "/reviews/" +
                    kind +
                    "/" +
                    r.id +
                    "/archived?" +
                    query({
                      subject_id: subject,
                      revision: r.revision,
                      archived: !r.archived,
                    }),
                  "PUT",
                );
                R(seq + 1);
              })
            }
          >
            {r.archived ? "恢复记录" : "作废记录"}
          </button>
        </article>
      ))}
      {a.notice}
    </details>
  );
}
export function SessionPrep({ s, refresh, initialOpen=false }) {
  const [show, H] = useState(initialOpen),
    [seq, R] = useState(0),
    a = useAction(),
    root = "/sessions/" + s.id;
  const data = useData(
    show ? root + "/preparations?subject_id=" + s.subject_id : null,
    seq,
  );
  const canOpen = ["planned", "prepared"].includes(s.status);
  useEscapeBack(show && canOpen, () => H(false), 1);
  if (!canOpen) return null;
  return (
    <details open={show}
      onToggle={(e) => {
        if (e.currentTarget === e.target) H(e.currentTarget.open);
      }}
    >
      <summary>课次 #{s.id} · 准备授课</summary>
      {data.data?.blocks?.manual_notes && <><p>{data.data.blocks.manual_notes}</p>
        <OutlinePDF subject={s.subject_id} sid={s.id} notes={data.data.blocks.manual_notes} /></>}
      {data.data && Object.keys(data.data.choices||{}).length>0 && (
        <Form
          action={(d) =>
            a.run(async () => {
              await request(root + "/adopt", "POST", {
                subject_id: s.subject_id,
                job_id: +d.get("job"),
                session_revision: s.revision,
                prep_revision: data.data.revision,
              });
              refresh();
              R(seq + 1);
              return "本课已采用所选稿件";
            })
          }
        >
          <Field label="与本课学生一致的已确认备课">
            <select required name="job">
              <option value="">选择稿件</option>
              {Object.entries(data.data.choices).map(([id, n]) => (
                <option key={id} value={id}>
                  {n}
                </option>
              ))}
            </select>
          </Field>
          <button>采用为本课备课</button>
        </Form>
      )}
      {s.subject_id === "english" && data.data && (
        <SessionPlan
          s={s}
          prep={data.data}
          refresh={() => {
            R((x) => x + 1);
            refresh();
          }}
        />
      )}
      {s.subject_id !== "english" && s.status === "planned" && (
        <Form
          action={(d) =>
            a.run(async () => {
              await request(root + "/manual-preparation", "POST", {
                subject_id: s.subject_id,
                notes: d.get("notes"),
                expected_revision: s.revision,
              });
              refresh();
              return "课次备课已保存";
            })
          }
        >
          <Field label="手工备课记录">
            <textarea required name="notes" />
          </Field>
          <button>保存本课备课</button>
        </Form>
      )}
      {a.notice}
    </details>
  );
}
