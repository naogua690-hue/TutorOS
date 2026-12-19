import React, { useState } from "react";
import { Choice, downloadBlob, useAction } from "./shared";

const modes = [
  ["student_exam", "学生卷"],
  ["teacher_solution", "教师解析版"],
  ["error_notebook", "错题本"],
];

async function check(response) {
  if (response.ok) return response;
  const data = await response.json().catch(() => ({}));
  throw new Error(data.message || (typeof data.detail === "string" && data.detail)
    || `导出失败（HTTP ${response.status}）`);
}

export function TypstExport({ paperId, loadWord, ast, loadAST, title, disabled, notebookOnly = false, subject }) {
  const action = useAction();
  const [mode, setMode] = useState(notebookOnly ? "error_notebook" : "student_exam");
  const [paper, setPaper] = useState("a4");
  const [columns, setColumns] = useState("1");
  const [orientation, setOrientation] = useState("auto");
  const [binding, setBinding] = useState(false);
  const [receipt, setReceipt] = useState("");

  async function download() {
    setReceipt("");
    const profile = { mode, paper, columns: Number(columns),
      flipped: orientation === "auto" ? paper !== "a4" && columns === "2" : orientation === "landscape",
      show_binding_line: mode === "student_exam" && binding };
    let response;
    if (loadWord) {
      const body = await loadWord(mode === "student_exam" ? "student" : "teacher");
      const params = new URLSearchParams({ title, profile: JSON.stringify(profile) });
      response = await check(await fetch("/api/v3/export/word-pdf?" + params, { method: "POST", body }));
    } else {
      const astUrl = `/api/v3/exam-engine/${paperId}/ast` + (subject ? `?${new URLSearchParams({ subject_id: subject })}` : "");
      const astInit = subject ? { headers: { "X-TutorOS-Subject": subject } } : undefined;
      const document = paperId ? await (await check(await fetch(astUrl, astInit))).json() : loadAST ? await loadAST() : ast;
      response = await check(await fetch("/api/v3/export/" + (paperId ? "exam-pdf" : "pdf"), {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ast: document, profile }),
      }));
    }
    const encoded = response.headers.get("Content-Disposition")?.match(/filename\*=UTF-8''([^;]+)/i);
    if (!encoded) throw new Error("下载响应缺少文件名");
    const name = decodeURIComponent(encoded[1]);
    await downloadBlob(await response.blob(), name);
    setReceipt(`${name} · 排版耗时 ${response.headers.get("X-Typst-Compile-Ms")} 毫秒`);
  }

  return <details className="typst-export"><summary>导出排版 PDF</summary>
    <fieldset disabled={action.busy || disabled}><legend>PDF 排版</legend>
      <div className="actions">
        <Choice label="版本" value={mode} onChange={setMode} disabled={notebookOnly} items={modes} />
        <Choice label="纸张" value={paper} onChange={setPaper} items={[["a4","A4"],["b4","B4"],["a3","A3"]]} />
        <Choice label="分栏" value={columns} onChange={setColumns} items={[["1","单栏"],["2","双栏"]]} />
        <Choice label="方向" value={orientation} onChange={setOrientation} items={[["auto","自动"],["portrait","纵向"],["landscape","横向"]]} />
        {mode === "student_exam" && <label><input type="checkbox" checked={binding}
          onChange={event => setBinding(event.target.checked)} />密封线</label>}
        <button type="button" onClick={() => action.run(download)}>下载 PDF</button>
      </div>
    </fieldset>
    {action.notice}
    {receipt && <p role="status" style={{ overflowWrap: "anywhere" }}>{receipt}</p>}
  </details>;
}

export function OutlinePDF({subject,sid,topic,notes}) {
  return <TypstExport ast={{document_id:"outline-"+sid, header:{title:topic?.trim() || "本课讲义", subject},
    sections:[{number:"",title:"",children:notes.split(/\r?\n/).map(text=>({type:"paragraph",inlines:[{type:"text",text}]}))}]}} />;
}
