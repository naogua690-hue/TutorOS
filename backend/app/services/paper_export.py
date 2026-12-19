"""Build editable and printable editions from a single database snapshot."""
from collections import defaultdict
from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from backend.exam_engine.ast_schema import ExamDocumentAST
from backend.exam_engine.assets import AssetStore
from backend.exam_engine.renderers.config import RenderConfig
from backend.exam_engine.renderers.docx_renderer import DocxExamRenderer
from tutoros.database import connection
from tutoros.questions import read_question
from tutoros_typst.ast import LegacyWordPdfASTAdapter, RenderProfile
from tutoros_typst.renderer.pdf_renderer import TypstPDFRenderer


def inlines(text):
    parts = re.split(r"(\$[^$\n]+\$)", text)
    return [{"type":"math","latex":p[1:-1]} if p.startswith("$") and p.endswith("$") and len(p)>2
            else {"type":"text","text":p} for p in parts if p]


def paragraph(text):
    return {"type":"paragraph", "inlines":inlines(text)}


def paper_ast(database, spec, assets=None):
    from tutoros.subject_rules import RuleCompiler, read_rules
    rules = RuleCompiler.compile(read_rules(database,spec.subject_id),"",[],task="export")
    labels = {"choice":"单项选择", "fill":"填空", "cloze":"完形填空", "reading":"阅读理解",
              "solution":"解答", "writing":"写作", "task":"任务型阅读"}
    groups = defaultdict(list)
    with connection(database) as conn:
        conn.execute("BEGIN")
        for ident in spec.question_ids:
            row = read_question(conn, ident, subject_id=spec.subject_id)
            if not row or row["archived"]:
                raise ValueError("选中题目已不可用，请重新组卷。")
            groups[row["qtype"]].append(row)
    from tutoros.module_export import printed_passages
    rendered = printed_passages([
        {**row, "stem":edit.stem} if (edit := spec.edits.get(str(row["id"]))) and edit.stem else row
        for rows in groups.values() for row in rows])
    bodies = {row["passage_id"]:row["passage_body"] for row in rendered if row["passage_id"]}
    sections = []
    number = 0
    for index, (kind, rows) in enumerate(groups.items()):
        stimuli, items, seen, scores = [], [], set(), []
        for row in rows:
            number += 1
            payload = row.get("payload") or {}
            rubric = payload.get("rubric", {})
            score = rubric.get("max_points", payload.get("points_value",1))
            edit = spec.edits.get(str(row["id"]))
            if edit and edit.score and edit.score!=score:
                rubric = {}
            if edit:
                score = edit.score or score
                row = {**row,"stem":edit.stem or row["stem"],"answers":edit.answers or row["answers"]}
            scores.append(score)
            if row["passage_id"] and row["passage_id"] not in seen:
                seen.add(row["passage_id"])
                body = bodies[row["passage_id"]] or ""
                if kind in {"fill","cloze"}:
                    body = re.sub(r"\[(\d{1,3})\]", r"（\1）______", body)
                stimuli.append({"type":"stimulus","kind":"passage","before_question_index":len(items),
                                "blocks":[paragraph(line) for line in body.splitlines()]})
            options = [{"label":chr(65+i), "inlines":inlines(o)} for i,o in enumerate(row["options"])]
            steps = [f"{s['criterion']}（{s['points']}分）" for m in rubric.get("methods",[]) for s in m["steps"]]
            question = {"number":str(number), "type":"single_choice" if options else "fill_blank" if kind=="fill" else "short_answer",
                        "blocks":[paragraph(row["stem"])], "options":options,
                        "analysis":{"answer":" / ".join(row["answers"]), "explanation":row["explanation"], "scoring_rubric":steps}}
            for block in payload.get("content",[]):
                if block["type"] == "image":
                    from tutoros.math_documents import _figure
                    data = _figure(database,{**payload,"subject_id":spec.subject_id},block)
                    figure = {"asset_id":assets.put(data), "alt":block["alt"]}
                    if block.get("storage") == "subject_library":
                        from PIL import Image
                        with Image.open(BytesIO(data)) as picture:
                            pixels_w, pixels_h = picture.size
                        # Browser canvas images have no reliable print DPI. Leave room for answer lines.
                        figure["width_mm"] = min(155, pixels_w * 25.4 / 96, 115 * pixels_w / pixels_h)
                    question["blocks"].append({"type":"image", "image":figure})
                elif block["type"] == "math":
                    question["blocks"].append({"type":"paragraph","inlines":[{"type":"math","latex":block["source"]}]})
                elif block["type"] == "text" and block["text"] != row["stem"]:
                    question["blocks"].append(paragraph(block["text"]))
            if kind in {"task","writing","solution"} or spec.spacing=="loose" and not options:
                question["answer_box"] = {"kind":"lined","rows":max(2,min(14, score)) + (2 if spec.spacing=="loose" else 0)}
            items.append(question)
        for question in items:
            for block in [*question["blocks"], *question["options"]]:
                for node in block.get("inlines", []):
                    if node["type"] == "math":
                        node["is_chemistry"] = rules["base_card_id"] == "chemistry" or bool(
                            re.search(r"\\(?:right|left)arrow", node["latex"]) and re.search(r"[A-Z]_", node["latex"])
                        )
        per = f"，每题{scores[0]}分" if len(set(scores))==1 else ""
        sections.append({"title":f"{'一二三四五六七八九十'[index]}、{labels.get(kind,kind)}（{len(rows)}题{per}，共{sum(scores)}分）",
                         "stimuli":stimuli,"questions":items})
    ast = ExamDocumentAST.model_validate({"metadata":{"title":spec.title,"instructions":[spec.heading] if spec.heading else []},"sections":sections})
    return ast


