"""Bind a declared figure once, then resolve only the assets on the student surface."""
from hashlib import sha256
from io import BytesIO
import re
from zipfile import BadZipFile

from PIL import Image

from tutoros.subject_packs import active_pack


def figure(db_path, payload, block, *, subject_id=None):
    subject = subject_id or payload.get("subject_id")
    if not subject or payload.get("subject_id", subject) != subject:
        raise ValueError("题图学科缺失或与当前试卷不符。")
    asset_id = block.get("asset_id")
    if not isinstance(asset_id, str) or not asset_id:
        raise ValueError("缺少题图资产编号。")
    if block.get("storage") == "subject_library":
        from tutoros.subject_library import get_asset
        raw = get_asset(db_path, subject, asset_id)["image"]
    else:
        if block.get("storage", "pack") != "pack" or not payload.get("asset_pack"):
            raise ValueError("缺少题图的学科包版本。")
        pack = active_pack(db_path, subject, reference=payload["asset_pack"])
        entry = pack and pack.manifest.get("assets", {}).get(asset_id)
        if not entry:
            raise ValueError("这道题的图形资产已缺失。")
        try:
            raw = pack.read(entry["path"])
        except (BadZipFile, KeyError, OSError) as exc:
            raise ValueError("学科包题图缺失或损坏。") from exc
    try:
        with Image.open(BytesIO(raw)) as image:
            image.verify()
        with Image.open(BytesIO(raw)) as image:
            image.load()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("题图损坏，无法读取图片。") from exc
    return raw


_PROOF_SPLIT_RE = re.compile(r"(?:求证|证明|试说明|判断|探究)[^。！？\n]*")
_PERP_PAIR_RE = re.compile(r"([A-Z]{2})\s*(?:\\perp|⊥|垂直于?)\s*([A-Z]{2})")
_ANGLE_90_RE = re.compile(r"(?:\\angle|∠)\s*([A-Z]{3})\s*=\s*90")
_PARALLEL_PAIR_RE = re.compile(r"([A-Z]{2})\s*(?://|∥|\\parallel|平行于?)\s*([A-Z]{2})")
_EQUAL_PAIR_RE = re.compile(r"([A-Z]{2})\s*=\s*([A-Z]{2})(?![A-Z0-9])")


def _extract_group_pairs(raw_groups):
    pairs = set()
    for entry in raw_groups or ():
        if isinstance(entry, dict) and entry.get("edge"):
            toks = re.findall(r"[A-Z][0-9']?", str(entry["edge"]))
            if len(toks) == 2:
                pairs.add(tuple(sorted(toks)))
        elif isinstance(entry, (list, tuple)):
            segs = [tuple(sorted(re.findall(r"[A-Z][0-9']?", str(e)))) for e in entry]
            segs = [s for s in segs if len(s) == 2]
            for i in range(len(segs)):
                for j in range(i + 1, len(segs)):
                    pairs.add(tuple(sorted((segs[i], segs[j]))))
    return pairs


def validate_diagram_contract(spec, alt="", *, stem="", answers=None):
    """Reject diagram specs or alt text that leak pending proof targets or answers."""
    if not isinstance(spec, dict):
        return
    plain_stem = str(stem or "").replace("$", "")
    proof_clauses = _PROOF_SPLIT_RE.findall(plain_stem)
    if proof_clauses:
        proof_tail = "；".join(proof_clauses)
        marked_right = set()
        for ang in spec.get("right_angles") or ():
            toks = re.findall(r"[A-Z][0-9']?", str(ang))
            if len(toks) == 3:
                marked_right.add((toks[1], tuple(sorted((toks[0], toks[2])))))
                marked_right.add(toks[1])
        if spec.get("right_angle"):
            marked_right.add(str(spec["right_angle"]).strip())
        for mark in spec.get("angle_labels") or ():
            if isinstance(mark, dict) and str(mark.get("text", "")).strip() in {"90°", "90"}:
                toks = re.findall(r"[A-Z][0-9']?", str(mark.get("angle", "")))
                if len(toks) == 3:
                    marked_right.add((toks[1], tuple(sorted((toks[0], toks[2])))))
                    marked_right.add(toks[1])
        for m in _ANGLE_90_RE.finditer(proof_tail):
            ang = m.group(1)
            key = (ang[1], tuple(sorted((ang[0], ang[2]))))
            if key in marked_right or ang[1] in marked_right:
                raise ValueError(f"题图不得提前标出待证直角 ∠{ang}=90°。")
        for m in _PERP_PAIR_RE.finditer(proof_tail):
            s1, s2 = m.group(1), m.group(2)
            shared = set(s1) & set(s2)
            if len(shared) == 1:
                v = next(iter(shared))
                other = tuple(sorted([c for c in s1 + s2 if c != v]))
                if len(other) == 2 and ((v, other) in marked_right or v in marked_right):
                    raise ValueError(f"题图不得提前标出待证垂直 {s1}⊥{s2}。")

        marked_parallel = _extract_group_pairs(spec.get("parallel_segments"))
        for m in _PARALLEL_PAIR_RE.finditer(proof_tail):
            pair = tuple(sorted((tuple(sorted(m.group(1))), tuple(sorted(m.group(2))))))
            if pair in marked_parallel:
                raise ValueError(f"题图不得提前标出待证平行 {m.group(1)}∥{m.group(2)}。")

        marked_equal = _extract_group_pairs(spec.get("equal_segments"))
        for m in _EQUAL_PAIR_RE.finditer(proof_tail):
            pair = tuple(sorted((tuple(sorted(m.group(1))), tuple(sorted(m.group(2))))))
            if pair in marked_equal:
                raise ValueError(f"题图不得提前标出待证等长 {m.group(1)}={m.group(2)}。")

    if answers:
        norm_stem = re.sub(r"\s+", "", plain_stem)
        ans_values = set()
        for ans in answers:
            cleaned = re.sub(r"[\s$]+", "", str(ans or ""))
            if cleaned and not re.fullmatch(r"[A-D]", cleaned):
                ans_values.add(cleaned)
        if ans_values:
            for mark in spec.get("edge_labels") or ():
                if isinstance(mark, dict):
                    txt = re.sub(r"[\s$]+", "", str(mark.get("text", "")))
                    if txt in ans_values and txt not in norm_stem:
                        raise ValueError(f"题图标注 {mark.get('text')} 泄露了待求答案。")


