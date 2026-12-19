from collections import Counter, defaultdict
import json
import re
from dataclasses import dataclass, field

from ortools.sat.python import cp_model

from backend.app.schemas.paper_engine import (
    DifficultyBin,
    FallbackDiagnostic,
    PaperAssembleResponse,
    PaperHealthReport,
    RadarMetric,
)
from backend.app.services.paper_store import connection

SCALE = 1000


@dataclass
class ExamUnit:
    ids: list = field(default_factory=list)
    types: Counter = field(default_factory=Counter)
    weights: Counter = field(default_factory=Counter)
    difficulties: list = field(default_factory=list)
    duration: int = 0
    historical: int = 0


def outside_source_filters(conn, bp):
    if not (bp.grade or bp.edition):
        return set()
    mapping = conn.execute("select 1 from sqlite_master where type='table' and name='a1_question_source_mapping'").fetchone()
    source = "a1_question_source_mapping" if mapping else "(select null question_id,null source_grade,null source_book where 0)"
    excluded = set()
    rows = conn.execute(f"""select q.id,mat.grade,s.source_grade,s.source_book,mat.title,mat.file_name,
        json_extract(case when json_valid(q.payload) then q.payload end,'$.textbook_edition'),
        json_extract(case when json_valid(q.verify_info) then q.verify_info end,'$.textbook_edition'),
        json_extract(case when json_valid(q.verify_info) then q.verify_info end,'$.source.publisher'),
        json_extract(case when json_valid(q.verify_info) then q.verify_info end,'$.book_code')
        from questions q left join materials mat on mat.id=q.material_id
        left join {source} s on s.question_id=q.id where coalesce(q.subject_id,'english')=?""", (bp.subject_id,))
    grades = {"7年级":"七年级","8年级":"八年级","9年级":"九年级"}
    grades.update({value:value for value in tuple(grades.values())})
    years = {"七年级": 7, "八年级": 8, "九年级": 9}
    publishers = {"浙教版":"浙江教育出版社","人教版":"人民教育出版社","外研版":"外语教学与研究出版社"}
    for qid, grade, source_grade, book, title, filename, payload_edition, verified_edition, publisher, book_code in rows:
        grade_signals = {grades[value] for value in (grade, f"{source_grade}年级" if book else None) if value in grades}
        if book_code in ("7A","7B","8A","8B","9A","9B"):
            grade_signals.add(grades[f"{book_code[0]}年级"])
        category = next(iter(grade_signals)) if len(grade_signals)==1 else "未知年级"
        if source_grade == 9 and not book:
            category = "毕业总复习"
        editions = {edition for edition,full_name in publishers.items()
                    if edition in (payload_edition,verified_edition,publisher) or full_name == publisher or
                    edition in (title or "") or edition in (filename or "")}
        if bp.grade in years and not bp.strict_filters:
            # Review can use earlier material. Missing labels alone do not prove a mismatch.
            outside_grade = category == "毕业总复习" or any(years[g] > years[bp.grade] for g in grade_signals)
        else:
            outside_grade = bp.grade and bp.grade != category
        outside_edition = bp.edition and (bp.strict_filters or editions) and editions != {bp.edition}
        if outside_grade or outside_edition:
            excluded.add(qid)
    return excluded


