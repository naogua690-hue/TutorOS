import React, { useState, useEffect, useRef } from "react";
import {
  base,
  request,
  query,
  useAction,
  useData,
  Form,
  Field,
  Choice,
  Load,
} from "./shared";

import {Info,Counter,Modal,spotlight} from "./design";

export function Pair({open}) {
  const [seq, R] = useState(0),
    m = useData("/system/mobile", seq),
    a = useAction(),
    [address, A] = useState("");
  const panel=useRef(null), requested=useRef(false);
  useEffect(()=>{
    if(!open || !m.data || requested.current) return;
    requested.current=true;
    panel.current?.scrollIntoView({block:"center"});
    if(!m.data.enabled && m.data.addresses.length===1)
      a.run(async()=>{
        await request("/system/mobile","POST",{address:m.data.addresses[0]});
        R(n=>n+1);
      });
  },[open,m.data]);
  return (
    <details className="panel" ref={panel} open={open}>
      <summary>手机扫码速记</summary>
      <Load state={m} />
      {m.data && (
        <>
          <Choice disabled={a.busy}
            label="本机网络地址"
            value={address || m.data.addresses[0] || ""}
            items={m.data.addresses.map((ip) => [ip, ip])}
            onChange={A}
          />
          <button
            disabled={a.busy}
            onClick={() =>
              a.run(async () => {
                await request(
                  "/system/mobile",
                  m.data.enabled ? "DELETE" : "POST",
                  m.data.enabled
                    ? undefined
                    : { address: address || m.data.addresses[0] || null },
                );
                R(seq + 1);
              })
            }
          >
            {m.data.enabled ? "关闭手机连入" : "开启手机连入"}
          </button>
          {m.data.enabled && (
            <div id="pair">
              <p>
                {m.data.url}　PIN {m.data.pin}
              </p>
              <img
                width="174"
                src={base + "/system/mobile/qr"}
                alt="手机速记二维码"
              />
              <p>用同一 Wi-Fi 的手机扫码，输入四位临时 PIN。</p>
            </div>
          )}
        </>
      )}
      {a.notice}
    </details>
  );
}
export function Workbench({ subject, go, pairOpen, initialStudent, initialSession }) {
  const [seq, R] = useState(0),
    refresh = () => R((r) => r + 1),
    [student, U] = useState(initialStudent||""),
    [mode, M] = useState("lesson"),
    [text, F] = useState(""),
    [note, N] = useState(""),
    [session, J] = useState(""),
    a = useAction();
  const token = useRef(crypto.randomUUID()),
    people = useData("/students?subject_id=" + subject, seq),
    samples = useData("/feedback/samples?subject_id=" + subject, seq);
  const [clock, C] = useState(0);
  useEffect(() => {
    const t = setInterval(() => C((n) => n + 1), 12000);
    return () => clearInterval(t);
  }, []);
  const feed = useData("/classroom/lessons?subject_id=" + subject, seq + clock);
  const schedules = useData(
    student
      ? "/sessions?" + query({ student_id: student, subject_id: subject })
      : null,
    seq,
  );
  const all=useData("/sessions?"+query({subject_id:subject}),seq);
  const [target,setTarget]=useState(initialSession);
  const taught=(schedules.data||[]).filter(s=>s.status==="taught");
  const noteSession=target||(taught.length===1?taught[0].id:null);
  const recorded = (schedules.data || []).filter(
    (s) => s.lesson_id && !s.lesson_archived,
  );
  function resetPerson(s) {
    setTarget(null);U(s);
    F("");
    J("");
    N("");
    token.current = crypto.randomUUID();
  }
  const [sheet,setSheet]=useState(false);
  const noteForm=<div>
        <h2>一句话速记 <Info label="一句话速记">保存后可在课堂流回看，生成的家长反馈可在右栏编辑。</Info></h2>
        <Load state={people} />
        <Choice disabled={a.busy}
          label="选择学生"
          value={student}
          items={[
            ["", "请选择学生"],
            ...(people.data || []).map((s) => [s.id, s.name]),
          ]}
          onChange={resetPerson}
        />
        {people.data?.length === 0 && (
          <button onClick={() => go("students")}>建立学生档案</button>
        )}
        {student && taught.length>1 && <Choice label="速记课次" value={target||""} items={[["","选择已上课课次"],...taught.map(s=>[s.id,s.session_date+" · #"+s.id])]} onChange={s=>setTarget(Number(s))}/>}
        {student && noteSession?<><Field label="课堂原话">
          <textarea disabled={a.busy}
            value={note}
            onChange={(e) => {
              N(e.target.value);
              token.current = crypto.randomUUID();
            }}
            placeholder="记下今天看到的一件具体事情"
          />
        </Field>
        <button
          className="primary"
          disabled={!student || !note.trim() || a.busy}
          onClick={() =>
            a.run(async () => {
              const r = await request("/feedback/notes", "POST", {
                subject_id: subject,
                student_id: +student,
                raw: note, session_id:noteSession,
                request_token: token.current,
              });
              setTarget(null);N("");setSheet(false);
              token.current = crypto.randomUUID();
              F(r.report.final || r.report.draft || "");
              J(r.report.session_id || "");
              refresh();
              return r.warning ? {text:r.warning,kind:"warning"} : "课堂速记已保存";
            })
          }
        >
          保存速记
        </button></>:<p>{!student?"请选择学生后填写速记。":taught.length?"请选择本次速记的课次。":"请在课次中确认已上课后填写速记。"}</p>}
      </div>;
  if(people.data?.length===0) return <>
    <h1>教师工作台</h1>
    <div className="actions">
      <button className="primary" onClick={()=>go("engine",{quick:true})}>极速出题 / 备课</button>
      <button onClick={()=>go("students",{create:true})}>建第一位学生</button>
    </div>
  </>;
  return <>
    <div className="page-title"><h1>教师工作台</h1><time>{new Intl.DateTimeFormat("zh-CN",{month:"long",day:"numeric",weekday:"long"}).format(new Date())}</time></div>
    <div className="actions"><button className="primary" onClick={()=>go("engine",{quick:true})}>极速出题 / 备课</button></div>
    <section><h2>下一步</h2>{all.data && !all.data.some(s=>["planned","prepared","taught"].includes(s.status)) && <button onClick={()=>go("students")}>今日待办已清空 · 安排下一课</button>}{all.data?.filter(s=>["planned","prepared","taught"].includes(s.status)).map(s=><button key={s.id} onClick={()=>go(s.status==="taught"?"home":"students",{student:s.student_ids[0],session:s.id})}>
      {{planned:"待备课",prepared:"待授课",taught:"课后速记"}[s.status]} · {s.session_date} · 课次 #{s.id}</button>)}</section>
    {target&&<p>课后速记 · 课次 #{target}</p>}
    <div className="overview">
      <div><small>本学科学生</small><b><Counter value={people.data?.length}/><em>人</em></b></div>
      <div><small>课堂流记录</small><b><Counter value={feed.data?.length}/><em>条</em></b></div>
      <div><small>反馈范本</small><b><Counter value={samples.data?.length}/><em>份</em></b></div>
    </div>
    <div className="work-pair split" onPointerMove={e=>{const card=e.target.closest("section");if(card)spotlight({pointerType:e.pointerType,currentTarget:card,clientX:e.clientX,clientY:e.clientY});}}>
      <section className="note-card"><div className="desktop-note">{sheet?null:noteForm}</div>
        <div className="mobile-note"><h2>一句话速记</h2><button className="primary" onClick={()=>setSheet(true)}>写课堂速记</button></div>
      </section>
      {sheet && <Modal label="课堂速记" sheet onClose={()=>setSheet(false)}>{noteForm}</Modal>}
      <section>
        <h2>家长反馈 <Info label="家长反馈">可直接修改微信文案，再复制给家长。编辑框中的修改仅用于本次复制。</Info></h2>
        <Choice disabled={a.busy}
          label="反馈模式"
          value={mode}
          items={[
            ["lesson", "单次课堂"],
            ["stage", "阶段反馈"],
          ]}
          onChange={(x) => {
            M(x);
            F("");
          }}
        />
        {mode==="lesson" && recorded.length<=1 && <p>{!student?"请先选择学生。":recorded.length?("关联课堂 · "+recorded[0].session_date):"暂无已关联课堂。"}</p>}
        {mode === "lesson" && recorded.length>1 && (
          <Choice disabled={a.busy}
            label="关联课堂"
            value={session || recorded[0]?.id || ""}
            items={
              recorded.length
                ? recorded.map((s) => [s.id, s.session_date + " · #" + s.id])
                : [["", "先保存课堂速记"]]
            }
            onChange={(x) => {
              J(x);
              F("");
            }}
          />
        )}
        <Field label="微信文案">
          <textarea disabled={a.busy} value={text} onChange={(e) => F(e.target.value)} />
        </Field>
        <div className="actions">
          <button
            disabled={
              a.busy ||
              !student ||
              (mode === "lesson" && !recorded.length && !session)
            }
            onClick={() =>
              a.run(async () => {
                const r = await request("/feedback/generate", "POST", {
                  subject_id: subject,
                  student_id: +student,
                  mode,
                  draft: text,
                  session_id:
                    mode === "lesson" ? +(session || recorded[0]?.id) : null,
                });
                F(r.text);
              })
            }
          >
            生成{mode === "stage" ? "阶段" : "单次"}反馈
          </button>
          <button
            disabled={a.busy || !text}
            onClick={() =>
              a.run(async () => {
                await navigator.clipboard.writeText(text);
                return "微信文案已复制";
              })
            }
          >
            复制微信文案
          </button>
        </div>
        <details>
          <summary>个人风格范本</summary>
          <Form
            action={(d, form) =>
              a.run(async () => {
                await request("/feedback/samples", "POST", {
                  subject_id: subject,
                  text: d.get("sample"),
                  extra_names: d.get("names"),
                  kind: mode,
                });
                form.reset();
                refresh();
                return "范本已脱敏保存";
              })
            }
          >
            <Field label="范本原文">
              <textarea name="sample" required />
            </Field>
            <Field label="额外昵称">
              <input name="names" />
            </Field>
            <button disabled={a.busy}>保存本模式范本</button>
          </Form>
          <Load state={samples} />
          {samples.data
            ?.filter((s) => (s.kind || "lesson") === mode)
            .map((s) => (
              <p key={s.id}>
                {s.text}{" "}
                <button
                  disabled={a.busy}
                  onClick={() =>
                    a.run(async () => {
                      await request(
                        "/feedback/samples/" + s.id + "?subject_id=" + subject,
                        "DELETE",
                      );
                      refresh();
                    })
                  }
                >
                  删除范本
                </button>
              </p>
            ))}
        </details>
      </section>
      </div>
      {a.notice}
      <Pair open={pairOpen} />
      <section>
        <h2>本学科课堂流</h2>
        <Load state={feed} />
        {feed.data?.length === 0 && <p>还没有课堂记录。</p>}
        {feed.data?.map((l) => (
          <article key={l.id}>
            <strong>
              {l.lesson_date}　{l.archived ? "已作废" : "课堂记录"} #{l.id}
            </strong>
            <p>{l.body?.quick_note || l.body?.content}</p>
            <button
              disabled={a.busy}
              onClick={() =>
                a.run(async () => {
                  await request("/lessons/" + l.id + "/archived", "PUT", {
                    expected_revision: l.revision,
                    archived: !l.archived,
                  });
                  refresh();
                })
              }
            >
              {l.archived ? "恢复记录" : "作废记录"}
            </button>
          </article>
        ))}
      </section>
    </>;
}
