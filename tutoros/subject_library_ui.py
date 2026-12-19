"""Subject library, cropped transcription, locked assets and local tools."""
import base64
from hashlib import sha256
from io import BytesIO
import json

import streamlit as st

from tutoros.ai_task import AITaskError
from tutoros.free_documents import standalone_files
from tutoros.llm import LLMError
from tutoros.math_verify import verify
from tutoros.questions import DRAW_TRUSTS, QTYPES, list_questions
from tutoros.teaching import RecordConflictError
from tutoros.subject_catalog import tree
from tutoros.subject_diagrams import render
from tutoros.subject_library import bind_asset, crop_image, get_asset, list_assets, list_cards, mixed_paper, page_image, save_asset, save_bank_item, save_card
from tutoros.subject_vision import recognize


_PASTE = """
export default function({parentElement, setTriggerValue}) {
  const area = parentElement.querySelector("button");
  const status = parentElement.querySelector("span");
  area.onpaste = (event) => {
    const image = [...event.clipboardData.items].find(item => item.kind === "file" && item.type.startsWith("image/"));
    if (!image) return;
    event.preventDefault();
    const file = image.getAsFile();
    if (file.size > 12 * 1024 * 1024) {
      status.textContent = "粘贴截图最大 12 MB，请改用上传。";
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      status.textContent = "已接收截图";
      setTriggerValue("image", reader.result.split(",")[1]);
    };
    reader.readAsDataURL(file);
  };
}
"""


def _select_point(db_path, subject, key):
    versions = tree(db_path, subject)
    st.write(subject["name"])
    selected = st.selectbox("教材版本", range(len(versions)), format_func=lambda number: versions[number]["title"],
                            key=key + "_version")
    books = versions[selected]["books"]
    if not books:
        return None
    book = st.selectbox("年级册次", tuple(books), key=f"{key}_{selected}_book")
    chapters = books[book]
    if not chapters:
        return None
    index = st.selectbox("单元或章节", range(len(chapters)), format_func=lambda i: chapters[i]["title"],
                         key=f"{key}_{selected}_{book}_chapter")
    chapter = chapters[index]
    points = chapter["points"]
    if not points and chapter.get("unit_code"):
        st.caption("该教材单元暂无已登记的考点对应。可在「学科考点」按旧编号查找。")
    return st.selectbox("细分考点", (None, *points), format_func=lambda point: points.get(point, "不限考点"),
                        key=f"{key}_{selected}_{book}_{index}_point")


def _source(key):
    pasted = st.components.v2.component(
        "subject_library_paste",
        html='<button type="button">点击此处后按 Ctrl+V 粘贴截图</button><span role="status"></span>',
        js=_PASTE, css="button{font:inherit;color:inherit;padding:.4rem;border-radius:.4rem;background:transparent;border:1px solid #888} span{margin-inline-start:.5rem}",
    )
    upload = st.file_uploader("上传截图或 PDF", type=["png", "jpg", "jpeg", "webp", "pdf"], key=key + "_file")
    event = pasted(key=key + "_paste", on_image_change=lambda: None)
    if event.image:
        if len(event.image) <= 16 * 1024 * 1024:
            try:
                st.session_state[key + "_pasted"] = base64.b64decode(event.image, validate=True)
            except ValueError:
                st.warning("粘贴截图无法读取，请改用上传。")
    pasted_raw = st.session_state.get(key + "_pasted")
    if pasted_raw and st.button("清除粘贴截图", key=key + "_paste_clear"):
        st.session_state.pop(key + "_pasted")
        st.rerun()
    return upload.getvalue() if upload else pasted_raw


_CROP_JS = """
export default function({parentElement, data, setTriggerValue}) {
  const frame = parentElement.querySelector(".frame");
  const img = frame.querySelector("img");
  const outline = frame.querySelector("span");
  img.src = "data:image/jpeg;base64," + data.image;
  img.alt = data.label;
  let start;
  const show = ([l,t,r,b]) => Object.assign(outline.style, {
    left:(100*l/data.width)+"%", top:(100*t/data.height)+"%",
    width:(100*(r-l)/data.width)+"%", height:(100*(b-t)/data.height)+"%"
  });
  show(data.box);
  const position = (event) => {
    const rect = img.getBoundingClientRect();
    return [Math.round(data.width*Math.max(0,Math.min(1,(event.clientX-rect.left)/rect.width))),
            Math.round(data.height*Math.max(0,Math.min(1,(event.clientY-rect.top)/rect.height)))];
  };
  const rectangle = (start, end) => [
    Math.min(start[0],end[0]), Math.min(start[1],end[1]),
    Math.max(start[0],end[0]), Math.max(start[1],end[1])
  ];
  frame.onpointerdown = event => {
    start = position(event);
    frame.setPointerCapture(event.pointerId);
    event.preventDefault();
  };
  frame.onpointermove = event => { if(start) show(rectangle(start,position(event))); };
  frame.onpointerup = event => {
    if(!start) return;
    const box = rectangle(start,position(event));
    start = undefined;
    if(box[0] < box[2] && box[1] < box[3]) setTriggerValue("box",box);
    else show(data.box);
  };
  frame.onpointercancel = () => {start=undefined;show(data.box);};
}
"""


