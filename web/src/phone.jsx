import React, { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";

import {Modal} from "./design";
import phoneStyles from "./phone.css";
const style=document.createElement("style");
style.textContent=phoneStyles;
document.head.appendChild(style);
const fresh = () =>
  Array.from(crypto.getRandomValues(new Uint8Array(16)), (n) =>
    n.toString(16).padStart(2, "0"),
  ).join("");
function Phone() {
  const token = useRef(""),
    key = useRef(fresh()),
    field = useRef(null),
    backing = useRef(false),
    lock = useRef(false);
  const [dir, D] = useState(null),
    [subject, S] = useState(""),
    [student, U] = useState(""),
    [raw, N] = useState(""),
    [text, F] = useState(""),
    [msg, M] = useState(""),
    [busy, B] = useState(false),
    [sheet, setSheet]=useState(false);
  const people = dir?.find((s) => s.id === subject)?.students || [];
  useEffect(() => {
    if (history.state?.tutorosPhone === "note") history.replaceState(null, "", location.pathname);
    function syncView() {
      backing.current = false;
      setSheet(history.state?.tutorosPhone === "note");
    }
    window.addEventListener("popstate", syncView);
    return () => window.removeEventListener("popstate", syncView);
  }, []);
  function openSheet() {
    if (history.state?.tutorosPhone !== "note") {
      history.pushState({tutorosPhone:"note"}, "", "#note");
    }
    setSheet(true);
  }
  function closeSheet() {
    if (backing.current) return;
    if (history.state?.tutorosPhone === "note") {
      backing.current = true;
      history.back();
    } else setSheet(false);
  }
  async function api(path, body) {
    const r = await fetch(path, {
      method: body ? "POST" : "GET",
      headers: {
        "Content-Type": "application/json",
        Authorization: "Bearer " + token.current,
      },
      body: body ? JSON.stringify(body) : undefined,
    });
    const data = await r.json();
    if (!r.ok) {
      if (r.status === 401 && token.current) {
        token.current = "";
        D(null);
        F("");
        closeSheet();
      }
      throw Error(
        typeof data.detail === "string" ? data.detail : "请核对填写内容。",
      );
    }
    return data;
  }
  async function run(fn) {
    if (lock.current) return;
    lock.current = true;
    B(true);
    M("");
    try {
      await fn();
    } catch (e) {
      M(e.message);
    } finally {
      lock.current = false;
      B(false);
    }
  }
  function reset() {
    key.current = fresh();
    F("");
  }
  return (
    <main className="phone"><strong className="phone-brand">TutorOS</strong>
      <h1>课堂速记</h1>
      {!dir ? (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            const pin = e.currentTarget.pin.value;
            run(async () => {
              token.current = (await api("/login", { pin })).token;
              const rows = await api("/directory");
              D(rows);openSheet();
              S(rows[0]?.id || "");
              U("");
            });
          }}
        >
          <label>
            电脑显示的 PIN{" "}
            <input
              name="pin"
              inputMode="numeric"
              pattern="[0-9]{4}"
              maxLength="4"
              required
              autoComplete="off"
            />
          </label>
          <button disabled={busy}>连接</button>
        </form>
      ) : <>
        <button disabled={busy} onClick={openSheet}>写课堂速记</button>
        {sheet && <Modal sheet label="填写课堂速记" onClose={closeSheet} dismissible={!busy}>
          <div className="note-heading"><button type="button" onClick={closeSheet} disabled={busy}>‹ 返回</button><h2>写课堂速记</h2></div>
          <form
          onSubmit={(e) => {
            e.preventDefault();
            run(async () => {
              const r = await api("/notes", {
                subject_id: subject,
                student_id: +(student || people[0]?.id),
                raw,
                request_token: key.current,
              });
              F(r.text);closeSheet();
              M(r.warning || "速记已保存。");
            });
          }}
        >
          <label>
            学科{" "}
            <select
              value={subject}
              onChange={(e) => {
                S(e.target.value);
                U("");
                N("");
                reset();
              }}
            >
              {dir.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name}
                </option>
              ))}
            </select>
          </label>
          <label>
            学生{" "}
            <select
              required
              value={student || people[0]?.id || ""}
              onChange={(e) => {
                U(e.target.value);
                N("");
                reset();
              }}
            >
              {people.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name}
                </option>
              ))}
            </select>
          </label>
          <label>
            课堂原话
            <textarea
              required
              rows="4"
              value={raw}
              onChange={(e) => {
                N(e.target.value);
                reset();
              }}
            />
          </label>
          <button disabled={busy || !people.length}>保存速记</button>
        </form></Modal>}
      </>}
      <p role="status" id="status">
        {busy ? "正在处理…" : msg}
      </p>
      {text && (
        <section>
          <label>
            家长反馈
            <textarea rows="5" value={text} readOnly ref={field} />
          </label>
          <button
            onClick={() =>
              run(async () => {
                field.current.select();
                try {
                  if (navigator.clipboard)
                    await navigator.clipboard.writeText(text);
                  else if (!document.execCommand("copy")) throw Error();
                  M("已复制。");
                } catch {
                  M("已选中反馈，长按文字即可复制。");
                }
              })
            }
          >
            复制反馈
          </button>
        </section>
      )}
    </main>
  );
}
createRoot(document.getElementById("root")).render(<Phone />);