def archive_student_paper(database,spec):
    import json
    from tutoros.students import timestamp
    from tutoros.subjects import require_membership
    with connection(database) as conn:
        conn.execute("BEGIN IMMEDIATE")
        require_membership(conn,[spec.student_id],spec.subject_id)
        groups = defaultdict(list)
        for ident in spec.question_ids:
            row = read_question(conn,ident,subject_id=spec.subject_id)
            if not row or row["archived"]:
                raise ValueError("归档时题目已不可用。")
            edit = spec.edits.get(str(ident))
            if edit:
                row.update(edit.model_dump(exclude_none=True))
            groups[row["qtype"]].append(row)
        rows = [row for group in groups.values() for row in group]
        now = timestamp()
        snapshots = [json.dumps({**row,"paper_heading":spec.heading},ensure_ascii=False,sort_keys=True) for row in rows]
        existing = conn.execute("""SELECT DISTINCT p.id FROM papers p JOIN paper_question_students s ON s.paper_id=p.id
            WHERE p.session_id IS NULL AND s.student_id=? AND p.title=? AND date(p.created_at)=date(?)""",
            (spec.student_id,spec.title,now)).fetchall()
        for prior in existing:
            old = [r[0] for r in conn.execute("SELECT snapshot FROM paper_questions WHERE paper_id=? ORDER BY no",(prior[0],))]
            if old==snapshots:
                return prior[0]
        paper = conn.execute("INSERT INTO papers(title,created_at) VALUES (?,?)",(spec.title,now)).lastrowid
        for number,(row,snapshot) in enumerate(zip(rows,snapshots),1):
            conn.execute("INSERT INTO paper_questions(paper_id,no,question_id,snapshot) VALUES (?,?,?,?)",(paper,number,row["id"],snapshot))
            conn.execute("INSERT INTO paper_question_students(paper_id,no,student_id) VALUES (?,?,?)",(paper,number,spec.student_id))
            conn.execute("INSERT OR IGNORE INTO student_question_history VALUES (?,?,date('now','localtime'))",(spec.student_id,row["id"]))
        return paper


def render(database, spec):
    with TemporaryDirectory() as temp:
        assets = AssetStore(Path(temp)/"assets")
        ast = paper_ast(database, spec, assets)
        files = _editions(ast, assets, spec)
        if spec.student_id:
            archive_student_paper(database,spec)
        return files


def _editions(ast, assets, spec):
    files = {}
    for mode in (("student","teacher") if spec.edition == "both" else (spec.edition,)):
        label = "学生卷" if mode == "student" else "教师解析"
        if spec.format == "pdf":
            profile = RenderProfile(mode="student_exam" if mode == "student" else "teacher_solution")
            printable = LegacyWordPdfASTAdapter().adapt(ast)
            printable.header.show_student_info_bar = False
            printable.header.subject = ""
            printable.header.subtitle = "　".join(ast.metadata.instructions)
            for section in printable.sections:
                section.number = ""
                section.instructions = None
            data = TypstPDFRenderer(asset_root=assets.root).render(printable, profile).pdf_bytes
        else:
            with TemporaryDirectory() as temp:
                path = DocxExamRenderer(assets).render(ast, Path(temp)/"paper.docx", RenderConfig(mode=mode))
                data = path.read_bytes()
        files[f"{label}.{spec.format}"] = data
    if len(files) == 1:
        return next(iter(files.items()))
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return "师生双版.zip", buffer.getvalue()