def paper_scope_exclusions(conn, spec):
    """Filter source evidence before ranking. load_candidates excludes a whole unit on any hit."""
    def year(value):
        value = str(value or "").replace("初一", "七").replace("初二", "八").replace("初三", "九")
        m = re.match(r"([789七八九])", value.translate(str.maketrans("七八九", "789")))
        return int(m[1]) if m else None

    def term(value):
        m = re.search(r"[上下AB]", str(value or ""))
        return (1 if m[0] in "上A" else 2) if m else None

    target, semester = year(spec.get("grade")), term(spec.get("semester"))
    edition, strict = spec.get("edition"), spec.get("strict_scope")
    if not (target or semester or edition):
        return set()
    mapping = conn.execute("SELECT 1 FROM sqlite_master WHERE name='a1_question_source_mapping'").fetchone()
    source = "a1_question_source_mapping" if mapping else "(SELECT NULL question_id,NULL source_grade,NULL source_book WHERE 0)"
    blocked, unknown = set(), set()
    for qid, grade, pgrade, sg, book, payload, info, title in conn.execute(f"""
        SELECT q.id,m.grade,pm.grade,s.source_grade,s.source_book,q.payload,q.verify_info,m.title
        FROM questions q LEFT JOIN materials m ON m.id=q.material_id
        LEFT JOIN passages p ON p.id=q.passage_id LEFT JOIN materials pm ON pm.id=p.material_id
        LEFT JOIN {source} s ON s.question_id=q.id WHERE q.subject_id=? AND q.archived=0""", (spec["subject_id"],)):
        data = []
        for value in (payload, info):
            try:
                decoded = json.loads(value or "{}")
            except ValueError:
                continue
            if isinstance(decoded, dict):
                data.append(decoded)
        signals = [grade, pgrade, sg, book, *(d.get(k) for d in data for k in ("grade", "recommended_grade", "book_code"))]
        years = set(filter(None, map(year, signals)))
        terms = set(filter(None, map(term, [*signals, *(d.get("semester") for d in data)])))
        editions = {d.get("textbook_edition") or d.get("edition") for d in data} - {None, ""}
        publishers = {"浙江教育出版社": "浙教版", "人民教育出版社": "人教版", "外语教学与研究出版社": "外研版"}
        for d in data:
            source_info = d.get("source")
            if isinstance(source_info, dict) and source_info.get("publisher") in publishers:
                editions.add(publishers[source_info["publisher"]])
        editions.update(re.findall(r"人教版|浙教版|外研版", title or ""))
        if target and not years:
            unknown.add(qid)
        if (target and (any(y > target for y in years) or strict and years != {target})
                or semester and (not years or not target or target in years)
                and (any(s > semester for s in terms) or strict and terms != {semester})
                or edition and (editions or strict) and editions != {edition}):
            blocked.add(qid)
    spec["unknown_grade_count"] = len(unknown)
    return blocked


