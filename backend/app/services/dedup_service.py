import math
import json
import os
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from itertools import combinations
from pathlib import Path
from threading import RLock

import numpy as np
from model2vec import StaticModel
from semhash import SemHash
from vicinity import Backend

from backend.app.schemas.paper_engine import DedupCheckResponse, SimilarMatch
from backend.app.services.paper_store import connection
from tutoros.teaching import RecordConflictError


def bank_rows(conn, subject):
    return conn.execute(
        """SELECT q.id,q.stem,q.options,coalesce(p.body,'') FROM questions q
           LEFT JOIN passages p ON p.id=q.passage_id WHERE q.archived=0
           AND coalesce(q.subject_id,'english')=? ORDER BY q.id""",
        (subject,),
    ).fetchall()


@dataclass(frozen=True)
class Normalized:
    canonical_text: str
    exact_sha256: str
    token_count: int
    context: str
    cues: tuple


def clean(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    text = re.sub(r"_{2,}(?:blank_{2,})?|\(\s*\)|\[\s*\]|＿+|…{2,}", " __BLANK__ ", text)
    # Keep numeric values and operators distinct even when used in English stems.
    return " ".join(re.findall(r"__BLANK__|\d+(?:\.\d+)+|[^\W_]+|[=+*/<>≤≥≠×÷−]|-(?=\s*\d)", text))


@lru_cache(maxsize=4096)
def passage_words(text):
    """Count English words in the passage, excluding numbered slots and teacher cues."""
    text = unicodedata.normalize("NFKC", text).lower().replace("’", "'")
    text = re.sub(r"\[\s*(?:[0-9]+|n)\s*\]", " ", text)
    text = re.sub(r"\([^()]*[\u3400-\u9fff][^()]*\)", " ", text)
    return Counter(re.findall(r"[a-z]+(?:'[a-z]+)*", text))


class PassageSimilarity:
    """Smoothed IDF over distinct normalized passages from the active bank and package."""

    def __init__(self, passages):
        documents = {tuple(sorted(passage_words(text).items())) for text in passages}
        frequencies = Counter(word for document in documents for word, _ in document)
        self.idf = {w: 1 + math.log((1 + len(documents)) / (1 + df))
                    for w, df in frequencies.items()}

    def compare(self, left, right, semantic_score):
        a, b = passage_words(left), passage_words(right)
        def norm(words):
            return math.sqrt(sum((n * self.idf[w]) ** 2 for w, n in words.items()))
        denominator = norm(a) * norm(b)
        cosine = sum(n * b[w] * self.idf[w] ** 2 for w, n in a.items()) / denominator if denominator else 0.0
        return cosine, semantic_score >= 0.85 and cosine >= 0.45


@lru_cache(maxsize=2)
def load_model(location):
    return StaticModel.from_pretrained(location)


class PaperEncoder:
    """Give each written word a vote alongside the native whole-text embedding."""

    def __init__(self, model):
        self.model = model

    def encode(self, texts):
        native = self.model.encode(texts, normalize=True)
        tokens = [text.split() for text in texts]
        words = list(dict.fromkeys(word for row in tokens for word in row))
        lookup = dict(zip(words, self.model.encode(words, normalize=True)))
        pooled = native.copy()
        for i, row in enumerate(tokens):
            if len(row) >= 10:
                vector = np.mean([lookup[word] for word in row], axis=0)
                norm = np.linalg.norm(vector)
                if norm:
                    pooled[i] = vector / norm
        return np.concatenate((native, pooled), axis=1) / np.sqrt(np.float32(2))


class QuestionDeduplicator:
    def __init__(self, records=(), *, lazy=False):
        self.lock = RLock()
        self._word_vector = lru_cache(maxsize=4096)(self._encode_word)
        self.records = {}
        self.exact = defaultdict(set)
        self.pending = {}
        self.index = None
        self.needs_build = lazy
        for row in records:
            self._store(*row)
        if not lazy:
            self._rebuild()

    @staticmethod
    def normalize_for_dedup(stem, options=(), passage=""):
        stem = unicodedata.normalize("NFKC", stem).strip()
        number = r"(?:第\s*)?\d+\s*(?:题\s*[:：]?|[.、:)](?!\d))"
        instruction = r"(?:请填空|填空题|单项选择题)[:：。]"
        stem = re.sub(rf"^(?:(?:{number}|{instruction})\s*)+", "", stem)
        parts = [clean(stem)]
        parts.extend(sorted(clean(re.sub(r"^\s*[A-H][.)、．:]\s*", "", option)) for option in options))
        text = " | ".join(parts)
        count = len(re.findall(r"\b[a-z]+\b", text.replace("__BLANK__", "")))
        cues = tuple(clean(cue) for cue in re.findall(r"_{2,}\s*[(（]([^()（）]+)[)）]", stem))
        context = " ".join(unicodedata.normalize("NFKC", passage).split())
        context = sha256(context.encode()).hexdigest() if context else ""
        identity = context + "\0" + text if context else text
        return Normalized(text, sha256(identity.encode()).hexdigest(), count, context, cues)

    @property
    def model(self):
        local = Path(sys.prefix) / "potion-base-8M"
        return PaperEncoder(
            load_model(os.environ.get("TUTOROS_SEMHASH_MODEL_PATH") or (str(local) if local.is_dir() else "minishlab/potion-base-8M"))
        )

    def _compatible(self, left, right, score, threshold):
        length = min(left.token_count, right.token_count)
        if length < 6 or score < (max(0.92, threshold) if length < 10 else threshold):
            return False
        # A changed option set or explicit cloze cue can change the assessed word.
        l_stem, *l_opts = left.canonical_text.split(" | ")
        r_stem, *r_opts = right.canonical_text.split(" | ")
        if left.context != right.context or l_opts != r_opts or left.cues != right.cues:
            return False
        if re.findall(r"\d+(?:\.\d+)?", l_stem) != re.findall(r"\d+(?:\.\d+)?", r_stem):
            return False
        if l_stem != r_stem and sorted(l_stem.split()) == sorted(r_stem.split()):
            return False
        if length >= 10 and l_stem != r_stem:
            left_words, right_words = Counter(l_stem.split()), Counter(r_stem.split())
            removed = list((left_words - right_words).elements())
            added = list((right_words - left_words).elements())
            if len(removed) == len(added) == 1:
                # With identical context, require corroboration from the changed words.
                return self._word_vector(removed[0]) @ self._word_vector(added[0]) >= 0.5
        return True

    def _encode_word(self, word):
        return self.model.model.encode(word, normalize=True)

    def _store(self, qid, stem, options, passage=""):
        entry = self.normalize_for_dedup(stem, options, passage)
        self.records[qid] = entry
        self.exact[entry.exact_sha256].add(qid)

    def _rebuild(self):
        rows = [{"qid": i, "text": r.canonical_text} for i, r in self.records.items() if r.token_count >= 6]
        index = (
            SemHash.from_records(rows, columns=["text"], model=self.model, ann_backend=Backend.BASIC)
            if rows
            else None
        )
        self.index = index
        self.needs_build = False
        self.pending.clear()

    def add_record_incremental(self, question_id, stem, options=(), passage=""):
        entry = self.normalize_for_dedup(stem, options, passage)
        with self.lock:
            if question_id in self.records:
                raise ValueError("增量索引需要新的题号。")
            view = entry.canonical_text
            vector = self.model.encode([view])[0] if entry.token_count >= 6 else None
            self._store(question_id, stem, options, passage)
            self.pending[question_id] = vector
            if len(self.pending) >= 50:
                try:
                    self._rebuild()
                except Exception:
                    del self.pending[question_id], self.records[question_id]
                    self.exact[entry.exact_sha256].discard(question_id)
                    raise

    def check_incoming(self, candidate):
        entry = self.normalize_for_dedup(candidate.stem, candidate.options, candidate.passage)
        with self.lock:
            ids = sorted(i for i in self.exact.get(entry.exact_sha256, ()) if i != candidate.question_id)
            matches = [SimilarMatch(question_id=i, score=1.0) for i in ids[:3]]
            status, reason = "PASS", "未发现相似题。"
            if matches:
                status, reason = "REJECT_EXACT", "规范化题面与已有题相同。"
            elif entry.token_count < 6:
                reason = "有效英文词少于 6 个，已跳过语义比对。"
            elif self.records:
                if self.needs_build:
                    self._rebuild()
                threshold = max(0.92, candidate.threshold) if entry.token_count < 10 else candidate.threshold
                vector = self.model.encode([entry.canonical_text])
                scores = {}
                if self.index:
                    indices, distances = self.index.index.query_threshold(vector, threshold=threshold)[0]
                    for idx, score in zip(indices, distances):
                        for record in self.index.index.items[idx]:
                            scores[record["qid"]] = float(score)
                for qid, other in self.pending.items():
                    if other is not None:
                        denom = np.linalg.norm(vector) * np.linalg.norm(other)
                        scores[qid] = float(vector[0] @ other / denom) if denom else 0
                best = sorted(scores, key=lambda i: (-scores[i], i))
                matches = [
                    SimilarMatch(question_id=i, score=min(1.0, scores[i]))
                    for i in best
                    if i != candidate.question_id and self._compatible(entry, self.records[i], scores[i], candidate.threshold)
                ][:3]
                if matches:
                    status, reason = "WARN_PARAPHRASE", "已有题面达到语义相似阈值。"
            return DedupCheckResponse(
                canonical_text=entry.canonical_text,
                exact_sha256=entry.exact_sha256,
                token_count=entry.token_count,
                status=status,
                reason=reason,
                matches=matches,
            )

    check = check_incoming

    def _semantic_edges(self, threshold):
        # SemHash groups identical model input; eligibility still depends on each
        # question's passage and cue. Expand group edges only after discovery.
        index = self.index.index
        result = self.index.self_deduplicate(threshold=threshold)
        by_id = {r["qid"]: i for i, group in enumerate(index.items) for r in group}
        known = set()
        filtered = set()
        for match in result.filtered:
            i = by_id[match.record["qid"]]
            j = by_id[match.duplicate_of["qid"]]
            if i == j:
                continue
            filtered.add(i)
            edge = (min(i, j), max(i, j))
            if edge not in known:
                known.add(edge)
                yield edge[0], edge[1], match.score

        # Two selected groups cannot directly match (exact BASIC backend).
        # Only a filtered group can have an additional neighbour. With only
        # two groups the canonical edge already exhausts the possibilities.
        if len(index.items) <= 2:
            return
        remaining = sorted(filtered)
        for start in range(0, len(remaining), 100):
            rows = remaining[start : start + 100]
            for i, (indices, scores) in zip(rows, index.query_threshold(index.vectors[rows], threshold)):
                for j, score in zip(indices, scores):
                    edge = (min(i, j), max(i, j))
                    if i != j and edge not in known:
                        known.add(edge)
                        yield edge[0], edge[1], score

    def extract_conflict_pairs(self, conn, subject_id, threshold=0.85, *, snapshot=None):
        with self.lock:
            if self.needs_build or self.pending:
                self._rebuild()
            pairs = {pair for ids in self.exact.values() for pair in combinations(sorted(ids), 2)}
            if self.index:
                groups = self.index.index.items
                for i, j, score in self._semantic_edges(threshold):
                    for left in groups[i]:
                        for right in groups[j]:
                            a, b = left["qid"], right["qid"]
                            if self._compatible(self.records[a], self.records[b], score, threshold):
                                pairs.add((min(a, b), max(a, b)))

            if snapshot is not None:
                # Readers and question imports can proceed while the model computes.
                conn.execute("BEGIN IMMEDIATE")
                if bank_rows(conn, subject_id) != snapshot:
                    raise RecordConflictError("题库在重建期间已更新，请重新建立互斥对。")
            conn.execute(
                """DELETE FROM question_conflict_pairs WHERE source='semhash' AND
                unit_a_id IN (SELECT id FROM questions WHERE coalesce(subject_id,'english')=?)""",
                (subject_id,),
            )
            inserted = conn.executemany(
                """INSERT INTO question_conflict_pairs
                   SELECT ?1,?2,'semhash' WHERE NOT EXISTS (
                     SELECT 1 FROM question_conflict_pairs
                     WHERE unit_a_id=?1 AND unit_b_id=?2 AND source='ignored')""",
                sorted(pairs),
            )
            return inserted.rowcount


class BankIndexes:
    """Each app owns its snapshots; edits, archives and imports invalidate only that subject."""

    def __init__(self, database):
        self.database = database
        self.cache = {}
        self.lock = RLock()

    def get(self, conn, subject):
        rows = bank_rows(conn, subject)
        previous, bank = self.cache.get(subject, ([], None))
        if bank is None or rows != previous:
            if bank is not None and 0 < len(rows) - len(previous) < 50 and rows[: len(previous)] == previous:
                try:
                    for i, stem, options, passage in rows[len(previous) :]:
                        bank.add_record_incremental(i, stem, json.loads(options), passage)
                except Exception:
                    self.cache.pop(subject, None)
                    raise
            else:
                bank = QuestionDeduplicator(
                    ((i, stem, json.loads(options), passage) for i, stem, options, passage in rows),
                    lazy=True,
                )
            self.cache[subject] = rows, bank
        return bank

    def check(self, candidate):
        with self.lock, connection(self.database) as conn:
            if candidate.question_id:
                row = conn.execute("""select q.stem,q.options,coalesce(p.body,'') from questions q
                    left join passages p on p.id=q.passage_id where q.id=? and q.archived=0
                    and coalesce(q.subject_id,'english')=?""", (candidate.question_id,candidate.subject_id)).fetchone()
                if not row:
                    raise ValueError("找不到当前学科的在用题号")
                candidate = candidate.model_copy(update=dict(stem=row[0],options=json.loads(row[1]),passage=row[2]))
            elif not candidate.stem.strip():
                raise ValueError("请输入题干或已有题号")
            result = self.get(conn, candidate.subject_id).check_incoming(candidate)
            for match in result.matches:
                match.stem = conn.execute("select stem from questions where id=?", (match.question_id,)).fetchone()[0]
            return result

    def rebuild(self, subject, threshold):
        with self.lock, connection(self.database) as conn, conn:
            bank = self.get(conn, subject)
            return bank.extract_conflict_pairs(conn, subject, threshold, snapshot=self.cache[subject][0])