def _draw_box(key, image, initial, label):
    preview = image.copy()
    preview.thumbnail((1100, 1100))
    encoded = BytesIO()
    preview.convert("RGB").save(encoded, "JPEG", quality=85)
    state = key + "_box"
    box = st.session_state.get(state, initial)
    component = st.components.v2.component(
        "subject_library_crop", html='<div class="frame"><img draggable="false"><span></span></div>', js=_CROP_JS,
        css=".frame{position:relative;display:block;max-width:100%;touch-action:none;cursor:crosshair}"
            "img{display:block;width:100%;user-select:none}span{position:absolute;pointer-events:none;"
            "outline:2px solid #D12C39;box-sizing:border-box}",
    )
    event = component(data={"image": base64.b64encode(encoded.getvalue()).decode("ascii"), "label":label,
                            "width":image.width, "height":image.height, "box":box},
                      key=key + "_drag", on_box_change=lambda: None)
    if event.box and len(event.box) == 4:
        left, top, right, bottom = event.box
        if 0 <= left < right <= image.width and 0 <= top < bottom <= image.height:
            box = tuple(event.box)
            st.session_state[state] = box
    with st.expander("按像素微调"):
        with st.form(key + "_coordinates"):
            values = tuple(st.number_input(title, 0, maximum, value, key=f"{key}_{index}_{box}")
                           for index, (title, maximum, value) in enumerate(zip(
                               ("左边", "上边", "右边", "下边"), (image.width, image.height, image.width, image.height), box)))
            if st.form_submit_button("应用裁剪坐标"):
                if 0 <= values[0] < values[2] <= image.width and 0 <= values[1] < values[3] <= image.height:
                    st.session_state[state] = values
                    st.rerun()
                else:
                    st.error("请增大裁剪框。")
    st.caption(f"{label} · {box[2]-box[0]} × {box[3]-box[1]} px")
    return box


def _crop(key, raw):
    pdf = raw.startswith(b"%PDF-")
    page = st.number_input("PDF 页码", min_value=1, value=1, step=1, key=key + "_page") if pdf else 1
    image = page_image(raw, page=page)
    key += "_" + sha256(raw).hexdigest()[:12] + f"_{page}"
    box = _draw_box(key, image, (0, 0, image.width, image.height), "拖动红框选择识题范围")
    return image, box, key


def _figure_crop(key, image, text_box):
    if not st.checkbox("单独框选题图", key=key + "_figure_crop", help="只把图形入库，避免在试卷上重复题干。"):
        return text_box
    box = _draw_box(key + "_figure", image, text_box, "拖动红框选择入库题图")
    st.image(image.crop(box), caption="入库题图预览")
    return box


