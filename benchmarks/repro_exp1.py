#!/usr/bin/env python3
"""
Reproducible Benchmark Script for APIET 2027 — Experiment 1 (Tables II, III, IV).

Reads the archived SQLite snapshot directly from git commit `f55011e`
(`git show f55011e:db/custom.db`) into an isolated temporary file so the live
working-tree database `db/custom.db` is NEVER modified or read.

Usage:
    python benchmarks/repro_exp1.py --k-hot 5
    python benchmarks/repro_exp1.py --k-hot 15
"""

from __future__ import annotations

import argparse
import math
import os
import random
import re
import sqlite3
import subprocess
import tempfile
import time
from collections import Counter
from typing import Any

COMMIT_REF = "f55011e"

# Deduplicated stop-word list matching src/lib/rag.ts (97 unique entries; 76 with 3 <= |t| <= 29)
STOP_WORDS = frozenset([
    "the", "a", "an", "and", "or", "of", "in", "to", "is", "are", "for", "with", "on",
    "that", "this", "as", "by", "it", "be", "from", "at", "was", "were", "will", "can",
    "their", "its", "into", "using", "used", "use", "how", "what", "why", "which",
    "between", "different", "various", "such", "also", "more", "than", "then", "each",
    "other", "may", "must", "should", "would", "could", "new", "one", "two", "three",
    "unit", "part", "section", "marks", "mark", "question", "questions", "paper",
    "end", "semester", "examination", "instructions", "instruction", "following",
    "given", "student", "students", "write", "note", "notes", "page", "pages", "contd",
    "roll", "no", "id", "print", "printed", "attempt", "any", "all", "your",
    "answer", "answers", "q", "per", "via", "eg", "ie", "etc", "en", "de", "la",
])

EXAM_BOILERPLATE = "important exam topics concepts definitions"
CHUNK_SIZE = 900
CHUNK_OVERLAP = 120
MAX_CHUNKS_PER_FILE = 120
SYLLABUS_BOOST = 1.15
FRESH_BOOST = 2.50
DEDUP_PREFIX_LEN = 64


