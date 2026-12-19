import React, { useState } from "react";
import { useEscapeBack } from "./navigation";
import {
  request,
  query,
  useData,
  useAction,
  Field,
  Form,
  Choice,
  Load,
} from "./shared";

import { Intake, StageReports, Exams } from "./records";

import { ClassSession } from "./classroom";
import { Route, Reviews, SessionPrep } from "./route";

const fields = {
  name: "姓名或称呼",
  grade: "年级",
  subjects: "授课科目",
  textbook: "教材版本",
  current_scores: "当前成绩描述",
  personality: "性格特点",
  learning_foundation: "学习基础",
  execution_ability: "作业与执行能力",
  teaching_preferences: "教学偏好",
  notes: "私人备注",
  school_stage: "学段",
};

function Editor({ student, subjects, active, onSaved }) {
  const initialSubjects = student?.subjects?.split("、").filter(Boolean);
  const [chosen, C] = useState(student ? initialSubjects || [] : active ? [active] : []),
    [conflict, K] = useState(null),
    a = useAction();
  const [stage, St] = useState(student?.school_stage || "初中"),
    [profileScope, Ps] = useState(active),
    [editProfile, Ep] = useState(false);
  const profileFields = useData(
    editProfile
      ? "/profile-fields?" + query({ stage, subject: profileScope })
      : null,
  );
  const prior = student?.subject_profiles?.find(
    (row) => row.school_stage === stage && row.subject === profileScope,
  );
  async function submit(d) {
    const profile = Object.fromEntries(
      Object.keys(fields).map((k) => [k, d.get(k) ?? student?.[k] ?? ""]),
    );
    profile.subjects = chosen.filter(Boolean).join("、");
    const payload = { profile, quick_summary: d.get("quick_summary") };
    if (editProfile) {
      const foundation = { ...prior?.learning_foundation };
      for (const k of Object.keys(profileFields.data || {}))
        foundation[k] = d.get("foundation-" + k) || "";
      payload.subject_profiles = [
        {
          school_stage: stage,
          subject: profileScope,
          current_scores: d.get("profile-score") || "",
          notes: d.get("profile-notes") || "",
          learning_foundation: foundation,
        },
      ];
    }
    if (student) payload.expected_revision = student.revision;
    try {
      const saved = await request(
        "/students" + (student ? "/" + student.id : ""),
        student ? "PUT" : "POST",
        payload,
      );
      await onSaved(saved.id);
      return "档案已保存";
    } catch (e) {
      if (e.status === 409) K(await request("/students/" + student.id));
      throw e;
    }
  }
  return (
    <section>
      <h2>{student ? "编辑档案" : "新建档案"}</h2>
      <Form action={(d) => a.run(() => submit(d))}>
        {["name", "grade"].map((k) => (
          <Field key={k} label={fields[k]}>
            <input required name={k} defaultValue={student?.[k] || ""} />
          </Field>
        ))}
        <fieldset>
          <legend>授课科目</legend>
          {[...new Set([...subjects.map((s) => s.name), ...chosen])]
            .filter(Boolean)
            .map((s) => (
              <label key={s}>
                <input
                  type="checkbox"
                  checked={chosen.includes(s)}
                  onChange={(e) =>
                    C(
                      e.target.checked
                        ? [...chosen, s]
                        : chosen.filter((x) => x !== s),
                    )
                  }
                />
                {s}
              </label>
            ))}
        </fieldset>
        <Field label="学习情况速记">
          <textarea
            name="quick_summary"
            defaultValue={student?.quick_summary || ""}
          />
        </Field>
        <details>
          <summary>详细资料</summary>
          {Object.keys(fields)
            .slice(3)
            .map((k) => (
              <Field key={k} label={fields[k]}>
                <input name={k} defaultValue={student?.[k] || ""} />
              </Field>
            ))}
        </details>
        <details
          onToggle={(e) => {
            if (e.target === e.currentTarget) Ep(e.currentTarget.open);
          }}
        >
          <summary>分科成绩与基础</summary>
          <Choice
            label="分科学段"
            value={stage}
            onChange={St}
            items={["初中", "高中"].map((v) => [v, v])}
          />
          <Choice
            label="分科档案"
            value={profileScope}
            onChange={Ps}
            items={[...new Set([active, ...chosen])].map((v) => [v, v])}
          />
          <div key={stage + profileScope}>
            <Field label="本学科成绩">
              <input
                name="profile-score"
                defaultValue={prior?.current_scores}
              />
            </Field>
            {Object.entries(profileFields.data || {}).map(([k, l]) => (
              <Field key={k} label={l}>
                <input
                  name={"foundation-" + k}
                  defaultValue={prior?.learning_foundation[k]}
                />
              </Field>
            ))}
            <Field label="本学科教师备注">
              <input name="profile-notes" defaultValue={prior?.notes} />
            </Field>
          </div>
        </details>
        <button
          className="primary"
          disabled={
            a.busy || !chosen.length || (editProfile && !profileFields.data)
          }
        >
          保存档案
        </button>
      </Form>
      {a.notice}
      {conflict && (
        <aside>
          <h3>已保存的最新档案 · 版本 {conflict.revision}</h3>
          <p>
            {conflict.name} · {conflict.grade} · {conflict.subjects}
          </p>
          <p>{conflict.quick_summary}</p>
          <button onClick={() => onSaved(conflict.id)}>载入最新档案</button>
        </aside>
      )}
    </section>
  );
}
function Timeline({ id, subject, seq, refresh, initialSession, go }) {
  const notes = useData(
    "/students/" +
      id +
      "/lessons?" +
      query({ subject_id: subject, include_archived: true }),
    seq,
  );
  const sessions = useData(
    "/sessions?" + query({ student_id: id, subject_id: subject }),
    seq,
  );
  const subjectSuffix = subject ? "?" + query({ subject_id: subject }) : "";
  const ev = useData(
      "/students/" + id + "/learning" + subjectSuffix,
      seq,
    ),
    a = useAction();
  const [scored, Sc] = useState(""),
    [paper, Pa] = useState("");
  const papers = useData(
    subject === "english" && scored
      ? "/sessions/" +
          scored +
          "/score-sheet?" +
          query({ subject_id: subject, student_id: id })
      : null,
    seq,
  );
  const selected = papers.data?.find((p) => String(p.id) === paper);
  const titles = {
    planned: "已排课",
    prepared: "已备课",
    taught: "已授课",
    recorded: "已记录",
    reported: "已反馈",
  };
  return (
    <>
      <section>
        <h2>排课与课堂时间轴</h2>
        <Form
          action={(d, form) =>
            a.run(async () => {
              await request("/sessions", "POST", {
                student_ids: [id],
                subject_id: subject,
                session_date: d.get("date"),
                duration_minutes: +d.get("minutes"),
                note: d.get("note"),
              });
              form.reset();
              refresh();
              return "课次已安排";
            })
          }
        >
          <Field label="授课日期">
            <input required type="date" name="date" />
          </Field>
          <Field label="课时（分钟）">
            <input
              name="minutes"
              type="number"
              min="1"
              max="720"
              defaultValue="60"
            />
          </Field>
          <Field label="排课备注">
            <input name="note" />
          </Field>
          <button disabled={a.busy}>安排课次</button>
        </Form>
        <Load state={sessions} />
        {sessions.data?.map((s) => (
          <p key={s.id} ref={el=>{if(el && s.id===initialSession) el.scrollIntoView({block:"center"});}}>
            课次 #{s.id}　{s.session_date} · {titles[s.status] || s.status} ·{" "}
            {s.duration_minutes} 分钟　{s.note}{" "}
            {s.lesson_id && "关联课堂 #" + s.lesson_id}
            {["planned","prepared"].includes(s.status)&&<button disabled={a.busy} onClick={()=>a.run(async()=>{
              await request("/sessions/"+s.id+"/taught","POST",{subject_id:subject,expected_revision:s.revision});
              go("home",{student:id,session:s.id});
            })}>标为已上课</button>}
            {s.status==="taught"&&<button onClick={()=>go("home",{student:id,session:s.id})}>写课后速记</button>}
          </p>
        ))}
        {sessions.data?.map((s) => (
          <React.Fragment key={s.id}>
            <SessionPrep s={s} refresh={refresh} initialOpen={s.id===initialSession} />
            {subject === "english" &&
              ["planned", "prepared", "taught"].includes(s.status) && (
                <ClassSession s={s} student={id} refresh={refresh} />
              )}
          </React.Fragment>
        ))}
        <Load state={notes} />
        {notes.data?.map((l) => (
          <article key={l.id}>
            <strong>
              {l.lesson_date}　课堂 #{l.id} {l.archived ? "已作废" : ""}
            </strong>
            <p>
              {l.personal_body?.quick_note ||
                l.body?.quick_note ||
                l.body?.content}
            </p>
            {l.personal_body?.weaknesses && (
              <p>课堂观察　{l.personal_body.weaknesses}</p>
            )}
          </article>
        ))}
      </section>
      <section>
        <h2>有记录的薄弱点</h2>
        <Load state={ev} />
        {(Array.isArray(ev.data) ? ev.data : [])
          .filter((r) => r?.stats && (r.stats.evidence || r.stats.attempts))
          .map((r) => (
            <p key={r.module?.id || r.module_id}>
              {r.module?.name || r.module_id} · {r.stats.evidence || 0} 条证据 · 已记录作答{" "}
              {r.stats.correct || 0}/{r.stats.attempts || 0}
            </p>
          ))}
        {(notes.data || [])
          .filter((l) => !l.archived && l.personal_body?.weaknesses)
          .map((l) => (
            <p key={l.id}>
              {l.lesson_date}　{l.personal_body.weaknesses}
            </p>
          ))}
        {!ev.error &&
          ev.data !== undefined &&
          notes.data !== undefined &&
          !(notes.data || []).some(
            (l) => !l.archived && l.personal_body?.weaknesses,
          ) &&
          !(Array.isArray(ev.data) ? ev.data : []).some(
            (r) => r?.stats && (r.stats.evidence || r.stats.attempts),
          ) && (
            <p className="empty-state">
              当前学科暂无已记录的薄弱点与学情证据，可在下方展开「个人学习路线与学情明细」手动确认或随课堂记录累计。
            </p>
          )}
      </section>
      {subject === "english" && (
        <details className="panel">
          <summary>进阶 · 逐题手动作答 0/1</summary>
          <Choice
            label="关联课次"
            value={scored}
            items={[
              ["", "选择课次"],
              ...(sessions.data || []).map((s) => [
                s.id,
                s.session_date + " · #" + s.id,
              ]),
            ]}
            onChange={(s) => {
              Sc(s);
              Pa("");
            }}
          />
          {scored && (
            <>
              <Load state={papers} />
              <Choice
                label="登记过的卷号"
                value={paper}
                onChange={Pa}
                items={[
                  ["", "选择试卷"],
                  ...(papers.data || []).map((p) => [p.id, "P" + p.id]),
                ]}
              />
              {papers.data?.length === 0 && <p>该课次没有可录分的卷面。</p>}
            </>
          )}
          {selected && (
            <Form
              action={(d) =>
                a.run(async () => {
                  const scores = Object.fromEntries(d);
                  await request("/sessions/" + scored + "/scores", "POST", {
                    student_id: id,
                    subject_id: subject,
                    paper_id: +paper,
                    scores,
                    expected_revision: sessions.data.find((s) => s.id === +scored)
                      .revision,
                  });
                  refresh();
                  return "已保存作答证据";
                })
              }
            >
              {selected.numbers.map((n) => (
                <Field key={n} label={"第 " + n + " 题"}>
                  <select required name={n} defaultValue="">
                    <option value="">未录入</option>
                    <option value="0">0 · 错误</option>
                    <option value="1">1 · 正确</option>
                  </select>
                </Field>
              ))}
              <button disabled={a.busy}>保存逐题作答</button>
            </Form>
          )}
        </details>
      )}
      {a.notice}
    </>
  );
}
export function Students({ subject, subjects, initialStudent, initialSession, create, go }) {
  const [seq, R] = useState(0),
    [id, I] = useState(initialStudent || null),
    [keyword, Q] = useState(""),
    [allSubjects, setAllSubjects] = useState(false),
    [edit, E] = useState(!!create),
    a = useAction();
  useEscapeBack(edit || Boolean(id), () => edit ? E(false) : I(null));
  const rows = useData(
      "/students?" + query({ subject_id: allSubjects ? undefined : subject, keyword }),
      seq,
    ),
    record = useData(id ? "/students/" + id : null, seq);
  const members = useData(allSubjects && id ? "/students?subject_id="+subject : null, seq);
  const teachingId = !allSubjects || members.data?.some(s=>s.id===id) ? id : null;
  const refresh = () => R((x) => x + 1),
    active = subjects.find((s) => s.id === subject)?.name;
  return (
    <>
      <h1>学生档案</h1>
      <div className="split">
        <section>
          <button
            onClick={() => {
              I(null);
              E(true);
            }}
          >
            新建学生
          </button>
          <label><input type="checkbox" checked={allSubjects} onChange={e => { setAllSubjects(e.target.checked); I(null); E(false); }} />全部学科档案</label>
          <Field label="查找学生">
            <input
              type="search"
              value={keyword}
              onChange={(e) => Q(e.target.value)}
            />
          </Field>
          <Load state={rows} />
          <p>共 {rows.data?.length ?? "…"} 名学生</p>
          <div className="actions">
            {rows.data?.map((s) => (
              <button
                key={s.id}
                onClick={() => {
                  I(s.id);
                  E(false);
                }}
              >
                {s.name} · {s.grade}
              </button>
            ))}
          </div>
        </section>
        <div>
          <Intake done={refresh} active={active} />
          {id && <Load state={record} />}{" "}
          {edit && (!id || record.data) ? (
            <Editor
              key={(id || "new") + "-" + (record.data?.revision || 0)}
              student={record.data}
              subjects={subjects}
              active={active}
              onSaved={(i) => {
                I(i);
                E(false);
                refresh();
              }}
            />
          ) : record.data ? (
            <section>
              <h2>{record.data.name}</h2>
              <p>
                {record.data.grade} · {record.data.subjects}
              </p>
              <p>{record.data.quick_summary}</p>
              <button onClick={() => E(true)}>编辑档案</button>
              <details>
                <summary>删除空白档案</summary>
                <Form
                  action={(d) =>
                    a.run(async () => {
                      if (
                        !confirm(
                          "确认永久删除 " + record.data.name + " 的档案？",
                        )
                      )
                        return;
                      await request("/students/" + id + "/delete", "POST", {
                        confirmed_name: d.get("confirmName"),
                        expected_revision: record.data.revision,
                      });
                      I(null);
                      refresh();
                    })
                  }
                >
                  <Field label="再次输入待删除学生姓名">
                    <input name="confirmName" required />
                  </Field>
                  <button disabled={a.busy}>永久删除档案</button>
                </Form>
                {a.notice}
              </details>
            </section>
          ) : (
            !edit && <p>选择学生查看档案和课堂时间轴。</p>
          )}
          {teachingId && (
            <Timeline initialSession={initialSession} go={go}
              key={id + ":" + subject}
              id={id}
              subject={subject}
              seq={seq}
              refresh={refresh}
            />
          )}{" "}
          {teachingId && <Reviews key={"review" + id + ":" + subject} id={id} subject={subject} />}{" "}
          {teachingId && <Route key={"route" + id + ":" + subject} id={id} subject={subject} />}{" "}
          {teachingId && <StageReports key={"report" + id + ":" + subject} id={id} subject={subject} />}{" "}
          {teachingId && <Exams key={"exam" + id + subject} id={id} subject={subject} />}
        </div>
      </div>
    </>
  );
}
