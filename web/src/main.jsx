import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { request, useData, useAction, Load, RunningOperations } from "./shared";
import { Setup, Settings } from "./setup";
import { APISettingsDialog } from "./api-settings";
import { Students } from "./students";
import { Workbench } from "./workbench";
import { PaperEngine } from "./paper-engine";
import { Capture } from "./capture";
import { Prep } from "./prep";
import { Writing } from "./writing/Workspace";
import {LanguageWriting} from "./writing/language-review";
import { Library } from "./library";
import {Segments, Toasts, changeView, spotlight} from "./design";
import {Commands} from "./command";
import {handleEscape} from "./navigation";
import "./style.css";
const icons = {home:"⌂",capture:"⌗",prep:"✎",engine:"▦",students:"♧",writing:"✐",library:"▤",settings:"⚙"};

const pages = {
  home: "工作台",
  capture: "识题切图",
  prep: "备课与组卷",
  engine: "智能组卷",
  students: "学生档案",
  library: "学科知识库",
  writing: "作文批改与语料",
  settings: "系统设置",
};
function currentPage() {
  const value = location.hash.slice(1);
  return Object.hasOwn(pages, value) ? value : "home";
}
function UsageCorner({ onOpenSettings }) {
  const [usageSeq, setUsageSeq] = useState(0);
  const usage = useData("/system/usage", usageSeq);
  useEffect(() => {
    const bump = () => setUsageSeq(n => n + 1);
    window.addEventListener("tutoros-usage-refresh", bump);
    const timer = setInterval(bump, 30000);
    return () => {
      window.removeEventListener("tutoros-usage-refresh", bump);
      clearInterval(timer);
    };
  }, []);
  const d = usage.data?.day;
  const t = usage.data?.total;
  const dayTokens = d ? (d.prompt_tokens || 0) + (d.completion_tokens || 0) : null;
  const totalTokens = t ? (t.prompt_tokens || 0) + (t.completion_tokens || 0) : null;
  return (
    <aside className="usage-corner" aria-label="Token 消耗统计">
      <button type="button" onClick={onOpenSettings} title="查看模型用量与费用详情">
        <small>今日 / 累计消耗</small>
        <strong>
          {dayTokens === null ? "读取中…" : `${dayTokens.toLocaleString()} / ${totalTokens.toLocaleString()} Token`}
        </strong>
      </button>
    </aside>
  );
}
function App() {
  const [page, G] = useState(currentPage),
    [command, showCommand] = useState(false),
    [guide, showGuide] = useState(false),
    [apiOpen, setApiOpen] = useState(false),
    [target,setTarget] = useState(() => history.state?.tutorosView?.target || {}),
    [seq, R] = useState(0),
    [selectedSubject,setSelectedSubject]=useState(null),
    [cart, C] = useState({}),
    a = useAction();
  const packs = useData("/packs", seq),
    chosen = useData("/packs/current");
  useEffect(() => {
    const f = () => {
      const page = currentPage();
      const saved = history.state?.tutorosView;
      setTarget(saved?.page === page ? saved.target : {});
      G(page);
    };
    window.addEventListener("popstate", f);
    window.addEventListener("hashchange", f);
    return () => {
      window.removeEventListener("popstate", f);
      window.removeEventListener("hashchange", f);
    };
  }, []);
  function go(p, intent={}) {
    if(p===page && !Object.keys(intent).length) return;
    changeView(()=>{
      const target = Object.keys(intent).length ? {...intent,key:Date.now()} : {};
      const depth = (history.state?.tutorosView?.depth || 0) + 1;
      history.pushState({tutorosView:{page:p,target,depth}},"","#"+p);
      setTarget(target);
      G(p); window.scrollTo(0,0);
    },Object.keys(pages).indexOf(p)-Object.keys(pages).indexOf(page));
  }
  useEffect(()=>{
    const shortcut = e => {
      handleEscape(e, () => {
        if (page === "home" && !target.key) return;
        if (history.state?.tutorosView?.depth) history.back();
        else {
          history.replaceState(null, "", "#home");
          G("home"); setTarget({}); window.scrollTo(0, 0);
        }
      });
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k" && !document.querySelector("dialog[open]:not(.command)")) {
        e.preventDefault();
        showCommand(open => !open);
      }
    };
    window.addEventListener("keydown",shortcut);
    return ()=>window.removeEventListener("keydown",shortcut);
  },[page,target]);
  async function choose(id) {
    await request("/packs/current/" + encodeURIComponent(id), "PUT");
    setTarget({});setSelectedSubject(id);
    if(!packs.data?.subjects?.some(s=>s.id===id)) R((n) => n + 1);
  }
  async function opened(id) {
    await choose(id);
    go("home");
  }
  const subject = selectedSubject ?? chosen.data?.id,
    subjects = packs.data?.subjects || [],
    selection = cart[subject] || [];
  const canWrite = subjects.find(s=>s.id===subject)?.subject_category==="language";
  return (
    <>
      <header className={subject ? "app-bar" : "setup-bar"}>
        <strong className="brand"><b aria-hidden="true">T</b>TutorOS</strong>
        {subject && (
          <><Segments label="当前学科" items={subjects.map(s=>[s.id,s.name])} value={subject} disabled={a.busy} onChange={id=>a.run(()=>choose(id))}/>
          <div className="app-tools">
            <button className="search-launch" onClick={()=>showCommand(true)}>快捷搜索 <kbd>Ctrl K</kbd></button>
            <button aria-label="使用说明" onClick={()=>showGuide(!guide)}>帮助</button><button onClick={() => setApiOpen(true)}>API 设置</button>
          </div></>
        )}
        {!subject && <button onClick={()=>setApiOpen(true)}>API 设置</button>}
        {!subject && <button onClick={() => go(page === "settings" ? "home" : "settings")}>
          {page === "settings" ? "返回首次设置" : "系统设置"}
        </button>}
      </header>
      <Toasts/>
      {subject && (
        <nav aria-label="教师导航" onPointerMove={spotlight}>
          {Object.entries(pages).filter(([id])=>id!=="engine" && (id!=="writing" || canWrite)).map(([id, name]) => (
            <button key={id} aria-current={id === page || (id==="prep" && page==="engine")} onClick={() => go(id)}>
              <i aria-hidden="true">{icons[id]}</i>{name}
            </button>
          ))}
        </nav>
      )}
      <main className={subject ? "workspace" : "onboarding"}>
        {guide && subject && <aside className="panel guide-banner" aria-label="首次使用 3 步引导">
          <div className="guide-head">
            <strong>首次使用 · 3 步快速上手</strong>
            <button type="button" aria-label="关闭入门引导" onClick={()=>{showGuide(false)}}>关闭</button>
          </div>
          <ol className="guide-steps">
            <li><span>1</span>在顶部切换或启用要教的学科</li>
            <li><span>2</span>在「学生档案」里添加学生</li>
            <li><span>3</span>到「备课与组卷」选题出卷并导出</li>
          </ol>
        </aside>}
        <RunningOperations subject={subject}/>{a.notice}
        <Load state={packs} />
        {packs.data && <Load state={chosen} />}
        {packs.data &&
          chosen.data !== undefined &&
          (!subject && page !== "settings" ? (
            <Setup opened={opened} />
          ) : (
            <div className="page-view" key={subject + ":" + page + ":" + (target.key||0)}>
              {page === "home" ? (
                <Workbench subject={subject} go={go} initialStudent={target.student} initialSession={target.session} pairOpen={target.pair} />
              ) : page === "engine" ? (
                <><Segments label="备课与组卷" items={[["prep","日常出卷"],["engine","高级组卷"]]} value={page} onChange={go}/><PaperEngine subject={subject} quick={Boolean(target.quick)} prepUnit={target.prepUnit}/></>
              ) : page === "students" ? (
                <Students subject={subject} subjects={subjects} initialStudent={target.student} initialSession={target.session} create={target.create} go={go} />
              ) : page === "prep" ? (
                <><Segments label="备课与组卷" items={[["prep","日常出卷"],["engine","高级组卷"]]} value={page} onChange={go}/><Prep
                  subject={subject}
                  compose={target.compose}
                  prepUnit={target.prepUnit}
                  cart={selection}
                  clearCart={() => C({ ...cart, [subject]: [] })}
                /></>
              ) : page === "capture" ? (
                <Capture subject={subject} openVision={()=>setApiOpen(true)} />
              ) : page === "writing" ? (
                canWrite ? (subject==="english"?<Writing subject={subject}/>:<LanguageWriting subject={subject}/>) : <Workbench subject={subject} go={go}/>
              ) : page === "library" ? (
                <Library key={subject} subjectName={subjects.find(s=>s.id===subject)?.name}
                  subject={subject}
                  cart={selection}
                  unit={target.unit}
                  add={(r) => C({ ...cart, [subject]: [...selection, r] })}
                  go={go}
                />
              ) : (
                <Settings opened={opened} subject={subject} onOpenApiSettings={() => setApiOpen(true)} />
              )}
            </div>
          ))}
      </main>
      {subject && page !== "prep" && page !== "engine" && <UsageCorner onOpenSettings={() => go("settings")} />}
      {subject && command && <Commands subject={subject} onClose={()=>showCommand(false)} open={go}/>}
      {apiOpen && <APISettingsDialog onClose={() => setApiOpen(false)} />}
    </>
  );
}
createRoot(document.getElementById("root")).render(<App />);