def mean(xs: list[float]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def chunk_text(text: str, size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> list[str]:
    clean = re.sub(r"\s+", " ", (text or "")).strip()
    if not clean:
        return []
    chunks: list[str] = []
    step = max(1, size - overlap)
    i = 0
    while i < len(clean) and len(chunks) < MAX_CHUNKS_PER_FILE:
        chunks.append(clean[i : i + size])
        if i + size >= len(clean):
            break
        i += step
    return chunks


def tokenize(s: str, enable_stop_words: bool = True) -> list[str]:
    return [
        t
        for t in re.split(r"[^a-z0-9+#.-]+", (s or "").lower())
        if 3 <= len(t) <= 29 and (not enable_stop_words or t not in STOP_WORDS)
    ]


def jacobi_eigh(matrix: list[list[float]], max_sweeps: int = 45, tol: float = 1e-11) -> tuple[list[float], list[list[float]]]:
    """Pure-Python cyclic Jacobi eigendecomposition for symmetric N x N Gram matrices."""
    n = len(matrix)
    m = [row[:] for row in matrix]
    v = [[1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]
    for _ in range(max_sweeps):
        off = sum(m[p][q] * m[p][q] for p in range(n) for q in range(p + 1, n))
        if math.sqrt(2.0 * off) < tol:
            break
        for p in range(n):
            for q in range(p + 1, n):
                apq = m[p][q]
                if abs(apq) < 1e-15:
                    continue
                app, aqq = m[p][p], m[q][q]
                tau = (aqq - app) / (2.0 * apq)
                t = (1.0 / (tau + math.sqrt(1.0 + tau * tau))) if tau >= 0 else (-1.0 / (-tau + math.sqrt(1.0 + tau * tau)))
                c = 1.0 / math.sqrt(1.0 + t * t)
                s = t * c
                m[p][p] = app - t * apq
                m[q][q] = aqq + t * apq
                m[p][q] = m[q][p] = 0.0
                for k in range(n):
                    if k != p and k != q:
                        mkp, mkq = m[k][p], m[k][q]
                        m[k][p] = m[p][k] = c * mkp - s * mkq
                        m[k][q] = m[q][k] = s * mkp + c * mkq
                for k in range(n):
                    vkp, vkq = v[k][p], v[k][q]
                    v[k][p] = c * vkp - s * vkq
                    v[k][q] = s * vkp + c * vkq
    evals = [m[i][i] for i in range(n)]
    order = sorted(range(n), key=lambda idx: evals[idx], reverse=True)
    return [evals[i] for i in order], [[v[r][i] for i in order] for r in range(n)]


def char_4grams(text: str) -> Counter[str]:
    s = re.sub(r"\s+", " ", text.lower()).strip()
    if len(s) < 4:
        return Counter([s]) if s else Counter()
    return Counter(s[i : i + 4] for i in range(len(s) - 3))


def unit_clustered_bootstrap_ci(
    values: list[float],
    unit_ids: list[str],
    n_resamples: int = 2000,
    seed: int = 42,
) -> tuple[float, float]:
    """2,000-resample unit-clustered bootstrap 95% confidence interval."""
    clusters: dict[str, list[float]] = {}
    for val, uid in zip(values, unit_ids):
        clusters.setdefault(uid, []).append(val)
    cluster_keys = list(clusters.keys())
    k = len(cluster_keys)
    rng = random.Random(seed)
    boot_means: list[float] = []
    for _ in range(n_resamples):
        total = 0.0
        count = 0
        for _ in range(k):
            vals = clusters[cluster_keys[rng.randrange(k)]]
            total += sum(vals)
            count += len(vals)
        boot_means.append((total / count) if count else 0.0)
    boot_means.sort()
    lo_idx = int(0.025 * (n_resamples - 1))
    hi_idx = int(0.975 * (n_resamples - 1))
    return 100.0 * boot_means[lo_idx], 100.0 * boot_means[hi_idx]


def paired_wilcoxon_two_sided(a: list[float], b: list[float]) -> tuple[int, float, float, float, float]:
    """Two-sided paired Wilcoxon signed-rank test (tie-corrected normal approximation)."""
    diffs = [x - y for x, y in zip(a, b) if abs(x - y) > 1e-12]
    n = len(diffs)
    if n == 0:
        return 0, 0.0, 0.0, 0.0, 1.0
    abs_sorted = sorted((abs(d), idx) for idx, d in enumerate(diffs))
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and abs(abs_sorted[j + 1][0] - abs_sorted[i][0]) < 1e-12:
            j += 1
        avg_rank = 0.5 * (i + j) + 1.0
        for idx in range(i, j + 1):
            ranks[abs_sorted[idx][1]] = avg_rank
        i = j + 1
    w_plus = sum(ranks[idx] for idx, d in enumerate(diffs) if d > 0)
    w_minus = sum(ranks[idx] for idx, d in enumerate(diffs) if d < 0)
    w_stat = min(w_plus, w_minus)
    mu = n * (n + 1) / 4.0
    tie_counts = Counter(round(abs(d), 10) for d in diffs)
    tie_corr = sum(t * t * t - t for t in tie_counts.values())
    var = (n * (n + 1) * (2 * n + 1) - 0.5 * tie_corr) / 24.0
    if var <= 0:
        return n, w_plus, w_minus, 0.0, 1.0
    z = (w_stat - mu) / math.sqrt(var)
    p_two_sided = math.erfc(abs(z) / math.sqrt(2.0))
    return n, w_plus, w_minus, z, p_two_sided


def extract_snapshot_db(commit: str) -> str:
    res = subprocess.run(
        ["git", "show", f"{commit}:db/custom.db"],
        capture_output=True,
        check=True,
    )
    fd, tmp_path = tempfile.mkstemp(prefix=f"agentexam_{commit}_", suffix=".db")
    with os.fdopen(fd, "wb") as f:
        f.write(res.stdout)
    return tmp_path


def inspect_f55011e_rag_source(commit: str) -> tuple[str, str]:
    res = subprocess.run(
        ["git", "show", f"{commit}:src/lib/rag.ts"],
        capture_output=True,
        text=True,
        check=True,
    )
    src = res.stdout
    slice_m = re.search(r"\.slice\(\s*0\s*,\s*\d+\s*\)", src[src.find("hotTopics") :])
    query_m = re.search(r"const query = \[(.*?)\]\.join\(' '\)", src, re.S)
    slice_str = slice_m.group(0) if slice_m else "unknown"
    query_str = re.sub(r"\s+", " ", query_m.group(0)).strip() if query_m else "unknown"
    return slice_str, query_str


def compute_metrics(
    ordered_indices: list[int],
    query_rels: list[int],
) -> tuple[float, float, float]:
    rels = [query_rels[ci] for ci in ordered_indices]
    total_rel = sum(1 for r in query_rels if r > 0)
    p1 = 1.0 if (rels and rels[0] > 0) else 0.0
    # Capped Recall@3: |rel_3| / min(3, |rel|)
    denom = min(3, total_rel)
    r3 = (sum(1 for r in rels[:3] if r > 0) / denom) if denom > 0 else 0.0
    dcg5 = sum(((2**r - 1) / math.log2(i + 2)) for i, r in enumerate(rels[:5]))
    ideal5 = sorted(query_rels, reverse=True)[:5]
    idcg5 = sum(((2**r - 1) / math.log2(i + 2)) for i, r in enumerate(ideal5))
    ndcg5 = (dcg5 / idcg5) if idcg5 > 0 else 0.0
    return p1, r3, ndcg5


def build_lexical_index(pool_chunks: list[dict[str, Any]], enable_stop_words: bool = True) -> dict[str, Any]:
    tok_lists = [tokenize(c["text"], enable_stop_words) for c in pool_chunks]
    tok_sets = [set(tl) for tl in tok_lists]
    tok_counts = [Counter(tl) for tl in tok_lists]
    df = Counter(t for st in tok_sets for t in st)
    avgdl = mean([len(tl) for tl in tok_lists]) or 1.0
    return {
        "tok_lists": tok_lists,
        "tok_sets": tok_sets,
        "tok_counts": tok_counts,
        "df": df,
        "avgdl": avgdl,
    }


def rank_pool(
    pool_chunks: list[dict[str, Any]],
    query_str: str,
    method: str,
    enable_stop_words: bool = True,
    enable_syllabus_boost: bool = False,
    enable_freshness_boost: bool = False,
    enable_dedup: bool = True,
    unique_query_tokens: bool = False,
    lsa_cache: dict[str, Any] | None = None,
    lex_index: dict[str, Any] | None = None,
) -> list[int]:
    n = len(pool_chunks)
    if method == "head":
        return list(range(n))

    if method == "lsa":
        assert lsa_cache is not None
        df4 = lsa_cache["df4"]
        doc_vecs = lsa_cache["doc_vecs"]
        u_mat = lsa_cache["U"]
        sigmas = lsa_cache["sigmas"]
        doc_lsa = lsa_cache["doc_lsa"]
        doc_norms = lsa_cache["doc_norms"]
        k_dim = len(sigmas)

        qg = char_4grams(query_str)
        qv: dict[str, float] = {}
        qn2 = 0.0
        for g, tf in qg.items():
            if g not in df4:
                continue
            w = (1.0 + math.log(tf)) * (math.log((n + 1.0) / (df4[g] + 1.0)) + 1.0)
            qv[g] = w
            qn2 += w * w
        qinv = 1.0 / math.sqrt(qn2) if qn2 > 0 else 1.0
        for g in qv:
            qv[g] *= qinv
        s_dot = [sum(val * doc_vecs[i].get(g, 0.0) for g, val in qv.items()) for i in range(n)]
        q_lsa = [sum(s_dot[i] * u_mat[i][d] for i in range(n)) / sigmas[d] for d in range(k_dim)]
        q_norm = math.sqrt(sum(x * x for x in q_lsa)) or 1.0
        scored = [
            (
                sum(doc_lsa[ci][d] * q_lsa[d] for d in range(k_dim)) / (doc_norms[ci] * q_norm),
                -ci,
                ci,
            )
            for ci in range(n)
        ]
        scored.sort(reverse=True)
        return [ci for _, _, ci in scored]

    idx = lex_index if lex_index is not None else build_lexical_index(pool_chunks, enable_stop_words)
    tok_lists = idx["tok_lists"]
    tok_sets = idx["tok_sets"]
    tok_counts = idx["tok_counts"]
    df = idx["df"]
    avgdl = idx["avgdl"]

    q_toks = tokenize(query_str, enable_stop_words)
    if unique_query_tokens:
        q_toks = list(dict.fromkeys(q_toks))

    scored = []
    for ci, c in enumerate(pool_chunks):
        sc = 0.0
        if method == "tfidf":
            cnt_d = tok_counts[ci]
            cnt_q = Counter(q_toks)
            dot = nd = nq = 0.0
            for t, fq in cnt_q.items():
                wq = fq * (math.log((n + 1.0) / (df[t] + 1.0)) + 1.0) if df[t] else 0.0
                nq += wq * wq
            for t, fd in cnt_d.items():
                wd = fd * (math.log((n + 1.0) / (df[t] + 1.0)) + 1.0)
                nd += wd * wd
                if t in cnt_q:
                    dot += wd * (cnt_q[t] * (math.log((n + 1.0) / (df[t] + 1.0)) + 1.0))
            sc = dot / (math.sqrt(nd) * math.sqrt(nq)) if (nd > 0 and nq > 0) else 0.0
        elif method == "bm25":
            cnt_d = tok_counts[ci]
            dl = len(tok_lists[ci])
            k1, b = 1.5, 0.75
            for t in q_toks:
                f = cnt_d[t]
                if f > 0:
                    idf = math.log(1.0 + (n - df[t] + 0.5) / (df[t] + 0.5))
                    sc += idf * (f * (k1 + 1.0)) / (f + k1 * (1.0 - b + b * dl / avgdl))
        elif method == "overlap":
            sc = sum(1.0 for t in q_toks if t in tok_sets[ci])
        elif method == "ae_idf":
            for t in q_toks:
                if t in tok_sets[ci]:
                    sc += 1.0 + math.log(n / (1.0 + df[t]))
        elif method == "ae_noidf":
            for t in q_toks:
                if t in tok_sets[ci]:
                    sc += 1.0
        else:
            raise ValueError(f"Unknown method {method}")

        if enable_syllabus_boost and c["materialType"] == "SYLLABUS":
            sc *= SYLLABUS_BOOST
        # Static snapshot has no fresh in-flight upload (m_fresh = None -> beta_fresh = 1.0)
        _ = enable_freshness_boost
        scored.append((sc, -ci, ci))

    scored.sort(reverse=True)
    if not enable_dedup:
        return [ci for _, _, ci in scored]

    picked: list[int] = []
    seen: set[str] = set()
    for _, _, ci in scored:
        c = pool_chunks[ci]
        key = f"{c['materialId']}|{c['text'][:DEDUP_PREFIX_LEN]}"
        if key in seen:
            continue
        seen.add(key)
        picked.append(ci)
    return picked


def build_lsa_cache(pool_chunks: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(pool_chunks)
    dgs = [char_4grams(c["text"]) for c in pool_chunks]
    df4 = Counter(g for dg in dgs for g in dg)
    doc_vecs: list[dict[str, float]] = []
    for dg in dgs:
        v: dict[str, float] = {}
        n2 = 0.0
        for g, tf in dg.items():
            w = (1.0 + math.log(tf)) * (math.log((n + 1.0) / (df4[g] + 1.0)) + 1.0)
            v[g] = w
            n2 += w * w
        inv = 1.0 / math.sqrt(n2) if n2 > 0 else 1.0
        for g in v:
            v[g] *= inv
        doc_vecs.append(v)
    gram = [[0.0] * n for _ in range(n)]
    for i in range(n):
        gram[i][i] = sum(val * val for val in doc_vecs[i].values())
        for j in range(i + 1, n):
            a, b = (doc_vecs[i], doc_vecs[j]) if len(doc_vecs[i]) <= len(doc_vecs[j]) else (doc_vecs[j], doc_vecs[i])
            gram[i][j] = gram[j][i] = sum(val * b[k] for k, val in a.items() if k in b)
    evals, u_mat = jacobi_eigh(gram)
    k_dim = min(16, sum(1 for ev in evals if ev > 1e-10))
    sigmas = [math.sqrt(max(1e-12, evals[d])) for d in range(k_dim)]
    doc_lsa = [[u_mat[i][d] * sigmas[d] for d in range(k_dim)] for i in range(n)]
    doc_norms = [math.sqrt(sum(x * x for x in row)) or 1.0 for row in doc_lsa]
    return {
        "df4": df4,
        "doc_vecs": doc_vecs,
        "U": u_mat,
        "sigmas": sigmas,
        "doc_lsa": doc_lsa,
        "doc_norms": doc_norms,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Reproduce APIET 2027 Experiment 1 on archived commit f55011e")
    parser.add_argument("--k-hot", type=int, default=5, help="Number of priority-ranked hot topics K_hot (default: 5)")
    parser.add_argument("--resamples", type=int, default=2000, help="Bootstrap resamples (default: 2000)")
    parser.add_argument("--seed", type=int, default=42, help="Bootstrap RNG seed (default: 42)")
    parser.add_argument(
        "--unique-query-tokens",
        action="store_true",
        default=False,
        help="Deduplicate query tokens Q into a strict Set (default False matches f55011e query loop)",
    )
    args = parser.parse_args()

    tmp_db = extract_snapshot_db(COMMIT_REF)
    try:
        f55011e_slice, f55011e_query_expr = inspect_f55011e_rag_source(COMMIT_REF)
        conn = sqlite3.connect(tmp_db)
        conn.row_factory = sqlite3.Row

        subjects = conn.execute("SELECT * FROM Subject ORDER BY createdAt ASC").fetchall()
        materials = conn.execute(
            "SELECT m.*, s.code FROM Material m JOIN Subject s ON m.subjectId = s.id "
            "WHERE m.extractedText IS NOT NULL ORDER BY m.createdAt ASC"
        ).fetchall()

        chunks: list[dict[str, Any]] = []
        for m in materials:
            for txt in chunk_text(m["extractedText"]):
                chunks.append({
                    "subjectId": m["subjectId"],
                    "code": m["code"],
                    "materialId": m["id"],
                    "materialType": m["materialType"],
                    "text": txt,
                })

        hot_topics_by_sub: dict[str, list[str]] = {}
        units_by_sub: dict[str, list[str]] = {}
        for s in subjects:
            u_rows = conn.execute("SELECT name FROM Unit WHERE subjectId = ? ORDER BY chapterNo ASC", (s["id"],)).fetchall()
            units_by_sub[s["id"]] = [u["name"] for u in u_rows]
            t_rows = conn.execute(
                "SELECT t.* FROM Topic t JOIN Unit u ON t.unitId = u.id WHERE u.subjectId = ?",
                (s["id"],),
            ).fetchall()
            ranked = sorted(t_rows, key=lambda r: (r["weightage"] + 2 * r["pyqFrequency"]), reverse=True)
            hot_topics_by_sub[s["id"]] = [t["name"] for t in ranked]

        queries: list[dict[str, Any]] = []
        for s in subjects:
            if not any(c["subjectId"] == s["id"] for c in chunks):
                continue
            t_rows = conn.execute(
                "SELECT t.*, u.id AS unitId, u.name AS unitName "
                "FROM Topic t JOIN Unit u ON t.unitId = u.id "
                "WHERE u.subjectId = ? ORDER BY u.chapterNo ASC, t.id ASC",
                (s["id"],),
            ).fetchall()
            for t in t_rows:
                raw_q = f"{t['name']} {t['unitName']}"
                hot_k = hot_topics_by_sub[s["id"]][: args.k_hot]
                exp_q = " ".join([s["name"], EXAM_BOILERPLATE, raw_q, " ".join(hot_k)])
                f55011e_app_q = " ".join([
                    s["name"],
                    EXAM_BOILERPLATE,
                    " ".join(units_by_sub[s["id"]]),
                    " ".join(hot_topics_by_sub[s["id"]][:15]),
                    "",
                ]).strip()
                queries.append({
                    "subjectId": s["id"],
                    "code": s["code"],
                    "subjectName": s["name"],
                    "unitId": t["unitId"],
                    "topicName": t["name"],
                    "unitName": t["unitName"],
                    "raw_q": raw_q,
                    "exp_q": exp_q,
                    "f55011e_app_q": f55011e_app_q,
                })

        conn.close()

        # Proxy relevance matrix (5-char prefix stems, same-course syllabus+topic -> 2, topic/unit -> 1)
        rel_matrix: list[list[int]] = []
        for q in queries:
            t_stems = {tok[:5] for tok in tokenize(q["topicName"], True)}
            u_stems = {tok[:5] for tok in tokenize(q["unitName"], True)}
            row: list[int] = []
            for c in chunks:
                if c["subjectId"] != q["subjectId"]:
                    row.append(0)
                    continue
                c_stems = {tok[:5] for tok in tokenize(c["text"], True)}
                if c["materialType"] == "SYLLABUS" and (c_stems & t_stems):
                    row.append(2)
                elif (c_stems & t_stems) or (c_stems & u_stems):
                    row.append(1)
                else:
                    row.append(0)
            rel_matrix.append(row)

        unit_ids = [q["unitId"] for q in queries]

        print("=" * 86)
        print(f"APIET 2027 — Experiment 1 Reproduction (Snapshot {COMMIT_REF}, K_hot = {args.k_hot})")
        print(f"Corpus: {len(chunks)} chunks across 5 text-bearing courses (+1 scanned excluded), N = {len(queries)} queries")
        print(f"Unique STOP_WORDS: {len(STOP_WORDS)} total ({sum(1 for w in STOP_WORDS if 3 <= len(w) <= 29)} with 3 <= |t| <= 29)")
        print(f"Unique query-token set mode: {args.unique_query_tokens}")
        print("=" * 86)

        # Query string audit (Requirement 4)
        sample_q = queries[0]
        print("\n[Query Construction Comparison — Sample Query #1 (CS551)]")
        print(f"  1. Benchmark Raw Query Q_0      : {sample_q['raw_q']!r}")
        print(f"  2. Benchmark Expanded Query Q   : {sample_q['exp_q']!r}")
        print(f"  3. f55011e rag.ts hotTopics     : {f55011e_slice}")
        print(f"  4. f55011e rag.ts expression    : {f55011e_query_expr}")
        print(f"  5. f55011e buildSubjectContext  : {sample_q['f55011e_app_q']!r}")

        t0_lsa = time.perf_counter()
        cross_lsa_cache = build_lsa_cache(chunks)
        lsa_fit_ms = (time.perf_counter() - t0_lsa) * 1000.0
        cross_lex_stop = build_lexical_index(chunks, True)
        cross_lex_nostop = build_lexical_index(chunks, False)

        configs_ab = [
            # Part A: Cross-Course Baselines & AgentExam
            ("A", "Head Truncation", "head", False, True, False, False, True),
            ("A", "TF-IDF (Raw Query)", "tfidf", False, True, False, False, True),
            ("A", "Okapi BM25 (Raw Query)", "bm25", False, True, False, False, True),
            ("A", "Okapi BM25 (+ Expansion)", "bm25", True, True, False, False, True),
            ("A", "Unweighted Overlap", "overlap", False, True, False, False, True),
            ("A", "Char 4-gram LSA / SVD", "lsa", False, True, False, False, True),
            ("A", "AgentExam Raw IDF", "ae_idf", False, True, False, False, True),
            ("A", "AgentExam Full", "ae_idf", True, True, True, True, True),
            # Part B: Six-Component Removal Ablation
            ("B", "1. No Hot-Topic Expansion", "ae_idf", False, True, True, True, True),
            ("B", "2. No Smoothed IDF", "ae_noidf", True, True, True, True, True),
            ("B", "3. No Freshness Boost", "ae_idf", True, True, True, False, True),
            ("B", "4. No 64-Char Dedup.", "ae_idf", True, True, True, True, False),
            ("B", "5. No Syllabus Multiplier", "ae_idf", True, True, False, True, True),
            ("B", "6. No Stop-Word Filter", "ae_idf", True, False, True, True, True),
        ]

        stored_ndcg: dict[str, list[float]] = {}
        full_per_course: dict[str, dict[str, list[float]]] = {}

        print(f"\n=== TABLE III (Parts A & B) — Cross-Course Pool (28 Chunks, N = 104, LSA fit = {lsa_fit_ms:.2f} ms) ===")
        print(f"{'Method / Configuration':30s} {'P@1 [95% CI]':22s} {'R@3':>8s} {'nDCG@5':>8s} {'Time (ms)':>10s}")
        print("-" * 86)

        current_part = ""
        for part, label, method, use_exp, sw, syl, fresh, dedup in configs_ab:
            if part != current_part:
                current_part = part
                hdr = (
                    "A. Unfiltered Cross-Course Pool (28 Chunks, N = 104)"
                    if part == "A"
                    else "B. Six-Component Removal Ablation (Cross-Course)"
                )
                print(hdr)

            p1_list: list[float] = []
            r3_list: list[float] = []
            ndcg_list: list[float] = []

            t_start = time.perf_counter()
            lex_idx = cross_lex_stop if sw else cross_lex_nostop
            for qi, q in enumerate(queries):
                q_str = q["exp_q"] if use_exp else q["raw_q"]
                order = rank_pool(
                    chunks,
                    q_str,
                    method=method,
                    enable_stop_words=sw,
                    enable_syllabus_boost=syl,
                    enable_freshness_boost=fresh,
                    enable_dedup=dedup,
                    unique_query_tokens=args.unique_query_tokens,
                    lsa_cache=cross_lsa_cache if method == "lsa" else None,
                    lex_index=lex_idx if method not in ("head", "lsa") else None,
                )
                p1, r3, ndcg = compute_metrics(order, rel_matrix[qi])
                p1_list.append(p1)
                r3_list.append(r3)
                ndcg_list.append(ndcg)
                if label == "AgentExam Full":
                    bucket = full_per_course.setdefault(q["code"], {"p1": [], "r3": [], "ndcg": []})
                    bucket["p1"].append(p1)
                    bucket["r3"].append(r3)
                    bucket["ndcg"].append(ndcg)
            elapsed_ms = (time.perf_counter() - t_start) * 1000.0

            stored_ndcg[label] = ndcg_list
            ci_lo, ci_hi = unit_clustered_bootstrap_ci(p1_list, unit_ids, args.resamples, args.seed)
            p1_str = f"{100.0 * mean(p1_list):5.1f}% [{ci_lo:4.1f}, {ci_hi:4.1f}]"
            print(
                f"  {label:28s} {p1_str:22s} {100.0 * mean(r3_list):7.1f}% {100.0 * mean(ndcg_list):7.1f}% {elapsed_ms:9.2f}"
            )

        # Part C: Deployed Subject-Scoped Pool (2–10 Chunks/Course)
        print("C. Deployed Subject-Scoped Pool (2–10 Chunks/Course)")
        scoped_chunks_by_sub: dict[str, list[dict[str, Any]]] = {}
        scoped_lsa_by_sub: dict[str, dict[str, Any]] = {}
        scoped_lex_by_sub: dict[str, dict[str, Any]] = {}
        for c in chunks:
            scoped_chunks_by_sub.setdefault(c["subjectId"], []).append(c)
        for sid, c_list in scoped_chunks_by_sub.items():
            scoped_lsa_by_sub[sid] = build_lsa_cache(c_list)
            scoped_lex_by_sub[sid] = build_lexical_index(c_list, True)

        scoped_methods = [
            ("TF-IDF (Scoped)", "tfidf", False, False),
            ("Okapi BM25 (Scoped)", "bm25", False, False),
            ("Unweighted Overlap (Scoped)", "overlap", False, False),
            ("Char 4-gram LSA (Scoped)", "lsa", False, False),
            ("AgentExam Raw IDF (Scoped)", "ae_idf", False, False),
            ("AgentExam Full (Scoped)", "ae_idf", True, True),
        ]
        base_p1s: list[float] = []
        base_r3s: list[float] = []
        base_nds: list[float] = []
        base_times: list[float] = []
        ae_scoped_p1s: list[float] = []
        ae_scoped_r3 = 0.0
        ae_scoped_nd = 0.0
        ae_scoped_ms = 0.0

        scoped_rels_by_q: list[list[int]] = []
        for q in queries:
            pool = scoped_chunks_by_sub[q["subjectId"]]
            t_stems = {tok[:5] for tok in tokenize(q["topicName"], True)}
            u_stems = {tok[:5] for tok in tokenize(q["unitName"], True)}
            q_rels = []
            for c in pool:
                c_stems = {tok[:5] for tok in tokenize(c["text"], True)}
                if c["materialType"] == "SYLLABUS" and (c_stems & t_stems):
                    q_rels.append(2)
                elif (c_stems & t_stems) or (c_stems & u_stems):
                    q_rels.append(1)
                else:
                    q_rels.append(0)
            scoped_rels_by_q.append(q_rels)

        for s_label, s_method, s_exp, s_syl in scoped_methods:
            p1_l, r3_l, nd_l = [], [], []
            t_s = time.perf_counter()
            for qi, q in enumerate(queries):
                pool = scoped_chunks_by_sub[q["subjectId"]]
                q_rels = scoped_rels_by_q[qi]
                q_str = q["exp_q"] if s_exp else q["raw_q"]
                order = rank_pool(
                    pool,
                    q_str,
                    method=s_method,
                    enable_stop_words=True,
                    enable_syllabus_boost=s_syl,
                    unique_query_tokens=args.unique_query_tokens,
                    lsa_cache=scoped_lsa_by_sub[q["subjectId"]] if s_method == "lsa" else None,
                    lex_index=scoped_lex_by_sub[q["subjectId"]] if s_method not in ("head", "lsa") else None,
                )
                p1, r3, ndcg = compute_metrics(order, q_rels)
                p1_l.append(p1)
                r3_l.append(r3)
                nd_l.append(ndcg)
            ms = (time.perf_counter() - t_s) * 1000.0
            if "AgentExam" in s_label:
                ae_scoped_p1s.append(100.0 * mean(p1_l))
                if s_exp:
                    ae_scoped_r3 = 100.0 * mean(r3_l)
                    ae_scoped_nd = 100.0 * mean(nd_l)
                    ae_scoped_ms = ms
            else:
                base_p1s.append(100.0 * mean(p1_l))
                base_r3s.append(100.0 * mean(r3_l))
                base_nds.append(100.0 * mean(nd_l))
                base_times.append(ms)

        print(
            f"  {'Scoped Baselines (range)':28s} {min(base_p1s):5.1f}%–{max(base_p1s):5.1f}%         "
            f"{mean(base_r3s):7.1f}% {mean(base_nds):7.1f}% {mean(base_times):9.2f}"
        )
        print(
            f"  {'AgentExam Scoped':28s} {min(ae_scoped_p1s):5.1f}%–{max(ae_scoped_p1s):5.1f}%         "
            f"{ae_scoped_r3:7.1f}% {ae_scoped_nd:7.1f}% {ae_scoped_ms:9.2f}"
        )

        # Table IV: Per-Course Retrieval Performance (AgentExam Full, Cross-Course Pool)
        print(f"\n=== TABLE IV — Per-Course Retrieval Performance (AgentExam Full, K_hot = {args.k_hot}) ===")
        print(f"{'Course':10s} {'Queries (N)':>12s} {'Chunks':>8s} {'P@1 (%)':>10s} {'R@3 (%)':>10s} {'nDCG@5 (%)':>12s}")
        print("-" * 68)
        course_chunk_counts = Counter(c["code"] for c in chunks)
        tot_q = 0
        w_p1 = w_r3 = w_nd = 0.0
        for code in ["CS551", "CS452", "CSE021", "CSE356", "CSE012"]:
            d = full_per_course[code]
            nq = len(d["p1"])
            nc = course_chunk_counts[code]
            cp1 = 100.0 * mean(d["p1"])
            cr3 = 100.0 * mean(d["r3"])
            cnd = 100.0 * mean(d["ndcg"])
            tot_q += nq
            w_p1 += sum(d["p1"])
            w_r3 += sum(d["r3"])
            w_nd += sum(d["ndcg"])
            print(f"{code:10s} {nq:12d} {nc:8d} {cp1:10.1f} {cr3:10.1f} {cnd:12.1f}")
        print(f"{'MTE-102*':10s} {'0 (Excl.)':>12s} {0:8d} {'—':>10s} {'—':>10s} {'—':>12s}")
        print("-" * 68)
        print(
            f"{'Overall':10s} {tot_q:12d} {len(chunks):8d} "
            f"{100.0 * w_p1 / tot_q:10.1f} {100.0 * w_r3 / tot_q:10.1f} {100.0 * w_nd / tot_q:12.1f}"
        )

        # Paired two-sided Wilcoxon signed-rank tests on per-query nDCG@5
        print(f"\n=== Paired Two-Sided Wilcoxon Signed-Rank Tests on Per-Query nDCG@5 (N = {len(queries)}) ===")
        for ref_name in ["Okapi BM25 (Raw Query)", "Okapi BM25 (+ Expansion)", "AgentExam Raw IDF"]:
            nz, wp, wm, z, pval = paired_wilcoxon_two_sided(stored_ndcg["AgentExam Full"], stored_ndcg[ref_name])
            print(f"  AgentExam Full vs. {ref_name:26s}: non-zero={nz:2d}, W+={wp:6.1f}, W-={wm:5.1f}, z={z:6.3f}, p = {pval:.3e}")

    finally:
        if os.path.exists(tmp_db):
            os.remove(tmp_db)


if __name__ == "__main__":
    main()