def load_candidates(conn, bp, days):
    blocked = set(bp.exclude_question_ids) | outside_source_filters(conn, bp)
    if bp.strict_filters:
        blocked.update(row[0] for row in conn.execute("""
            WITH broken AS (
              SELECT q.passage_id FROM questions q JOIN passages p ON p.id=q.passage_id
              WHERE coalesce(q.subject_id,'english')=?
              GROUP BY q.passage_id
              HAVING (min(trim(coalesce(p.body,'')))='' AND min(trim(coalesce(p.payload,'')))='') OR (count(q.no)>0 AND
                (count(DISTINCT q.no)<>count(*) OR max(q.no)-min(q.no)+1<>count(*)))
            )
            SELECT q.id FROM questions q WHERE coalesce(q.subject_id,'english')=? AND (
              q.passage_id IN broken OR q.answers IN ('[]','') OR
              (q.passage_id IS NULL AND q.qtype IN ('reading','cloze')) OR
              (trim(q.stem)='' AND coalesce(q.payload,'')=''))
            """, (bp.subject_id, bp.subject_id)))
    if bp.point_ids:
        blocked.update(row[0] for row in conn.execute("""
            SELECT q.id FROM questions q WHERE coalesce(q.subject_id,'english')=? AND NOT EXISTS
            (SELECT 1 FROM question_points p WHERE p.question_id=q.id AND p.point_id IN (SELECT value FROM json_each(?)))
            """,(bp.subject_id,json.dumps(bp.point_ids))))
    if bp.student_id is not None and days:
        params = {"student": bp.student_id, "cutoff": f"-{days} days"}
        blocked.update(
            r[0]
            for r in conn.execute(
                """
            SELECT question_id FROM student_question_history
            WHERE student_id=:student AND used_on >= date('now','localtime',:cutoff)
            UNION SELECT question_id FROM attempts
            WHERE student_id=:student AND happened_on >= date('now','localtime',:cutoff)
            UNION SELECT q.question_id FROM paper_questions q JOIN papers p ON p.id=q.paper_id
            JOIN sessions s ON s.id=p.session_id JOIN session_students x ON x.session_id=s.id
            WHERE x.student_id=:student AND s.archived=0 AND s.status IN ('recorded','reported')
              AND s.session_date >= date('now','localtime',:cutoff)
              AND NOT EXISTS (SELECT 1 FROM paper_question_students ps
                              WHERE ps.paper_id=q.paper_id AND ps.student_id<>:student)""",
                params,
            )
        )
    grouped = defaultdict(ExamUnit)
    for qid, group, passage, kind, difficulty, duration, eligible, historical in conn.execute(
        """
        SELECT q.id,m.unit_group_id,q.passage_id,
            CASE WHEN :split_fill AND coalesce(m.question_type,q.qtype)='fill' THEN CASE
              WHEN p.kind='grammar' OR EXISTS(SELECT 1 FROM question_points k WHERE k.question_id=q.id AND k.point_id LIKE 'Q02.%') THEN 'grammar'
              WHEN EXISTS(SELECT 1 FROM question_points k WHERE k.question_id=q.id AND k.point_id LIKE 'Q03.%') THEN 'vocabulary'
              ELSE :remaining_fill END ELSE coalesce(m.question_type,q.qtype) END,
            coalesce(m.difficulty,(q.difficulty-1)*0.5),coalesce(m.duration_min,1.0),
            q.archived=0 AND coalesce(mat.status,'') <> 'incomplete' AND coalesce(pm.status,'') <> 'incomplete'
              AND coalesce(json_extract(CASE WHEN json_valid(q.verify_info) THEN q.verify_info END,
                                        '$.origin'),'') <> 'paper_candidate'
              AND (q.trust IN ('printed','teacher','ai_verified')
              OR (:ai_ready AND q.trust='unverified' AND q.source_kind='ai_original'
                  AND coalesce(json_extract(CASE WHEN json_valid(q.verify_info) THEN q.verify_info END,
                                            '$.local_check_status'),'') IN ('','passed','undetermined','ai_local_checked','ai_local_unverified'))),
            q.trust='unverified'
        FROM questions q LEFT JOIN question_metadata m ON q.id=m.question_id
        LEFT JOIN passages p ON p.id=q.passage_id
        LEFT JOIN materials mat ON mat.id=q.material_id LEFT JOIN materials pm ON pm.id=p.material_id
        WHERE coalesce(q.subject_id,'english')=:subject ORDER BY q.id""",
        {"subject":bp.subject_id,
         "ai_ready":bp.subject_id != "english" if bp.include_ai_ready is None else bp.include_ai_ready,
         "split_fill":bp.subject_id=="english" and bool({"grammar","vocabulary","other_fill"} & bp.quotas.keys()),
         "remaining_fill":"other_fill" if "other_fill" in bp.quotas else "fill"},
    ):
        key = ("group", group) if group else ("passage", passage) if passage else ("id", qid)
        if bp.strict_filters and passage:
            key = ("passage", passage)
        unit = grouped[key]
        unit.ids.append(qid)
        unit.types[kind] += 1
        unit.difficulties.append(round(difficulty * SCALE))
        unit.duration += round(duration * SCALE)
        unit.historical += historical
        if not eligible:
            blocked.add(qid)
    units = [
        u
        for u in grouped.values()
        if blocked.isdisjoint(u.ids) and all(bp.quotas.get(k, 0) >= n for k, n in u.types.items())
    ]
    mapping = {qid: i for i, u in enumerate(units) for qid in u.ids}
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS candidate(question_id INTEGER PRIMARY KEY)")
    conn.execute("DELETE FROM candidate")
    conn.executemany("INSERT INTO candidate VALUES(?)", ((qid,) for qid in mapping))
    if bp.kp_targets:
        for qid, kp, weight in conn.execute("""
            SELECT w.question_id,w.kp_id,w.weight FROM candidate JOIN question_kp_weights w USING(question_id)
            UNION ALL SELECT p.question_id,p.point_id,1 FROM candidate JOIN question_points p USING(question_id)
            WHERE NOT EXISTS (SELECT 1 FROM question_kp_weights w
                              WHERE w.question_id=p.question_id AND w.kp_id=p.point_id)"""):
            if kp in bp.kp_targets:
                units[mapping[qid]].weights[kp] += round(weight * SCALE)
    edges = set()
    pair_count = 0
    for a, b in conn.execute("""SELECT DISTINCT unit_a_id,unit_b_id FROM candidate a
        JOIN effective_question_conflicts p ON a.question_id=p.unit_a_id JOIN candidate b ON b.question_id=p.unit_b_id"""):
        edges.add(tuple(sorted((mapping[a], mapping[b]))))
        pair_count += 1
    return units, edges, pair_count


