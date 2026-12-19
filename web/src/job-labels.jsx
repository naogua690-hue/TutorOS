import React from "react";
export function statusLabel(value) {
  return ({pending:"待处理",incomplete:"待补全",confirmed:"已确认",queued:"排队中",running:"处理中",done:"已完成",failed:"失败",cancelled:"已取消",interrupted:"已中断",drafting:"起草中",blind_reviewing:"审题中"})[value] || "处理中";
}
export function jobMessage(error,progress) {
  const message=error||progress||"";
  return /[\u3400-\u9fff]/.test(message)?message:(error?"处理失败，请查看详情":"");
}
export function LedgerRow({row:r,index}) {
  const purpose=({free_exam:"组卷",free_slot_swap:"换题",kb_card_draft:"起草讲解卡",lesson_outline:"起草课堂提纲",book_catalog:"起草目录",module_memory:"提炼双面卡"})[r.purpose] || "教学内容处理";
  const outcome=({failed:"失败",stop:"完成",received:"已返回",length:"达到输出上限"})[r.outcome] || "已记录";
  return <div><p>{index+1}. {purpose} · {outcome} · 输入 {r.prompt_tokens??"—"} / 输出 {r.completion_tokens??"—"}</p>
    <details><summary>调用详情</summary><span>{purpose} · {r.model} · {outcome}</span></details></div>;
}
