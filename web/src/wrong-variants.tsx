import React, { useEffect, useState } from "react";
import { downloadBlob } from "./download";

type StudentItem = { id: number; name: string };
type ExamReviewItem = {
  id: number;
  title: string;
  exam_date: string;
  facts?: { wrong?: (number | string)[]; points?: string[] };
};

export function WrongVariantsPanel({
  subject,
  students,
  student,
  onSelectStudent,
}: {
  subject: string;
  students: StudentItem[];
  student: string;
  onSelectStudent: (id: string) => void;
}) {
  const [reviews, setReviews] = useState<ExamReviewItem[]>([]);
  const [reviewId, setReviewId] = useState("");
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!student) {
      setReviews([]);
      setReviewId("");
      setError("");
      return;
    }
    let active = true;
    setLoading(true);
    setError("");
    fetch(
      "/api/v1/students/" +
        encodeURIComponent(student) +
        "/exam-reviews?subject_id=" +
        encodeURIComponent(subject),
      { cache: "no-store" },
    )
      .then(async (res) => {
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw Error(typeof data.detail === "string" ? data.detail : "读取考试复盘失败");
        return data;
      })
      .then((data) => {
        if (!active) return;
        const list = (data?.reviews || []).filter((r: ExamReviewItem) => (r.facts?.wrong?.length || 0) > 0);
        setReviews(list);
        setReviewId(list[0] ? String(list[0].id) : "");
      })
      .catch((err) => {
        if (active) setError(err instanceof Error ? err.message : "读取考试复盘失败");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [student, subject]);

  const currentReview = reviews.find((r) => String(r.id) === reviewId) || reviews[0];

  async function generateVariants() {
    if (!student || !currentReview || busy) return;
    setBusy(true);
    setError("");
    try {
      const response = await fetch(
        "/api/v1/students/" +
          encodeURIComponent(student) +
          "/exam-reviews/" +
          encodeURIComponent(String(currentReview.id)) +
          "/variants?subject_id=" +
          encodeURIComponent(subject),
        { method: "POST" },
      );
      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw Error(typeof data.detail === "string" ? data.detail : "生成变式练习失败，请先核对错题与对应考点。");
      }
      const blob = await response.blob();
      await downloadBlob(blob, (currentReview.title || "考试") + "变式练习.docx");
      window.dispatchEvent(new CustomEvent("tutoros-toast", { detail: { text: "已导出错题变式练习" } }));
    } catch (err) {
      const msg = err instanceof Error ? err.message : "生成变式练习失败";
      setError(msg);
      window.dispatchEvent(new CustomEvent("tutoros-toast", { detail: { text: msg, error: true } }));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel pe-variants" aria-label="错题变式练习">
      <div className="pe-variants-head">
        <div>
          <h2>错题变式练习</h2>
          <p className="muted">依据学生考试复盘中的已登记错题与考点，一键生成同类巩固变式卷。</p>
        </div>
        <button
          type="button"
          className="primary"
          disabled={busy || loading || !student || !currentReview}
          onClick={() => void generateVariants()}
        >
          {busy ? "正在生成…" : "生成错题变式练习"}
        </button>
      </div>
      <div className="pe-variants-controls">
        <label className="field">
          <span>选择学生</span>
          <select value={student} onChange={(e) => onSelectStudent(e.target.value)} disabled={busy}>
            <option value="">请选择学生</option>
            {students.map((s) => (
              <option key={s.id} value={String(s.id)}>
                {s.name}
              </option>
            ))}
          </select>
        </label>
        {student && reviews.length > 0 && (
          <label className="field">
            <span>选择考试复盘（含已登记错题）</span>
            <select value={currentReview ? String(currentReview.id) : ""} onChange={(e) => setReviewId(e.target.value)} disabled={busy}>
              {reviews.map((r) => (
                <option key={r.id} value={String(r.id)}>
                  {r.title}（{r.exam_date} · {r.facts?.wrong?.length || 0} 道错题）
                </option>
              ))}
            </select>
          </label>
        )}
      </div>
      {student && !loading && !error && reviews.length === 0 && (
        <p className="muted">该生当前学科暂无已登记错题的考试复盘，可先前往「学生档案 → 考试复盘与错题变式」登记错题。</p>
      )}
      {error && <p role="alert">{error}</p>}
    </section>
  );
}
