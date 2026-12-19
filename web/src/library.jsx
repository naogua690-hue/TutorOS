import {PackSlices} from "./pack-slices";
import {RuleButton} from "./subject-rules";
import React, { useEffect, useState } from "react";
import {
  base,
  request,
  query,
  useData,
  useAction,
  Form,
  Field,
  Tree,
  Load,
} from "./shared";

import {Directory,Methods,AddPoint,PackSettings} from "./library-directory";
import { BankTools, QuestionEditor } from "./bank";
import {changeView, Counter} from "./design";
import {Formula} from "./formula";
import { Knowledge, Diagram } from "./knowledge";

export function Library({ subject, cart, add, go, unit, subjectName }) {
  const [selection,select]=useState(unit?{mode:"book",version:unit.v,book:unit.book,chapter:unit.c}:{mode:"module"}), [imagesOnly,I]=useState(false),
    [tab, T] = useState("questions"),
    [inboxMounted, setInboxMounted] = useState(false),
    [q, Q] = useState(""),
    [source, F] = useState(""),
    [arch, A] = useState(false),
    [page, N] = useState(0),
    [seq, R] = useState(0),
    a = useAction();
  const root = "/library/" + subject,
    size = 100;
  const point=selection.point||"", mods=useData(root+"/modules",seq), tree=useData(root+"/tree",seq);
  const pack=useData(root+"/pack-settings",seq);
  const chapters=tree.data?.[selection.version||0]?.books?.[selection.book] || [];
  const selectedChapters=selection.chapter!==undefined && selection.chapter!=="" ? chapters.slice(+selection.chapter,+selection.chapter+1) : chapters;
  const entries=Object.assign({},...selectedChapters.map(c=>c.points));
  const candidates=Object.keys(entries);
  const selectedUnit = selection.chapter !== undefined && selection.chapter !== "" ? selectedChapters[0] : null;
  const module=mods.data?.find(m=>m.id===selection.module || (point && m.points.some(p=>p.id===point))) ||
    (selectedUnit && mods.data?.find(m=>m.points.some(p=>Object.hasOwn(selectedUnit.points,p.id))));
  const prepUnit = selectedUnit ? {title:selectedUnit.title,book:selection.book,version:tree.data[selection.version||0].title} :
    module ? {title:module.name,module:module.id} : null;
  const tabs = [
    ["questions", "真题与母题库"], ["cards", "讲解卡与记忆卡"],
    ...(pack.data ? [["constitution", "学科宪法与模板"]] : []),
    ["methods", "教学方法卡"], ["inbox", "资料收件箱与批量建库"],
  ];
  const points=(selection.mode==="book"?candidates:module?[module.id,...module.points.map(p=>p.id)]:[]).join(",");
  const writePoint=point||module?.id||(candidates.length===1?candidates[0]:"");
  const needsPoint=!!selection.book && !writePoint;
  const state = useData(
    ["cards","questions"].includes(tab)?root +
      "/" +
      tab +
      "?" +
      query({
        point,points,images_only:imagesOnly,
        keyword: q,
        source_kind: source,
        include_archived: arch,
        limit: size,
        offset: page * size,
      }):null,
    seq,
  );
  const count = useData(
    tab === "questions"
      ? root +
          "/count?" +
          query({
            point,points,images_only:imagesOnly,
            keyword: q,
            source_kind: source,
            include_archived: arch,
          })
      : null,
    seq,
  );
  useEffect(() => { if (tab === "inbox") setInboxMounted(true); }, [tab]);
  const rows = state.data || [];
  return (
    <>
      {pack.data && <PackSlices subject={subject}/>}
      <div className="rule-title"><h1>学科知识库</h1><RuleButton subject={subject}/></div>
      <div className="split library-layout">
        <section>
          <h2>学科包目录</h2>
          <Directory subject={subject} refresh={()=>R(n=>n+1)} modules={mods} tree={tree} selection={selection} select={s=>{select(s);N(0);}}/><AddPoint subject={subject} onSaved={()=>R(seq+1)}/>
        </section>
        <section>
          <div className="tabs" role="tablist">
            {tabs.map(([id, name]) => (
              <button
                key={id}
                role="tab"
                aria-selected={tab === id}
                onClick={() => {
                  changeView(()=>{ T(id); N(0); }, tabs.findIndex(([key])=>key===id)-tabs.findIndex(([key])=>key===tab));
                }}
              >
                {name}
              </button>
            ))}
          </div>
          {prepUnit && <div className="actions">
            <button onClick={()=>go("engine",{quick:true,prepUnit})}>用本单元一键出题</button>
          </div>}
          {tab==="constitution"&&<PackSettings key={pack.data?.reference?.join(":")} root={root} state={pack} refresh={()=>R(n=>n+1)}/>}
          {tab==="methods"&&<Methods root={root}/>}
          {inboxMounted&&<div hidden={tab!=="inbox"} style={tab==="inbox"?undefined:{display:"none"}}><BankTools subject={subject} subjectName={subjectName} refresh={()=>R(seq+1)}/></div>}
          {writePoint&&["cards","questions"].includes(tab)&&<p>当前归属 · {entries[writePoint]||module?.points.find(p=>p.id===writePoint)?.name||module?.name||writePoint}</p>}
          {tab==="cards"&&<Knowledge key={module?.id} subject={subject} module={module} onSaved={()=>R(n=>n+1)}/>}
          {["questions","cards"].includes(tab)&&<><Field label="检索">
            <input
              type="search"
              value={q}
              onChange={(e) => {
                Q(e.target.value);
                N(0);
              }}
            />
          </Field>
          {tab === "questions" && (
            <>
              <Field label="题目来源">
                <select
                  value={source}
                  onChange={(e) => {
                    F(e.target.value);
                    N(0);
                  }}
                >
                  <option value="">全部来源</option>
                  <option value="real">原库真题</option>
                  <option value="teacher">教师母题</option>
                  <option value="workbook">练习册</option>
                  <option value="ai_original">AI 题</option>
                </select>
              </Field>
              <div className="actions">
                <label>
                  <input
                    type="checkbox"
                    checked={source === "real"}
                    onChange={(e) => {
                      F(e.target.checked ? "real" : "");
                      N(0);
                    }}
                  />
                  仅用原库/真题
                </label>
                <label>
                  <input
                    type="checkbox"
                    checked={arch}
                    onChange={(e) => {
                      A(e.target.checked);
                      N(0);
                    }}
                  />
                  含已作废题
                </label>
                <label><input type="checkbox" checked={imagesOnly} onChange={e=>{I(e.target.checked);N(0);}}/>仅看含原图母题</label>
                <strong style={{marginInlineStart:"auto"}}>共 <Counter value={count.data?.total}/> 道题</strong>
              </div>
              <div className="actions">
                <button onClick={() => go("capture")}>识题切图入库</button>
                <button onClick={() => go("prep")}>
                  打开备课（{cart.length}）
                </button>
              </div>
            </>
          )}
          {tab === "cards" && subject==="english" && <Vocabulary/>}
          {tab === "cards" && (
            <details>
              <summary>新增记忆或公式卡</summary>
              <Form
                action={(d, form) =>
                  a.run(async () => {
                    await request(root + "/cards", "POST", {
                      point:writePoint,
                      ...Object.fromEntries(d),
                    });
                    form.reset();
                    R(seq + 1);
                    return "卡片已保存";
                  })
                }
              >
                {[
                  ["front", "正面"],
                  ["meaning", "释义或推导"],
                  ["example", "应用"],
                  ["pitfall", "易错点"],
                ].map(([n, l], i) => (
                  <Field key={n} label={l}>
                    <textarea name={n} required={i < 2} />
                  </Field>
                ))}
                {needsPoint&&<p>请先选择归属考点。</p>}<button disabled={a.busy||needsPoint}>保存卡片</button>
              </Form>
            </details>
          )}
          <Load state={state} />
          {state.data && !rows.length && <p>当前范围还没有条目。</p>}
          {rows.map((r) => (
            <article key={r.id || r.asset_id}>
              {tab === "questions" ? (
                <>
                  <div className="pe-heading">
                    <strong>#{r.id}</strong>
                    <div className="actions">
                      <span
                        className="source-tag"
                        data-kind={
                          r.archived
                            ? "archived"
                            : r.source_kind === "ai_original"
                              ? "ai"
                              : "bank"
                        }
                      >
                        {r.archived
                          ? "已作废"
                          : r.source_kind === "real"
                            ? "原库真题"
                            : r.source_kind === "ai_original"
                              ? "AI 题"
                              : r.source_kind === "workbook"
                                ? "原库 · 练习册"
                                : "原库 · 教师母题"}
                      </span>
                    </div>
                  </div>
                  <p><Formula>{r.stem}</Formula></p>
                  {r.payload?.content?.filter(b=>b.type==="math").map((b,i)=><div key={i}><Formula>{"$"+b.source+"$"}</Formula></div>)}
                  {r.payload?.content?.filter(b=>b.type==="image").map((b,i)=><img key={i} loading="lazy" width="300" alt={b.alt||"题图"} src={base+root+"/questions/"+r.id+"/assets/"+encodeURIComponent(b.asset_id)}/>)}
                  <details>
                    <summary>题目与答案</summary>
                    <p><Formula>{r.passage_body}</Formula></p>
                    <p><Formula>{r.options?.join("\n")}</Formula></p>
                    <p>
                      <Formula>{[r.answers?.join("、"),r.explanation].filter(Boolean).join("　")}</Formula>
                    </p>
                  </details>
                  <button
                    disabled={!!r.archived || cart.some((v) => v.id === r.id)}
                    onClick={() => add(r)}
                  >
                    {cart.some((v) => v.id === r.id)
                      ? "已加入备课"
                      : "加入备课"}
                  </button>
                  <QuestionEditor subject={subject} question={r} refresh={() => R(seq + 1)} />
                </>
              ) : (
                <>
                  <strong><Formula>{r.front}</Formula></strong>
                  <p><Formula>{r.meaning}</Formula></p>
                  <p>
                    <Formula>{[r.example,r.pitfall].filter(Boolean).join(" ")}</Formula>
                  </p>
                </>
              )}
            </article>
          ))}
          {(page > 0 || (tab === "questions" ? count.data?.total > size : rows.length >= size)) && (
            <div className="actions">
              <button disabled={!page} onClick={() => N(page - 1)}>
                上一页
              </button>
              <span>第 {page + 1} 页</span>
              <button
                disabled={
                  (page + 1) * size >= (count.data?.total ?? Infinity) ||
                  rows.length < size
                }
                onClick={() => N(page + 1)}
              >
                下一页
              </button>
            </div>
          )}
          <Assets root={root} subject={subject} point={point} needsPoint={needsPoint} writePoint={writePoint} points={points} seq={seq} refresh={()=>R(seq+1)}/>
          {a.notice}</>}
        </section>
      </div>
    </>
  );
}

