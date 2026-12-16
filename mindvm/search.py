"""面向中英文的轻量 BM25 检索（CJK 使用二元组切分）。"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict

_WORD_RE = re.compile(r"[a-z0-9]+")
_CJK_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]+")


def tokenize(text: str) -> list[str]:
    """把文本切成检索词：英文/数字按词，CJK 按二元组（单字保留）。"""
    if not text:
        return []
    lowered = text.lower()
    out: list[str] = []
    for m in _WORD_RE.finditer(lowered):
        out.append(m.group(0))
    for m in _CJK_RUN_RE.finditer(lowered):
        run = m.group(0)
        if len(run) == 1:
            out.append(run)
        else:
            for i in range(len(run) - 1):
                out.append(run[i : i + 2])
    return out


class BM25Index:
    """内存内 BM25 索引；文档为含 id/title/content 的 dict 列表。"""

    def __init__(self, docs, k1: float = 1.5, b: float = 0.75):
        self.k1 = k1
        self.b = b
        self.postings: dict[str, list[tuple[int, int]]] = defaultdict(list)
        self.lengths: dict[int, int] = {}
        self.df: Counter = Counter()
        for d in docs:
            doc_id = d["id"]
            toks = tokenize(d.get("title", "")) * 2 + tokenize(d.get("content", ""))
            tf = Counter(toks)
            self.lengths[doc_id] = len(toks)
            for term, freq in tf.items():
                self.postings[term].append((doc_id, freq))
                self.df[term] += 1
        self.N = len(self.lengths)
        self.avgdl = (sum(self.lengths.values()) / self.N) if self.N else 0.0

    def score_all(self, query: str) -> dict[int, float]:
        """返回每个文档的 BM25 分数（归一化到 0..1）。"""
        if self.N == 0 or not query:
            return {}
        scores: dict[int, float] = defaultdict(float)
        q_terms = set(tokenize(query))
        if not q_terms:
            return {}
        k1, b, avgdl = self.k1, self.b, self.avgdl or 1.0
        for term in q_terms:
            posting = self.postings.get(term)
            if not posting:
                continue
            df = self.df[term]
            idf = math.log(1.0 + (self.N - df + 0.5) / (df + 0.5))
            for doc_id, tf in posting:
                dl = self.lengths[doc_id]
                denom = tf + k1 * (1.0 - b + b * dl / avgdl)
                scores[doc_id] += idf * (tf * (k1 + 1.0)) / denom
        if not scores:
            return {}
        top = max(scores.values())
        if top <= 0:
            return {}
        return {doc_id: val / top for doc_id, val in scores.items()}

    def search(self, query: str, k: int = 8) -> list[dict]:
        """返回按分数降序排列的 [{"id", "score"}]。"""
        scored = self.score_all(query)
        ranked = sorted(scored.items(), key=lambda kv: (-kv[1], kv[0]))
        return [{"id": doc_id, "score": score} for doc_id, score in ranked[: max(1, int(k))]]
