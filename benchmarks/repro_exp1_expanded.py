#!/usr/bin/env python3
"""
Reproducible Benchmark Script for APIET 2027 — Expanded 4-Year Authentic PYQ Corpus (2021–2025).

Evaluates AgentExam on 22 authentic, non-duplicated university documents (20 PYQ exam papers
spanning 2021-22 through 2024-25 plus 2 official DOCX syllabi; 89,179 extracted characters)
across 4 computer science courses:
  - CSE021: Introduction to Cloud Computing (5 PYQs, 2021–2025)
  - CSE356: Design and Analysis of Algorithms (7 PYQs, 2021–2025, incl. legacy CSE350)
  - CSE357: Software Engineering and Testing Methodologies (7 PYQs + 1 Syllabus, 2021–2025, incl. legacy CSE351)
  - CSE012: Introduction to Graph Theory and its Application (1 MTE PYQ + 1 Syllabus)

Computes:
  1. Expanded Corpus Statistics (chunks, tokens, documents, years, extracted PYQs)
  2. Expanded Experiment 1 Retrieval Benchmark (Cross-Course Pool, 6-Component Ablation,
     Multi-Course Mode [No Syllabus Boost + No Stop-Words], and Subject-Scoped Pool)
     with 2,000-resample unit-clustered bootstrap 95% CIs and paired Wilcoxon tests.
  3. Per-Course Retrieval Breakdown (CSE021, CSE356, CSE357, CSE012, Overall).
  4. Experiment 3 Longitudinal 4-Year PYQ Extraction, Topic-Alignment & Recurrence Audit.

Usage:
    python benchmarks/repro_exp1_expanded.py --k-hot 5
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
from collections import Counter
from typing import Any

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPT_DIR)

import repro_exp1 as exp1  # noqa: E402

CORPUS_PATH = os.path.join(SCRIPT_DIR, "data", "pyq_corpus_2021_2025.json")
STRUCT_PATH = os.path.join(SCRIPT_DIR, "data", "pyq_structured_2021_2025.json")

# Domain acronym expansion dictionary for Experiment 3 lexical alignment check
ACRONYM_MAP = {
    "iaas": "infrastructure service",
    "paas": "platform service",
    "saas": "software service",
    "soa": "service oriented architecture",
    "vm": "virtual machine virtualization",
    "sla": "service level agreement",
    "nist": "cloud deployment models",
    "dp": "dynamic programming",
    "mst": "minimum spanning tree",
    "bfs": "breadth first search",
    "dfs": "depth first search",
    "np": "nondeterministic polynomial completeness",
    "lcs": "longest common subsequence",
    "dag": "directed acyclic graph",
    "sdlc": "software development life cycle",
    "srs": "software requirements specification",
    "dfd": "data flow diagram",
    "cocomo": "constructive cost model estimation",
    "uml": "unified modeling language",
    "sqa": "software quality assurance",
    "cmmi": "capability maturity model integration",
    "bva": "boundary value analysis",
    "ecp": "equivalence class partitioning",
}


def expand_acronyms(text: str) -> str:
    low = text.lower()
    extras = [exp for acr, exp in ACRONYM_MAP.items() if re.search(rf"\b{re.escape(acr)}\b", low)]
    return f"{text} {' '.join(extras)}" if extras else text


def pearson_r(x: list[float], y: list[float]) -> float:
    mx, my = exp1.mean(x), exp1.mean(y)
    num = sum((a - mx) * (b - my) for a, b in zip(x, y))
    den = math.sqrt(sum((a - mx) ** 2 for a in x) * sum((b - my) ** 2 for b in y))
    return num / den if den > 0 else 0.0


def _ranks(x: list[float]) -> list[float]:
    n = len(x)
    order = sorted(range(n), key=lambda i: x[i])
    r = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and abs(x[order[j + 1]] - x[order[i]]) < 1e-12:
            j += 1
        avg = 0.5 * (i + j) + 1.0
        for k in range(i, j + 1):
            r[order[k]] = avg
        i = j + 1
    return r


def spearman_rho(x: list[float], y: list[float]) -> float:
    return pearson_r(_ranks(x), _ranks(y))


def main() -> None:
    parser = argparse.ArgumentParser(description="Expanded 4-Year Authentic PYQ Benchmark (2021–2025)")
    parser.add_argument("--k-hot", type=int, default=5, help="Hot-topic expansion size K_hot (default: 5)")
    parser.add_argument("--resamples", type=int, default=2000, help="Bootstrap resamples (default: 2000)")
    parser.add_argument("--seed", type=int, default=42, help="Bootstrap seed (default: 42)")
    args = parser.parse_args()

    with open(CORPUS_PATH, encoding="utf-8") as f:
        corpus = json.load(f)
    with open(STRUCT_PATH, encoding="utf-8") as f:
        structured = json.load(f)

    docs = corpus["documents"]
    courses = structured["courses"]
    extracted_qs = structured["questions"]
    extraction_stats = structured["extractionStats"]

    # 1. Build chunks using exact paper chunking (W=900, O=120, S=780, max 120/file)
    chunks: list[dict[str, Any]] = []
    chunks_by_course: dict[str, int] = Counter()
    chars_by_course: dict[str, int] = Counter()
    docs_by_course: dict[str, list[dict[str, Any]]] = {}

    for d in docs:
        code = d["courseCode"]
        docs_by_course.setdefault(code, []).append(d)
        chars_by_course[code] += len(d["text"])
        for txt in exp1.chunk_text(d["text"]):
            chunks.append({
                "subjectId": code,
                "code": code,
                "materialId": d["id"],
                "materialType": d["materialType"],
                "session": d["session"],
                "year": d["year"],
                "text": txt,
            })
            chunks_by_course[code] += 1

    # 2. Build queries & priority-ranked hot topics (Priority(t) = w_t + 2 * f_t^PYQ)
    hot_topics_by_course: dict[str, list[str]] = {}
    queries: list[dict[str, Any]] = []
    all_topics: list[dict[str, Any]] = []

    for c in courses:
        code = c["code"]
        cname = c["name"]
        flat_topics = []
        for u in c["units"]:
            for t in u["topics"]:
                rec = {
                    "courseCode": code,
                    "courseName": cname,
                    "unitId": f"{code}_U{u['chapterNo']}",
                    "unitTitle": u["title"],
                    "name": t["name"],
                    "weightage": int(t["weightage"]),
                    "pyqFrequency": int(t.get("pyqFrequency", 0)),
                    "pyqPaperCount": int(t.get("pyqPaperCount", 0)),
                    "pyqQuestionCount": int(t.get("pyqQuestionCount", 0)),
                    "priority": int(t["weightage"]) + 2 * int(t.get("pyqFrequency", 0)),
                }
                flat_topics.append(rec)
                all_topics.append(rec)

        ranked = sorted(flat_topics, key=lambda r: (r["priority"], r["pyqQuestionCount"]), reverse=True)
        hot_topics_by_course[code] = [r["name"] for r in ranked]

        for r in flat_topics:
            raw_q = f"{r['name']} {r['unitTitle']}"
            hot_k = hot_topics_by_course[code][: args.k_hot]
            exp_q = " ".join([cname, exp1.EXAM_BOILERPLATE, raw_q, " ".join(hot_k)])
            queries.append({
                "subjectId": code,
                "code": code,
                "subjectName": cname,
                "unitId": r["unitId"],
                "topicName": r["name"],
                "unitName": r["unitTitle"],
                "raw_q": raw_q,
                "exp_q": exp_q,
                "priority": r["priority"],
            })

    # 3. Graded relevance matrix:
    #    rel = 2 if same-course chunk shares a >=5-char stem with target topic name
    #    rel = 1 if same-course chunk shares a >=5-char stem with parent unit title
    #    rel = 0 otherwise (different course or no topical overlap)
    rel_matrix: list[list[int]] = []
    for q in queries:
        t_stems = {tok[:5] for tok in exp1.tokenize(q["topicName"], True)}
        u_stems = {tok[:5] for tok in exp1.tokenize(q["unitName"], True)}
        row: list[int] = []
        for ch in chunks:
            if ch["subjectId"] != q["subjectId"]:
                row.append(0)
                continue
            c_stems = {tok[:5] for tok in exp1.tokenize(ch["text"], True)}
            if c_stems & t_stems:
                row.append(2)
            elif c_stems & u_stems:
                row.append(1)
            else:
                row.append(0)
        rel_matrix.append(row)

    unit_ids = [q["unitId"] for q in queries]
    q_with_rel = sum(1 for row in rel_matrix if any(v > 0 for v in row))

    print("=" * 94)
    print(f"APIET 2027 — EXPANDED 4-YEAR AUTHENTIC PYQ CORPUS BENCHMARK (2021–2025, K_hot = {args.k_hot})")
    print(f"Documents: {len(docs)} unique non-duplicated files | Characters: {sum(chars_by_course.values()):,} | Chunks: {len(chunks)}")
    print(f"Queries: N = {len(queries)} across {len(set(unit_ids))} units ({q_with_rel}/{len(queries)} have >=1 relevant chunk)")
    print(f"Extracted Verbatim PYQs ({structured['model']}): {len(extracted_qs)} questions across {structured['totalPyqPapers']} papers")
    print("=" * 94)

    # Corpus breakdown table
    print("\n=== EXPANDED CORPUS SUMMARY BY COURSE ===")
    print(f"{'Code':8s} {'Course Name':44s} {'Docs':>5s} {'PYQs':>5s} {'Chars':>8s} {'Chunks':>7s} {'Topics':>7s} {'Ext.Qs':>7s}")
    print("-" * 94)
    for c in courses:
        code = c["code"]
        cdocs = docs_by_course[code]
        n_pyq_docs = sum(1 for d in cdocs if d["materialType"] == "PYQ")
        n_topics = sum(len(u["topics"]) for u in c["units"])
        n_eqs = sum(1 for q in extracted_qs if q["courseCode"] == code)
        print(
            f"{code:8s} {c['name'][:44]:44s} {len(cdocs):5d} {n_pyq_docs:5d} "
            f"{chars_by_course[code]:8,d} {chunks_by_course[code]:7d} {n_topics:7d} {n_eqs:7d}"
        )
    print("-" * 94)
    print(
        f"{'Total':8s} {'4 Authentic University Courses (2021-2025)':44s} {len(docs):5d} "
        f"{structured['totalPyqPapers']:5d} {sum(chars_by_course.values()):8,d} {len(chunks):7d} "
        f"{len(queries):7d} {len(extracted_qs):7d}"
    )

    # 4. Run Expanded Experiment 1 (Cross-Course Pool)
    t0_lsa = time.perf_counter()
    cross_lsa_cache = exp1.build_lsa_cache(chunks)
    lsa_fit_ms = (time.perf_counter() - t0_lsa) * 1000.0
    cross_lex_stop = exp1.build_lexical_index(chunks, True)
    cross_lex_nostop = exp1.build_lexical_index(chunks, False)

    configs_ab = [
        ("A", "Head Truncation", "head", False, True, False, False, True),
        ("A", "TF-IDF (Raw Query)", "tfidf", False, True, False, False, True),
        ("A", "Okapi BM25 (Raw Query)", "bm25", False, True, False, False, True),
        ("A", "Okapi BM25 (+ Expansion)", "bm25", True, True, False, False, True),
        ("A", "Unweighted Overlap", "overlap", False, True, False, False, True),
        ("A", "Char 4-gram LSA / SVD", "lsa", False, True, False, False, True),
        ("A", "AgentExam Raw IDF", "ae_idf", False, True, False, False, True),
        ("A", "AgentExam Full", "ae_idf", True, True, True, True, True),
        ("A", "AgentExam Multi-Course*", "ae_idf", True, False, False, True, True),
        ("B", "1. No Hot-Topic Expansion", "ae_idf", False, True, True, True, True),
        ("B", "2. No Smoothed IDF", "ae_noidf", True, True, True, True, True),
        ("B", "3. No Freshness Boost", "ae_idf", True, True, True, False, True),
        ("B", "4. No 64-Char Dedup.", "ae_idf", True, True, True, True, False),
        ("B", "5. No Syllabus Multiplier", "ae_idf", True, True, False, True, True),
        ("B", "6. No Stop-Word Filter", "ae_idf", True, False, True, True, True),
    ]

    stored_ndcg: dict[str, list[float]] = {}
    stored_p1: dict[str, list[float]] = {}
    per_course_full: dict[str, dict[str, list[float]]] = {}
    per_course_mc: dict[str, dict[str, list[float]]] = {}

    print(f"\n=== EXPANDED TABLE III (Parts A & B) — Cross-Course Pool ({len(chunks)} Chunks, N = {len(queries)}, LSA fit = {lsa_fit_ms:.1f} ms) ===")
    print(f"{'Method / Configuration':30s} {'P@1 [95% CI]':22s} {'R@3':>8s} {'nDCG@5':>8s} {'Time (ms)':>10s}")
    print("-" * 94)

    current_part = ""
    for part, label, method, use_exp, sw, syl, fresh, dedup in configs_ab:
        if part != current_part:
            current_part = part
            print(
                f"A. Unfiltered Cross-Course Pool ({len(chunks)} Chunks, N = {len(queries)})"
                if part == "A"
                else "B. Six-Component Removal Ablation (Expanded Cross-Course)"
            )
        p1_list: list[float] = []
        r3_list: list[float] = []
        ndcg_list: list[float] = []
        t_start = time.perf_counter()
        lex_idx = cross_lex_stop if sw else cross_lex_nostop
        for qi, q in enumerate(queries):
            q_str = q["exp_q"] if use_exp else q["raw_q"]
            order = exp1.rank_pool(
                chunks,
                q_str,
                method=method,
                enable_stop_words=sw,
                enable_syllabus_boost=syl,
                enable_freshness_boost=fresh,
                enable_dedup=dedup,
                unique_query_tokens=False,
                lsa_cache=cross_lsa_cache if method == "lsa" else None,
                lex_index=lex_idx if method not in ("head", "lsa") else None,
            )
            p1, r3, ndcg = exp1.compute_metrics(order, rel_matrix[qi])
            p1_list.append(p1)
            r3_list.append(r3)
            ndcg_list.append(ndcg)
            if label == "AgentExam Full":
                b = per_course_full.setdefault(q["code"], {"p1": [], "r3": [], "ndcg": []})
                b["p1"].append(p1)
                b["r3"].append(r3)
                b["ndcg"].append(ndcg)
            elif label == "AgentExam Multi-Course*":
                b = per_course_mc.setdefault(q["code"], {"p1": [], "r3": [], "ndcg": []})
                b["p1"].append(p1)
                b["r3"].append(r3)
                b["ndcg"].append(ndcg)
        elapsed_ms = (time.perf_counter() - t_start) * 1000.0
        stored_ndcg[label] = ndcg_list
        stored_p1[label] = p1_list
        ci_lo, ci_hi = exp1.unit_clustered_bootstrap_ci(p1_list, unit_ids, args.resamples, args.seed)
        p1_str = f"{100.0 * exp1.mean(p1_list):5.1f}% [{ci_lo:4.1f}, {ci_hi:4.1f}]"
        print(
            f"  {label:28s} {p1_str:22s} {100.0 * exp1.mean(r3_list):7.1f}% "
            f"{100.0 * exp1.mean(ndcg_list):7.1f}% {elapsed_ms:9.2f}"
        )

    # Part C: Deployed Subject-Scoped Pool
    print("C. Deployed Subject-Scoped Pool (Per-Course Chunks)")
    scoped_chunks: dict[str, list[dict[str, Any]]] = {}
    scoped_lsa: dict[str, dict[str, Any]] = {}
    scoped_lex: dict[str, dict[str, Any]] = {}
    for ch in chunks:
        scoped_chunks.setdefault(ch["subjectId"], []).append(ch)
    for sid, clist in scoped_chunks.items():
        scoped_lsa[sid] = exp1.build_lsa_cache(clist)
        scoped_lex[sid] = exp1.build_lexical_index(clist, True)

    for label, method, use_exp, syl in [
        ("TF-IDF (Scoped)", "tfidf", False, False),
        ("Okapi BM25 (Scoped)", "bm25", False, False),
        ("Unweighted Overlap (Scoped)", "overlap", False, False),
        ("Char 4-gram LSA (Scoped)", "lsa", False, False),
        ("AgentExam Raw IDF (Scoped)", "ae_idf", False, False),
        ("AgentExam Full (Scoped)", "ae_idf", True, True),
    ]:
        p1_l, r3_l, ndcg_l = [], [], []
        t_start = time.perf_counter()
        for qi, q in enumerate(queries):
            sid = q["subjectId"]
            sub_chunks = scoped_chunks[sid]
            sub_rels = [rel_matrix[qi][idx] for idx, ch in enumerate(chunks) if ch["subjectId"] == sid]
            q_str = q["exp_q"] if use_exp else q["raw_q"]
            order = exp1.rank_pool(
                sub_chunks,
                q_str,
                method=method,
                enable_stop_words=True,
                enable_syllabus_boost=syl,
                enable_freshness_boost=True,
                enable_dedup=True,
                unique_query_tokens=False,
                lsa_cache=scoped_lsa[sid] if method == "lsa" else None,
                lex_index=scoped_lex[sid] if method != "lsa" else None,
            )
            p1, r3, ndcg = exp1.compute_metrics(order, sub_rels)
            p1_l.append(p1)
            r3_l.append(r3)
            ndcg_l.append(ndcg)
        elapsed_ms = (time.perf_counter() - t_start) * 1000.0
        ci_lo, ci_hi = exp1.unit_clustered_bootstrap_ci(p1_l, unit_ids, args.resamples, args.seed)
        p1_str = f"{100.0 * exp1.mean(p1_l):5.1f}% [{ci_lo:4.1f}, {ci_hi:4.1f}]"
        print(f"  {label:28s} {p1_str:22s} {100.0 * exp1.mean(r3_l):7.1f}% {100.0 * exp1.mean(ndcg_l):7.1f}% {elapsed_ms:9.2f}")

    # Per-course table
    print("\n=== EXPANDED PER-COURSE BREAKDOWN (AgentExam Full vs Multi-Course* [No Syl. + No SW]) ===")
    print(f"{'Course':8s} {'Chunks':>6s} {'N':>4s} {'Full P@1':>9s} {'Full R@3':>9s} {'Full nDCG@5':>12s} | {'MC* P@1':>8s} {'MC* R@3':>8s} {'MC* nDCG@5':>11s}")
    print("-" * 94)
    for code in ["CSE021", "CSE356", "CSE357", "CSE012"]:
        bf = per_course_full[code]
        bm = per_course_mc[code]
        print(
            f"{code:8s} {chunks_by_course[code]:6d} {len(bf['p1']):4d} "
            f"{100*exp1.mean(bf['p1']):8.1f}% {100*exp1.mean(bf['r3']):8.1f}% {100*exp1.mean(bf['ndcg']):11.1f}% | "
            f"{100*exp1.mean(bm['p1']):7.1f}% {100*exp1.mean(bm['r3']):7.1f}% {100*exp1.mean(bm['ndcg']):10.1f}%"
        )
    print("-" * 94)
    print(
        f"{'Overall':8s} {len(chunks):6d} {len(queries):4d} "
        f"{100*exp1.mean(stored_p1['AgentExam Full']):8.1f}% "
        f"{100*exp1.mean([v for c in per_course_full.values() for v in c['r3']]):8.1f}% "
        f"{100*exp1.mean(stored_ndcg['AgentExam Full']):11.1f}% | "
        f"{100*exp1.mean(stored_p1['AgentExam Multi-Course*']):7.1f}% "
        f"{100*exp1.mean([v for c in per_course_mc.values() for v in c['r3']]):7.1f}% "
        f"{100*exp1.mean(stored_ndcg['AgentExam Multi-Course*']):10.1f}%"
    )

    # Paired Wilcoxon tests on nDCG@5
    print("\n=== PAIRED TWO-SIDED WILCOXON SIGNED-RANK TESTS (nDCG@5, Expanded 4-Year Corpus) ===")
    for lhs, rhs in [
        ("AgentExam Full", "Okapi BM25 (Raw Query)"),
        ("AgentExam Full", "Okapi BM25 (+ Expansion)"),
        ("AgentExam Full", "TF-IDF (Raw Query)"),
        ("AgentExam Full", "Char 4-gram LSA / SVD"),
        ("AgentExam Multi-Course*", "AgentExam Full"),
        ("AgentExam Multi-Course*", "Okapi BM25 (+ Expansion)"),
    ]:
        n_nz, wp, wm, z, p = exp1.paired_wilcoxon_two_sided(stored_ndcg[lhs], stored_ndcg[rhs])
        diff = 100.0 * (exp1.mean(stored_ndcg[lhs]) - exp1.mean(stored_ndcg[rhs]))
        print(f"  {lhs:24s} vs {rhs:25s}: delta={diff:+5.1f} pts, n_nz={n_nz:2d}, W+={wp:6.1f}, W-={wm:6.1f}, z={z:6.2f}, p={p:.4g}")

    # 5. Experiment 3: Longitudinal 4-Year PYQ Extraction, Topic-Alignment & Recurrence Audit
    print("\n=== EXPERIMENT 3: LONGITUDINAL 4-YEAR PYQ EXTRACTION & TOPIC-ALIGNMENT AUDIT (2021–2025) ===")
    strict_aligned = 0
    acronym_aligned = 0
    per_course_align: dict[str, list[int]] = {}
    for q in extracted_qs:
        t_stems = {tok[:5] for tok in exp1.tokenize(q["topic"], True)}
        q_stems_strict = {tok[:5] for tok in exp1.tokenize(q["text"], True)}
        q_stems_acr = {tok[:5] for tok in exp1.tokenize(expand_acronyms(q["text"]), True)}
        s_hit = 1 if (t_stems & q_stems_strict) else 0
        a_hit = 1 if (t_stems & q_stems_acr) else 0
        strict_aligned += s_hit
        acronym_aligned += a_hit
        per_course_align.setdefault(q["courseCode"], []).append(a_hit)

    lat_list = sorted(s["latency_s"] for s in extraction_stats)
    q_counts = [s["count"] for s in extraction_stats]
    rec_1 = sum(1 for t in all_topics if t["pyqPaperCount"] >= 1)
    rec_2 = sum(1 for t in all_topics if t["pyqPaperCount"] >= 2)
    rec_3 = sum(1 for t in all_topics if t["pyqPaperCount"] >= 3)
    rec_4 = sum(1 for t in all_topics if t["pyqPaperCount"] >= 4)

    # Multi-year courses only (CSE021, CSE356, CSE357: 60 topics across 5-7 papers each)
    my_topics = [t for t in all_topics if t["courseCode"] in ("CSE021", "CSE356", "CSE357")]
    my_rec_2 = sum(1 for t in my_topics if t["pyqPaperCount"] >= 2)
    my_rec_3 = sum(1 for t in my_topics if t["pyqPaperCount"] >= 3)
    w_vals = [float(t["weightage"]) for t in my_topics]
    f_vals = [float(t["pyqPaperCount"]) for t in my_topics]
    r_wf = pearson_r(w_vals, f_vals)
    rho_wf = spearman_rho(w_vals, f_vals)

    print(f"  Model / Provider              : {structured['model']} (BharatCode)")
    print(f"  Papers processed              : {len(extraction_stats)} authentic university PYQ PDFs (2021-22 to 2024-25)")
    print(f"  Total verbatim PYQs extracted : {len(extracted_qs)} (mean {exp1.mean(q_counts):.1f}/paper, range {min(q_counts)}–{max(q_counts)})")
    print(f"  Per-paper extraction latency  : median {lat_list[len(lat_list)//2]:.2f}s, mean {exp1.mean(lat_list):.2f}s (range {lat_list[0]:.2f}–{lat_list[-1]:.2f}s)")
    print(f"  Strict 5-char stem alignment  : {strict_aligned}/{len(extracted_qs)} ({100.0*strict_aligned/len(extracted_qs):.1f}%)")
    print(f"  Acronym-expanded alignment    : {acronym_aligned}/{len(extracted_qs)} ({100.0*acronym_aligned/len(extracted_qs):.1f}%)")
    for code in ["CSE021", "CSE356", "CSE357", "CSE012"]:
        arr = per_course_align.get(code, [])
        print(f"    {code}: {sum(arr)}/{len(arr)} ({100.0*sum(arr)/max(1,len(arr)):.1f}%) acronym-expanded alignment")
    print(f"  Topic coverage (all 80 topics): >=1 paper: {rec_1}/80 ({100*rec_1/80:.1f}%), >=2 papers: {rec_2}/80 ({100*rec_2/80:.1f}%), >=3 papers: {rec_3}/80 ({100*rec_3/80:.1f}%), >=4 papers: {rec_4}/80 ({100*rec_4/80:.1f}%)")
    print(f"  Multi-year courses (60 topics): >=2 papers: {my_rec_2}/60 ({100*my_rec_2/60:.1f}%), >=3 papers: {my_rec_3}/60 ({100*my_rec_3/60:.1f}%)")
    print(f"  Weightage w_t vs PYQ freq f_t : Pearson r = {r_wf:.3f}, Spearman rho = {rho_wf:.3f}")
    print("\n  Top-3 Recurring Topics per Multi-Year Course (Priority = w_t + 2*f_t^PYQ):")
    for code in ["CSE021", "CSE356", "CSE357"]:
        top3 = sorted([t for t in all_topics if t["courseCode"] == code], key=lambda x: (x["pyqPaperCount"], x["pyqQuestionCount"], x["priority"]), reverse=True)[:3]
        for t in top3:
            print(f"    {code} | {t['name'][:46]:46s} | papers={t['pyqPaperCount']} | Qs={t['pyqQuestionCount']:2d} | w={t['weightage']:2d} | P={t['priority']:2d}")


if __name__ == "__main__":
    main()