def sanitize_diagram_contract(spec, *, stem="", answers=None):
    """Return a cleaned copy of spec with pending-proof or answer-leaking marks stripped."""
    if not isinstance(spec, dict):
        return spec
    cleaned = dict(spec)
    plain_stem = str(stem or "").replace("$", "")
    proof_clauses = _PROOF_SPLIT_RE.findall(plain_stem)
    if proof_clauses:
        proof_tail = "；".join(proof_clauses)
        forbidden_right_keys = set()
        forbidden_right_verts = set()
        for m in _ANGLE_90_RE.finditer(proof_tail):
            ang = m.group(1)
            forbidden_right_keys.add((ang[1], tuple(sorted((ang[0], ang[2])))))
            forbidden_right_verts.add(ang[1])
        for m in _PERP_PAIR_RE.finditer(proof_tail):
            s1, s2 = m.group(1), m.group(2)
            shared = set(s1) & set(s2)
            if len(shared) == 1:
                v = next(iter(shared))
                other = tuple(sorted([c for c in s1 + s2 if c != v]))
                if len(other) == 2:
                    forbidden_right_keys.add((v, other))
                    forbidden_right_verts.add(v)
        if forbidden_right_keys or forbidden_right_verts:
            if cleaned.get("right_angles"):
                kept = []
                for ang in cleaned["right_angles"]:
                    toks = re.findall(r"[A-Z][0-9']?", str(ang))
                    if len(toks) == 3 and ((toks[1], tuple(sorted((toks[0], toks[2])))) in forbidden_right_keys or toks[1] in forbidden_right_verts):
                        continue
                    kept.append(ang)
                cleaned["right_angles"] = kept
            if cleaned.get("right_angle") and str(cleaned["right_angle"]).strip() in forbidden_right_verts:
                cleaned.pop("right_angle", None)
            if cleaned.get("angle_labels"):
                kept = []
                for mark in cleaned["angle_labels"]:
                    if isinstance(mark, dict) and str(mark.get("text", "")).strip() in {"90°", "90"}:
                        toks = re.findall(r"[A-Z][0-9']?", str(mark.get("angle", "")))
                        if len(toks) == 3 and ((toks[1], tuple(sorted((toks[0], toks[2])))) in forbidden_right_keys or toks[1] in forbidden_right_verts):
                            continue
                    kept.append(mark)
                cleaned["angle_labels"] = kept

        forbidden_para = {
            tuple(sorted((tuple(sorted(m.group(1))), tuple(sorted(m.group(2))))))
            for m in _PARALLEL_PAIR_RE.finditer(proof_tail)
        }
        if forbidden_para and cleaned.get("parallel_segments"):
            kept = []
            for grp in cleaned["parallel_segments"]:
                if not (_extract_group_pairs([grp]) & forbidden_para):
                    kept.append(grp)
            cleaned["parallel_segments"] = kept

        forbidden_eq = {
            tuple(sorted((tuple(sorted(m.group(1))), tuple(sorted(m.group(2))))))
            for m in _EQUAL_PAIR_RE.finditer(proof_tail)
        }
        if forbidden_eq and cleaned.get("equal_segments"):
            kept = []
            for grp in cleaned["equal_segments"]:
                if not (_extract_group_pairs([grp]) & forbidden_eq):
                    kept.append(grp)
            cleaned["equal_segments"] = kept

    if answers and cleaned.get("edge_labels"):
        norm_stem = re.sub(r"\s+", "", plain_stem)
        ans_values = set()
        for ans in answers:
            val = re.sub(r"[\s$]+", "", str(ans or ""))
            if val and not re.fullmatch(r"[A-D]", val):
                ans_values.add(val)
        if ans_values:
            raw_edges = cleaned["edge_labels"]
            if isinstance(raw_edges, dict):
                cleaned["edge_labels"] = {
                    k: v for k, v in raw_edges.items()
                    if not (re.sub(r"[\s$]+", "", str(v)) in ans_values and re.sub(r"[\s$]+", "", str(v)) not in norm_stem)
                }
            elif isinstance(raw_edges, list):
                cleaned["edge_labels"] = [
                    m for m in raw_edges
                    if not (
                        isinstance(m, dict)
                        and re.sub(r"[\s$]+", "", str(m.get("text", m.get("label", "")))) in ans_values
                        and re.sub(r"[\s$]+", "", str(m.get("text", m.get("label", "")))) not in norm_stem
                    )
                ]
    return cleaned