def solve(units, edges, bp, tolerance, partial):
    model = cp_model.CpModel()
    # Units with identical coefficients and no conflict are interchangeable.
    # A quota bounds how many copies can ever participate in a feasible paper.
    protected = {i for pair in edges for i in pair}
    keep = set(bp.keep_question_ids)
    pinned = {i for i,u in enumerate(units) if not keep.isdisjoint(u.ids)}
    if keep.difference(qid for i in pinned for qid in units[i].ids):
        return "INFEASIBLE", [], 0
    protected.update(pinned)
    repetitions = Counter()
    active = {}
    for i, u in enumerate(units):
        key = (
            tuple(sorted(u.types.items())),
            tuple(sorted(u.weights.items())),
            sum(u.difficulties),
            u.duration,
            u.historical,
        )
        if i not in protected:
            repetitions[key] += 1
            if repetitions[key] > min(bp.quotas[k] // n for k, n in u.types.items()):
                continue
        active[i] = model.new_bool_var(f"unit_{i}")
        if i in pinned:
            model.add(active[i] == 1)
    count = sum(len(units[i].ids) * x for i, x in active.items())
    for kind, quota in bp.quotas.items():
        expr = sum(units[i].types[kind] * x for i, x in active.items() if kind in units[i].types)
        model.add(expr <= quota if partial else expr == quota)
    for a, b in edges:
        model.add(active[a] + active[b] <= 1)
    penalties = []
    bound = 0

    def deviation(name, maximum, weight, *expressions, divisor=1):
        nonlocal bound
        slack = model.new_int_var(0, maximum, name)
        for expression in expressions:
            model.add(slack * divisor >= expression)
        penalties.append(weight * slack)
        bound += maximum * weight

    for kp, target in bp.kp_targets.items():
        achieved = sum(units[i].weights[kp] * x for i, x in active.items() if kp in units[i].weights)
        target = round(target * SCALE)
        deviation(kp, target, 50, target - achieved)
    difficulty = sum(sum(units[i].difficulties) * x for i, x in active.items())
    total = sum(bp.quotas.values())
    deviation(
        "difficulty",
        SCALE,
        20,
        round((bp.target_difficulty - tolerance) * SCALE) * count - difficulty,
        difficulty - round((bp.target_difficulty + tolerance) * SCALE) * count,
        divisor=max(1, total),
    )
    duration = sum(units[i].duration * x for i, x in active.items())
    target = round(bp.target_duration_min * SCALE)
    # Upper bound from the largest possible selected durations.
    duration_bound = max(target, sum(sorted((units[i].duration for i in active), reverse=True)[:total]))
    deviation("duration", duration_bound, 2, duration - target, target - duration)
    # Fill required slots first, prefer trusted stock next, then optimize the soft targets.
    if any(units[i].historical for i in active):
        historical = sum(units[i].historical * x for i, x in active.items())
        penalties.append((bound + 1) * historical)
        bound += (bound + 1) * total
    model.minimize(sum(penalties) - ((bound + 1) * count if partial else 0))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = bp.max_time_in_seconds
    solver.parameters.num_workers = 4
    status = solver.solve(model)
    if status == cp_model.MODEL_INVALID:
        raise ValueError("蓝图数值超出求解范围。" + model.validate())
    picked = (
        [units[i] for i, x in active.items() if solver.value(x)]
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
        else []
    )
    return solver.status_name(status), picked, solver.wall_time * 1000


class CPSATPaperSolver:
    def __init__(self, database):
        self.database = database

    def assemble(self, bp):
        elapsed = 0
        summary = []
        initial_quota = {}
        initial_kp = {}
        with connection(self.database) as conn:
            conn.execute("BEGIN")
            for stage in ((0, 2) if bp.strict_filters else range(3)):
                days = bp.exclude_days if stage == 0 else bp.exclude_days // 3
                if stage < 2:
                    units, edges, pair_count = load_candidates(conn, bp, days)
                tolerance = bp.difficulty_tolerance + (0.08 if stage and not bp.strict_filters else 0)
                status, selected, ms = solve(units, edges, bp, tolerance, stage == 2)
                elapsed += ms
                if status != "INFEASIBLE" or stage == 2:
                    break
                if stage == 0:
                    initial_quota = {k: n - sum(u.types[k] for u in units) for k, n in bp.quotas.items()}
                    initial_quota = {k: n for k, n in initial_quota.items() if n > 0}
                    initial_kp = {
                        k: n - sum(u.weights[k] for u in units) / SCALE for k, n in bp.kp_targets.items()
                    }
                    initial_kp = {k: n for k, n in initial_kp.items() if n > 0}
                    summary.extend(f"{k} 库存缺 {n} 题" for k, n in initial_quota.items())
                    summary.extend(f"考点 {k} 权重缺 {n:g}" for k, n in initial_kp.items())
                    if not initial_quota:
                        summary.append("整组题量与互斥约束无法同时满足指定配额")
                    if bp.strict_filters:
                        summary.append("保留排重天数和题组约束，列出缺题")
                    else:
                        summary.append(f"近期排除从 {bp.exclude_days} 天缩到 {days // 3} 天，难度容差增加 0.08")
                else:
                    summary.append("已放宽题型配额，保留整组和互斥约束")
            chosen_ids = [qid for unit in selected for qid in unit.ids]
            statuses = dict(conn.execute("""SELECT id, json_extract(CASE WHEN json_valid(verify_info) THEN verify_info END,'$.local_check_status')
                FROM questions WHERE trust='unverified' AND id IN (SELECT value FROM json_each(?))""",
                (json.dumps(chosen_ids),)))
            ai_ready = list(statuses)
            unverified = [qid for qid, state in statuses.items() if state not in ('passed','ai_local_checked')]
        counts = Counter()
        kp = Counter()
        hist = [0] * 5
        ids = []
        duration = 0
        for unit in selected:
            ids.extend(unit.ids)
            counts.update(unit.types)
            kp.update(unit.weights)
            duration += unit.duration
            for d in unit.difficulties:
                hist[min(4, d * 5 // SCALE)] += 1
        timeout = status == "UNKNOWN"
        if timeout:
            summary.append("求解超时，尚未找到可行卷，未证明无解")
        elif stage == 2:
            summary.extend(f"{k} 实际缺 {n - counts[k]} 题" for k, n in bp.quotas.items() if n > counts[k])
        if ids:
            mean = sum(sum(u.difficulties) for u in selected) / (SCALE * len(ids))
            delta = abs(mean - bp.target_difficulty)
            if delta > bp.difficulty_tolerance + 1e-9:
                summary.append(
                    f"实际平均难度 {mean:.3f}，目标 {bp.target_difficulty:.3f}，"
                    f"偏差 {delta:.3f} 超出原容差 {bp.difficulty_tolerance:g}；"
                    + (
                        "配额可行，保留难度软目标的偏差"
                        if stage == 0
                        else f"初始配额不可行，难度容差放宽至 {tolerance:g}，"
                        + ("已在放宽范围内" if delta <= tolerance + 1e-9 else "仍有偏差，保留可用题")
                    )
                )
        return PaperAssembleResponse(
            status="TIMEOUT" if timeout else "PARTIAL" if stage == 2 else "COMPLETE",
            question_ids=ids,
            ai_ready_ids=ai_ready, ai_unverified_ids=unverified,
            remaining={k:n-counts[k] for k,n in bp.quotas.items() if n>counts[k]},
            report=PaperHealthReport(
                kp_radar=[
                    RadarMetric(kp_id=k, target=n, actual=kp[k] / SCALE) for k, n in bp.kp_targets.items()
                ],
                difficulty_histogram=[
                    DifficultyBin(lower=i / 5, upper=(i + 1) / 5, count=n) for i, n in enumerate(hist)
                ],
                estimated_duration_min=duration / SCALE,
                conflict_pair_count=pair_count,
                solve_time_ms=elapsed,
            ),
            diagnostic=FallbackDiagnostic(
                triggered=stage > 0,
                stage=("PASS_0", "PASS_1_RELAXED", "PASS_2_PARTIAL")[stage],
                solver_status=status,
                quota_shortfalls=initial_quota,
                kp_shortfalls=initial_kp,
                human_summary="；".join(summary) if summary else "已按指定配额完成组卷。",
            ),
        )