function Assets({needsPoint,root,subject,point,writePoint,points,seq,refresh}) {
  const state=useData(root+"/assets?"+query({point,points}),seq);
  return <section><h3>母图素材</h3><Load state={state}/>{state.data?.map(r=><figure key={r.asset_id}><img loading="lazy" width="240" alt={r.title} src={base+root+"/assets/"+r.asset_id}/><figcaption>{r.title}</figcaption></figure>)}{needsPoint?<p>选择归属考点后可新建素材。</p>:<Diagram subject={subject} point={writePoint} refresh={refresh}/>}</section>;
}


function Vocabulary() {
  const [open,O]=useState(false),[index,V]=useState(0);
  const state=useData(open?"/library/english/vocabulary":null);
  const unit=state.data?.[index];
  return <details onToggle={e=>O(e.currentTarget.open)}><summary>教材单元词表</summary>
    <Load state={state}/>{unit&&<><Field label="选择词表"><select value={index} onChange={e=>V(+e.target.value)}>
    {state.data.map((u,i)=><option key={u.code} value={i}>{u.book} · {u.unit}</option>)}</select></Field>
    <p>{unit.source}</p><dl>{unit.words.map((w,i)=><React.Fragment key={i}><dt>{w.en}</dt><dd>{w.cn}</dd></React.Fragment>)}</dl></>}</details>;
}