def _import(db_path, subject, point, key):
    assets = {row["asset_id"]: row["title"] for row in list_assets(db_path, subject)}
    with st.expander("识题 / 录入母题"):
        raw = _source(key)
        source_key = key + "_manual"
        image, box = None, None
        if raw:
            try:
                image, box, image_key = _crop(key, raw)
                source_key = f"{image_key}_{box}"
            except ValueError as exc:
                st.error(str(exc))
                return
            if st.button("视觉识题", key=source_key + "_recognize", type="primary",
                         help="把当前红框内的图送到已配置的视觉模型，请先框掉个人信息。"):
                try:
                    with st.spinner("正在转录框选题目…"):
                        data = recognize(db_path, image.crop(box))
                    st.session_state[source_key + "_stem"] = data["stem"]
                    st.session_state[source_key + "_options"] = "\n".join(data["options"])
                    st.session_state[source_key + "_model"] = data["model"]
                except (ValueError, LLMError, AITaskError) as exc:
                    st.error(str(exc))
            if model := st.session_state.get(source_key + "_model"):
                st.caption(f"已由 {model} 转录，请核对文字、公式和答案。")
            box = _figure_crop(image_key, image, box)
        with st.form(source_key + "_entry"):
            stem = st.text_area("题干", key=source_key + "_stem", height=100)
            options = st.text_area("选项（每行一个）", key=source_key + "_options")
            qtype = st.selectbox("题型", ("choice", "fill", "solution"),
                                 format_func=QTYPES.get, index=0 if st.session_state.get(source_key + "_options") else 1)
            answers = st.text_area("参考答案（每行一个）", help="选择题填写一个字母。")
            explanation = st.text_area("解析 / 采分依据")
            score = st.number_input("分值", min_value=1, max_value=100, value=3)
            kind = st.selectbox("来源类型", ("teacher", "real"), format_func=lambda k: {"teacher":"教师母题","real":"真题"}[k])
            origin = st.text_input("题目来源", placeholder="例如校本讲义第 2 页、教师自编")
            asset_pick = st.selectbox("题图", (None, *(("crop",) if image is not None else ()), *assets),
                                      format_func=lambda value: assets.get(value, "框选原图" if value else "无图"),
                                      index=1 if image is not None else 0)
            alt = st.text_input("题图名称", value="题图")
            with st.expander("结构化本机验算（可选）"):
                verification = st.text_area("题键验算 JSON", placeholder='{"kind":"equation","expression":"4*x","right":"12","expected":["3"]}')
            submitted = st.form_submit_button("保存到本学科", type="primary")
        if submitted:
            try:
                if image is not None and asset_pick == "crop":
                    cropped = crop_image(image, box)
                else:
                    cropped = None
                qid, asset_id = save_bank_item(db_path, subject, stem=stem, qtype=qtype, score=score, point=point,
                    options=options.splitlines(), answers=[line.strip() for line in answers.splitlines() if line.strip()],
                    explanation=explanation, origin=origin, image=cropped, alt=alt,
                    asset_id=asset_pick if asset_pick != "crop" else None, source_kind=kind,
                    verification=json.loads(verification) if verification.strip() else None)
            except (ValueError, TypeError) as exc:
                st.error(str(exc))
            else:
                st.session_state[key + "_notice"] = f"已入库 · 题目 #{qid}" + (f" · {asset_id}" if asset_id else "")
                st.rerun()


