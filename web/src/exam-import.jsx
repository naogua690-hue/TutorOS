import React, { useState } from "react";
import {usePreview,request} from "./shared";
import { TypstExport } from "./typst-export";

const base = "/api/v3/exam-engine";

export function ExamImport({ subject }) {
  const preview=usePreview();
  const input=React.useRef(null);
  const [file, setFile] = useState(null);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");
  const [useModel, setUseModel] = useState(false);
  const subjectParams = subject ? { subject_id: subject } : {};
  const subjectHeaders = subject ? { "X-TutorOS-Subject": subject } : undefined;

  async function submit(event, retry=false) {
    event.preventDefault();
    if (!file || busy) return;
    setBusy(true);
    setError("");
    if(!retry)setResult(null);
    try {
      const params = new URLSearchParams({ filename: file.name, use_model: String(useModel), ...subjectParams });
      const path=base+"/import?"+params;
      const data=useModel
        ? await preview.run(path, file, subjectHeaders)
        : await request(path, "POST", file, false, subjectHeaders ? { headers: subjectHeaders } : {});
      if (data.status === "unavailable") setError(data.detail || "导入失败");
      setResult({...data,useModel});
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  return <details><summary>导入 Word 或 PDF 试卷</summary>
    <form onSubmit={submit}>
      <div className="actions">
        <input ref={input} type="file" hidden accept=".docx,.pdf" aria-label="试卷文件" disabled={busy}
          onChange={e => { setFile(e.target.files[0]); setResult(null); setError(""); setUseModel(false); }} />
        <button type="button" className="pi-upload-btn" disabled={busy} onClick={()=>input.current?.click()}>选择 Word / PDF</button>
        <span role="status" style={{minWidth:0,overflowWrap:"anywhere"}}>{file?.name}</span>
      </div>
      {file?.name.toLowerCase().endsWith(".pdf") && <label>
        <input type="checkbox" checked={useModel} disabled={busy}
          onChange={e => setUseModel(e.target.checked)} />将提取的试卷内容发送给已配置的模型整理题目</label>}
      <button disabled={!file || busy}>{busy ? "正在导入…" : "导入试卷"}</button>
    </form>{preview.button}
    {error && <p role="alert">{error}</p>}
    {result?.failed_pages?.length > 0 && <p>
      第 {result.failed_pages.join("、")} 页待识别。
      {useModel===result.useModel && <button type="button" disabled={busy} onClick={e=>submit(e,true)}>仅重试失败页</button>}
    </p>}
    {result?.paper_id && <div aria-live="polite">
      <p>已识别 {result.questions} 道主问题{result.warnings.length ? "，有 "+result.warnings.length+" 处需要核对" : ""}。</p>
      <div className="actions">{[["student","下载学生卷"],["teacher","下载教师卷"]].filter(([mode]) => result.questions > 0 || mode === "teacher").map(([mode,label]) =>
        <a key={mode} href={base+"/"+result.paper_id+"/render?"+new URLSearchParams({mode,...subjectParams})} download>{label} (DOCX)</a>)}
        <TypstExport key={result.paper_id} paperId={result.paper_id} subject={subject} />
      </div>
      {result.warnings.length > 0 && <details><summary>查看解析提示</summary>
        <ul>{result.warnings.map((w,i) => <li key={i}>{w.location} {w.message}</li>)}</ul></details>}
    </div>}
  </details>;
}
