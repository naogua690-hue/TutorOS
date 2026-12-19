"""Adapt TutorOS ExamDocumentAST 2.0.0 models or their JSON dictionaries."""
from collections import defaultdict
from collections.abc import Mapping
from hashlib import sha256
import json
import re
from typing import Protocol

from pydantic import BaseModel

from . import schema as s


class ASTAdapter(Protocol):
    def adapt(self, source: Mapping | BaseModel, *, document_id: str | None = None
              ) -> s.UniversalRenderAST: ...


def _answer_area(box):
    if box is None:
        return s.AnswerArea()
    kinds = {"blank": "box", "lined": "lines", "grid": "grid", "essay_grid": "grid"}
    return s.AnswerArea(kind=kinds[box["kind"]], lines=min(30, box.get("rows", 3)))


class LegacyWordPdfASTAdapter:
    def __init__(self, asset_paths: Mapping[str, str] | None = None):
        self.asset_paths = dict(asset_paths or {})

    def _asset_path(self, asset_id):
        if asset_id in self.asset_paths:
            return self.asset_paths[asset_id]
        # Exam engine's AssetStore persists each image under its SHA-256 ID.
        return asset_id if asset_id and re.fullmatch(r"[0-9a-f]{64}", asset_id) else None

    def _media(self, node, align="center"):
        return s.MediaBlock(asset_path=self._asset_path(node["asset_id"]),
                            alt_text=node.get("alt") or "图表/地图占位区", align=align)

    def _inlines(self, nodes):
        result = []
        for node in nodes:
            kind = node["type"]
            if kind == "text":
                marks = node.get("marks", {})
                result.append(s.TextRun(text=node["text"], **{
                    key: marks[key] for key in ("bold", "italic", "underline", "emphasis_dot", "strike")
                    if key in marks
                }))
            elif kind == "math":
                if not node.get("latex"):
                    raise ValueError("行内公式缺少 LaTeX，需先识别公式")
                result.append(s.MathInline(expr=node["latex"], is_chemistry=node.get("is_chemistry", False)))
            elif kind == "blank":
                result.append(s.BlankSlot(index=node.get("question_no"),
                                          width_mm=min(120, max(6, node.get("width_chars", 5) * 3.6)),
                                          answer_hint=node.get("answer") or None))
                if node.get("clue"):
                    result.append(s.TextRun(text=node["clue"]))
            elif kind == "annotation":
                text = node.get("raw_text") or " ".join(filter(None, (
                    node.get("base_text"), node.get("annotation"))))
                result.append(s.TextRun(text=text, is_ipa=node["kind"] == "ipa"))
            elif kind == "inline_image":
                sizes = {}
                for axis, limit in (("width", 120), ("height", 100)):
                    value = node.get(f"{axis}_mm")
                    if value is not None:
                        sizes[f"max_{axis}_mm"] = max(5.01, min(value, limit))
                result.append(s.InlineImage(asset_path=self._asset_path(node["asset_id"]),
                                            alt_text=node.get("alt") or "行内图示", **sizes))
            else:
                raise ValueError(f"未知行内节点 {kind}")
        return result

    def _blocks(self, block):
        kind = block["type"]
        if kind == "paragraph":
            pending = []
            for node in block.get("inlines", []):
                if node["type"] == "math" and not node.get("latex"):
                    special = s.MediaBlock(asset_path=self._asset_path(node.get("fallback_asset_id")),
                                           alt_text="公式")
                elif node["type"] == "math" and node.get("display_mode"):
                    special = s.MathDisplayBlock(expr=node["latex"])
                else:
                    pending.append(node)
                    continue
                if pending:
                    yield s.ParagraphBlock(inlines=self._inlines(pending))
                    pending.clear()
                yield special
            if pending or not block.get("inlines"):
                yield s.ParagraphBlock(inlines=self._inlines(pending))
        elif kind == "image":
            align = "right" if block.get("float_position") == "right" else "center"
            yield self._media(block["image"], align)
        elif kind == "table":
            rows = [[s.TableCell(**{**cell, "inlines": self._inlines(cell.get("inlines", []))})
                     for cell in row] for row in block["rows"]]
            headers = []
            for row in rows:
                if not row or not all(cell.is_header for cell in row):
                    break
                headers.append(row)
            yield s.TableBlock(headers=headers, rows=rows[len(headers):])
        elif kind == "answer_box":
            yield s.QuestionBlock(number="", answer_area=_answer_area(block))
        elif kind == "stimulus":
            children = [item for child in block.get("blocks", []) for item in self._blocks(child)]
            if children:
                style = {"passage": "passage", "material": "archival", "poem": "quote"}
                yield s.StimulusBox(title=block.get("title"), children=children,
                                    style=style.get(block.get("kind"), "boxed"))
            elif block.get("title"):
                yield s.ParagraphBlock(inlines=[s.TextRun(text=block["title"])])
        else:
            raise ValueError(f"无法转换块 {kind}")

    def _question(self, raw):
        blocks = []
        box = raw.get("answer_box")
        for block in [*raw.get("blocks", []), *raw.get("side_media", [])]:
            if block["type"] == "answer_box":
                box = box or block
                continue
            for item in self._blocks(block):
                if isinstance(item, s.StimulusBox):
                    if item.title:
                        blocks.append(s.ParagraphBlock(inlines=[s.TextRun(text=item.title)]))
                    blocks.extend(item.children)
                else:
                    blocks.append(item)
        stem = blocks.pop(0).inlines if blocks and isinstance(blocks[0], s.ParagraphBlock) else []
        analysis = raw.get("analysis", {})
        answer = analysis.get("answer", "")
        labels = [option["label"] for option in raw.get("options", [])]
        correct = set(re.split(r"[,，、;\s]+", answer.strip())) if answer else set()
        if raw["type"] == "multiple_choice" and labels and all(len(x) == 1 for x in labels):
            if set(answer) <= set(labels):
                correct = set(answer)
        options = [s.OptionItem(label=o["label"], content=self._inlines(o["inlines"]),
                                is_correct=o["label"] in correct) for o in raw.get("options", [])]
        difficulty = analysis.get("difficulty")
        meta = s.TeacherMeta(
            answer=self._analysis_inlines(answer),
            explanation=self._analysis_inlines(analysis.get("explanation","")),
            difficulty=difficulty if difficulty in ("easy", "medium", "hard") else None,
            knowledge_tags=analysis.get("knowledge_tags", []),
            scoring_rubric=analysis.get("scoring_rubric", []),
        )
        return s.QuestionBlock(number=raw["number"], stem=stem, extra_blocks=blocks,
                               teacher_meta=meta, answer_area=_answer_area(box),
                               option_grid=s.OptionGrid(options=options) if options else None,
                               sub_questions=[self._question(q) for q in raw.get("sub_questions", [])])

    def _analysis_inlines(self, text):
        return [s.MathInline(expr=part[1:-1]) if len(part)>2 and part.startswith("$") and part.endswith("$")
                else s.TextRun(text=part) for part in re.split(r"(\$[^$\n]+\$)",text) if part]

    def adapt(self, source: Mapping | BaseModel, *, document_id: str | None = None
              ) -> s.UniversalRenderAST:
        data = source.model_dump(mode="json") if isinstance(source, BaseModel) else dict(source)
        if data.get("schema_version", "2.0.0") != "2.0.0":
            raise ValueError("需要旧版 Word/PDF AST 2.0.0")
        metadata = data.get("metadata", {})
        sections = []
        for number, section in enumerate(data.get("sections", []), 1):
            questions = section.get("questions", [])
            positions = defaultdict(list)
            for stimulus in section.get("stimuli", []):
                index = min(stimulus.get("before_question_index") or 0, len(questions))
                positions[index].extend(self._blocks(stimulus))
            children = []
            for index, question in enumerate(questions):
                children.extend(positions[index])
                children.append(self._question(question))
            children.extend(positions[len(questions)])
            sections.append(s.SectionBlock(number=str(number), title=section["title"], children=children))
        if data.get("unparsed_blocks"):
            children = [item for block in data["unparsed_blocks"] for item in self._blocks(block)]
            sections.append(s.SectionBlock(number=str(len(sections) + 1), title="未分节内容", children=children))
        if sections:
            sections[0].instructions = "\n".join(metadata.get("instructions", [])) or None
        if document_id is None:
            payload = json.dumps(data, sort_keys=True, ensure_ascii=False).encode()
            document_id = sha256(payload).hexdigest()[:16]
        return s.UniversalRenderAST(document_id=document_id, sections=sections,
                                    header=s.DocumentHeader(title=metadata.get("title", ""),
                                                            subject=metadata.get("subject", "general")))