def _bank(db_path, subject, point, key):
    if message := st.session_state.pop(key + "_notice", None):
        st.success(message)
    _import(db_path, subject, point, key)
    rows = list_questions(db_path, subject_id=subject, point_id=point, limit=100)
    if not rows:
        st.caption("当前范围没有题目。")
        return
    choices = {}
    assets = {row["asset_id"]: row["title"] for row in list_assets(db_path, subject)}
    for row in rows:
        if row["qtype"] in {"choice", "fill", "solution"} and row["trust"] in DRAW_TRUSTS and not row.get("passage_id"):
            choices[row["id"]] = row
        with st.expander(f"#{row['id']} · {row['stem'][:64]}"):
            st.markdown(row["stem"])
            for letter, option in zip("ABCDE", row["options"]):
                st.markdown(f"{letter}. {option}")
            for block in (row["payload"] or {}).get("content", []):
                if block["type"] == "image":
                    from tutoros.math_documents import _figure
                    try:
                        st.image(_figure(db_path, dict(row["payload"], subject_id=subject), block), caption=block["alt"])
                    except ValueError as exc:
                        st.warning(str(exc))
                elif block["type"] == "math":
                    st.latex(block["source"])
                elif block["type"] == "text":
                    st.markdown(block["text"])
            st.markdown("参考答案　" + "；".join(row["answers"]))
            if row["explanation"]:
                st.markdown(row["explanation"])
            payload = row["payload"] or {}
            if origin := payload.get("origin"):
                st.caption(origin)
            if result := payload.get("local_check"):
                st.caption(result["message"])
            if assets:
                current = next((block["asset_id"] for block in payload.get("content", [])
                                if block.get("storage") == "subject_library"), None)
                picks = (None, *assets)
                current_index = picks.index(current) if current in picks else 0
                selected = st.selectbox("锁定已有素材", picks, index=current_index,
                                        format_func=lambda asset: assets.get(asset, "选择素材"),
                                        key=f"{key}_asset_{row['id']}_{row['revision']}")
                if selected and selected != current and st.button("绑定题图", key=f"{key}_bind_{row['id']}"):
                    try:
                        bind_asset(db_path, subject, row, selected, assets[selected])
                    except (ValueError, RecordConflictError) as exc:
                        st.error(str(exc))
                    else:
                        st.session_state[key + "_notice"] = f"已绑定 · 题目 #{row['id']}"
                        st.rerun()
    if choices:
        with st.expander("从题库组混合练习"):
            with st.form(key + "_paper_selection"):
                selected = [qid for qid, item in choices.items()
                            if st.checkbox(f"选入 #{qid} · {item['stem'][:45]}", key=f"{key}_paper_{qid}")]
                minutes = st.number_input("用时（分钟）", min_value=1, max_value=720, value=30, key=key + "_minutes")
                st.form_submit_button("生成下载文件")

            if selected:
                try:
                    material = mixed_paper(db_path, subject, selected, minutes=minutes)
                    files = standalone_files(db_path, material, audiences=("student", "teacher", "teacher_quick"))
                except ValueError as exc:
                    st.error(str(exc))
                else:
                    for audience, label in (("student", "学生卷"), ("teacher", "教师版"), ("teacher_quick", "教师速讲版")):
                        st.download_button("下载" + label, files[audience], f"题库混合练习-{label}.docx", key=key + "_" + audience,
                            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document", on_click="ignore")


def _cards(db_path, subject, point, key):
    with st.expander("新增记忆卡"):
        with st.form(key + "_card"):
            front = st.text_area("正面")
            meaning = st.text_area("释义或推导")
            example = st.text_area("例句或应用")
            pitfall = st.text_area("易错坑")
            if st.form_submit_button("保存卡片", type="primary"):
                try:
                    save_card(db_path, subject, point, front=front, meaning=meaning, example=example, pitfall=pitfall)
                except ValueError as exc:
                    st.error(str(exc))
    for card in list_cards(db_path, subject, point):
        with st.expander(card["front"]):
            st.markdown(card["front"])
            for field in ("meaning", "example", "pitfall"):
                if card[field]:
                    st.markdown(card[field])


def _figures(db_path, subject, point, key):
    with st.expander("本机绘图"):
        spec = st.text_area("绘图 JSON", key=key + "_plot_spec",
                           value='{"kind":"triangle","points":[[0,0],[5,0],[0,3]]}')
        st.caption("图类可选 number_line / function / bar / line / pie / triangle / circle / quadrilateral。")
        if st.button("生成图形", key=key + "_draw"):
            try:
                st.session_state[key + "_rendered"] = render(json.loads(spec))
            except ValueError as exc:
                st.session_state.pop(key + "_rendered", None)
                st.error(str(exc))
        if diagram := st.session_state.get(key + "_rendered"):
            st.image(diagram)
            title = st.text_input("素材标题", key=key + "_figure_title", value="本机绘图")
            if st.button("保存图形素材", key=key + "_save_figure"):
                try:
                    ident = save_asset(db_path, subject, title=title, origin="声明式本机绘图", point=point, image=diagram)
                except ValueError as exc:
                    st.error(str(exc))
                else:
                    st.success(f"已保存素材 {ident}")
    with st.expander("本机验算"):
        spec = st.text_area("验算 JSON", key=key + "_verify_spec",
                           value='{"kind":"function","expression":"x^2+2","at":"3","expected":"11"}')
        if st.button("验算题键", key=key + "_verify"):
            try:
                result = verify(json.loads(spec))
                {"checked": st.success, "mismatch": st.error, "undetermined": st.warning}[result["status"]](result["message"])
            except ValueError as exc:
                st.error(str(exc))
    for asset in list_assets(db_path, subject, point):
        with st.expander(asset["title"] + " · " + asset["asset_id"][6:14]):
            try:
                st.image(get_asset(db_path, subject, asset["asset_id"])["image"])
            except ValueError as exc:
                st.warning(str(exc))
            st.caption(asset["origin"] + (f" · 考点 {asset['points']}" if asset["points"] else ""))
            st.code(asset["asset_id"])
            st.caption("SHA-256 " + asset["sha256"])


def render_subject_library(db_path, subject):
    key = "subject_lib_" + subject["id"]
    left, right = st.columns([1, 3], gap="large")
    with left:
        point = _select_point(db_path, subject, key)
    with right:
        labels = ("真题与母题库", "记忆与公式卡", "母图与素材库")
        tabs = st.tabs(labels, key=key + "_tab", on_change="rerun")
        for tab, render_panel in zip(tabs, (_bank, _cards, _figures)):
            if tab.open:
                with tab:
                    render_panel(db_path, subject["id"], point, key)
