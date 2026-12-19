"""Word retains bookmarks and document variables when a teacher edits and saves."""

import json

from docx.oxml.ns import qn

from .ooxml_styles import NS, attr, child, mark


VARIABLE = "TutorOSExamSemanticFieldsV2"
BOOKMARK_PREFIX = "TutorExam"


def _variables(doc):
    return doc.settings.element.find(qn("w:docVars"))


def has_markers(doc):
    var = _variables(doc)
    return var is not None and any(v.get(qn("w:name")) == VARIABLE for v in var)


def persist_markers(doc):
    entries = {}
    # Store only field roles and identifiers. The actual answers and paper content
    # stay in the editable runs, drawings, tables and equations.
    nodes = [el for el in doc.element.body.iter() if attr(el, "role")]
    for number, el in enumerate(nodes, 1):
        name = BOOKMARK_PREFIX + str(number)
        target = el.tag.split("}")[-1]
        fields = {
            k.split("}")[1]: v
            for k, v in el.attrib.items()
            if k.startswith("{" + NS + "}")
        }
        entries[name] = [target, fields]
        start = child(el, "w:bookmarkStart", **{"w:id": str(number), "w:name": name})
        end = child(el, "w:bookmarkEnd", **{"w:id": str(number)})
        if target in ("p", "tbl", "tc"):
            p = el if target == "p" else next(el.iter(qn("w:p")), None)
            if p is None:
                continue
            index = 1 if p.find(qn("w:pPr")) is not None else 0
            p.insert(index, start)
            p.append(end)
        else:
            el.addprevious(start)
            el.addnext(end)
    variables = _variables(doc)
    if variables is None:
        variables = child(doc.settings.element, "w:docVars")
    payload = json.dumps(entries, ensure_ascii=False)
    # Keep each variable below Word's per-variable length limit.
    for i, start in enumerate(range(0, len(payload), 12000)):
        name = VARIABLE if i == 0 else f"{VARIABLE}_{i}"
        child(
            variables,
            "w:docVar",
            **{"w:name": name, "w:val": payload[start : start + 12000]},
        )


def restore_markers(doc):
    variables = _variables(doc)
    if variables is None:
        return
    values = {v.get(qn("w:name")): v.get(qn("w:val"), "") for v in variables}
    if VARIABLE not in values:
        return
    parts = [values[VARIABLE]]
    while f"{VARIABLE}_{len(parts)}" in values:
        parts.append(values[f"{VARIABLE}_{len(parts)}"])
    entries = json.loads("".join(parts))
    for start in doc.element.body.iter(qn("w:bookmarkStart")):
        entry = entries.get(start.get(qn("w:name")))
        if not entry:
            continue
        target, fields = entry
        if target in ("p", "tbl", "tc"):
            el = next(start.iterancestors(qn("w:" + target)), None)
        else:
            tag = qn(("m:" if target in ("oMath", "oMathPara") else "w:") + target)
            el = None
            for sibling in start.itersiblings():
                if sibling.tag == qn("w:bookmarkEnd") and sibling.get(
                    qn("w:id")
                ) == start.get(qn("w:id")):
                    break
                if sibling.tag == tag or (
                    target == "oMath" and sibling.tag == qn("m:oMathPara")
                ):
                    el = sibling
                    break
        if el is not None:
            mark(el, **fields)