def bind(db, subject, payload, source, *, sanitize=False):
    """Only explicit image blocks or a fresh declaration can place a figure."""
    from tutoros.subject_diagrams import render
    from tutoros.subject_library import image_block, save_asset

    data = source.get("payload") if isinstance(source.get("payload"), dict) else {}
    content = data.get("content") or source.get("content") or []
    images = [dict(b) for b in content if isinstance(b, dict) and b.get("type") == "image"] \
        if isinstance(content, list) else []
    draft = payload.get("diagram_draft") or source.get("diagram_draft") or data.get("diagram_draft")
    if not draft and source.get("diagram") is not None:
        draft = {"spec": source["diagram"], "alt": source.get("diagram_alt")}
    if not images and not draft:
        return
    if data.get("subject_id", source.get("subject_id", subject)) != subject:
        raise ValueError("题图学科与当前试卷不符。")
    payload["subject_id"] = subject
    if images:
        pack = data.get("asset_pack") or source.get("asset_pack")
        if pack:
            payload["asset_pack"] = pack
    else:
        if not isinstance(draft, dict) or "spec" not in draft:
            raise ValueError("题图声明缺少绘图规格。")
        alt = str(draft.get("alt") or "题图").strip() or "题图"
        stem_text = str(source.get("stem") or "")
        parts = source.get("parts") or payload.get("subparts") or []
        if isinstance(parts, list):
            stem_text += "\n" + "\n".join(str(p.get("text", "")) for p in parts if isinstance(p, dict))
        spec_to_use = sanitize_diagram_contract(
            draft["spec"], stem=stem_text, answers=source.get("answers")
        ) if sanitize else draft["spec"]
        validate_diagram_contract(
            spec_to_use,
            alt,
            stem=stem_text,
            answers=source.get("answers"),
        )
        try:
            raw = render(spec_to_use)
        except (ValueError, TypeError, KeyError, IndexError, ArithmeticError, OSError) as exc:
            raise ValueError(f"题图绘制失败：{exc}") from exc
        asset_id = save_asset(db, subject, title=alt[:160], origin="AI 原创 · 声明式绘图",
                              point=None, image=raw)
        images.append(image_block(asset_id, alt))
        payload.update(diagram_spec=spec_to_use, diagram_sha256=sha256(raw).hexdigest())
    if images and db and "figure_facts" not in payload:
        from tutoros.subject_library import get_asset
        facts = []
        for block in images:
            if block.get("storage") == "subject_library" and block.get("asset_id"):
                for item in get_asset(db, subject, block["asset_id"]).get("facts") or []:
                    if item not in facts:
                        facts.append(item)
        if facts:
            payload["figure_facts"] = facts
    payload.pop("diagram_draft", None)
    existing = payload.setdefault("content", [])
    seen = {
        (b.get("storage", "pack"), b.get("asset_id"))
        for b in existing
        if isinstance(b, dict) and b.get("type") == "image"
    }
    for block in images:
        key = (block.get("storage", "pack"), block.get("asset_id"))
        if key not in seen:
            existing.append(block)
            seen.add(key)


def bind_passage(db, subject, group, rows):
    """Reuse the bank's passage snapshot, independent of each item's asset pack."""
    if not rows or not (group.get("passage") or group.get("passage_payload")):
        return
    payload = {"schema_version": 1}
    source = dict(group, payload=group.get("passage_payload") or group.get("payload"))
    bind(db, subject, payload, source)
    if payload.get("content"):
        for row in rows:
            row["passage_payload"] = payload


def passage_payload(first):
    if first and (first.get("passage_id") or first.get("passage_payload")):
        return first.get("passage_payload") or {}
    return {}
