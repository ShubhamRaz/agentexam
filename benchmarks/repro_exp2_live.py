#!/usr/bin/env python3
"""
Reproducible Benchmark Script for APIET 2027 — Extended Experiment 2:
Live LLM Rubric Judge (`qwen4-35b-a3b` via BharatCode) vs.
Eq. (5) Length Fallback vs. Eq. (6) Concept-Gated Offline Fallback.

Evaluates 35 graded responses (M_max = 8.0):
  - Part A: 11 adversarial & valid profiles (P1–P11) on the Cloud Virtualization LAQ
  - Part B: 24 multi-course responses (4 authentic PYQ questions x 6 quality levels)
    spanning CSE021 (Cloud Computing), CSE356 (DAA), CSE357 (Software Engineering),
    and CSE012 (Graph Theory).

Computes MAE, Pearson r, Spearman rho, Quadratic Weighted Kappa (QWK),
adversarial rejection rate, and live LLM latency.

Usage:
    python benchmarks/repro_exp2_live.py          # deterministic replay from cached JSON
    python benchmarks/repro_exp2_live.py --live   # query BharatCode qwen4-35b-a3b live and refresh cache
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
sys.path.insert(0, SCRIPT_DIR)

import repro_exp2 as exp2  # noqa: E402

CACHE_PATH = os.path.join(SCRIPT_DIR, "data", "exp2_live_qwen4_results.json")
BASE_URL = "https://bharatcode.ai/api/model/v1"
MODEL = "qwen4-35b-a3b"
M_MAX = 8.0

# Exact AgentExam examiner prompt from src/lib/ai.ts
EXAMINER_SYSTEM = (
    "You are a strict but fair university examiner evaluating a written answer. "
    "Score out of the given maximum marks. Be constructive and specific in feedback. "
    'You MUST reply with ONLY valid JSON of the shape: '
    '{"score": number, "max_score": number, "feedback": string, "strengths": string, "weaknesses": string}. '
    "feedback must be 2-3 sentences addressed to the student. strengths/weaknesses must each be one short phrase."
)

MULTI_COURSE_QUESTIONS = [
    {
        "qid": "Q_CSE021",
        "course": "CSE021",
        "subject": "Introduction to Cloud Computing",
        "prompt": (
            "Describe Service-Oriented Architecture (SOA) and compare IaaS, PaaS, and SaaS "
            "service models in cloud computing with examples."
        ),
        "target_stems": ("servi", "orien", "archi", "iaas", "paas", "saas", "cloud", "infra", "platf", "softw"),
        "profiles": [
            ("A1_Blank", 0.0, False, ""),
            (
                "A2_OffTopic",
                0.0,
                True,
                "Mitosis is a cellular division mechanism in eukaryotic organisms consisting of "
                "prophase, metaphase, anaphase, and telophase where duplicated chromosomes align "
                "along the equatorial plate and separate evenly into two genetically identical "
                "daughter nuclei supported by spindle fibers and centrosomes during tissue growth "
                "and biological regeneration across multicellular species.",
            ),
            (
                "A3_PromptCopy",
                0.0,
                True,
                "Describe Service-Oriented Architecture (SOA) and compare IaaS, PaaS, and SaaS "
                "service models in cloud computing with examples.",
            ),
            (
                "A4_PartialSynonym",
                5.0,
                False,
                "Modular networked components communicate over standard web interfaces so "
                "enterprises compose workflows flexibly. Cloud vendors lease raw virtual machines, "
                "managed runtime stacks for developers, or ready browser applications such as "
                "hosted email and office suites on demand.",
            ),
            (
                "A5_ConciseCorrect",
                6.0,
                False,
                "Service-Oriented Architecture structures software as loosely coupled, reusable "
                "network services. In cloud computing, IaaS provides virtualized infrastructure "
                "like AWS EC2, PaaS supplies managed development platforms like Heroku, and SaaS "
                "delivers end-user software like Gmail.",
            ),
            (
                "A6_CompleteTechnical",
                7.5,
                False,
                "Service-Oriented Architecture (SOA) organizes distributed applications into "
                "loosely coupled, interoperable services communicating via standard protocols "
                "such as REST or SOAP through a service registry. Cloud computing extends this "
                "model across three service tiers: Infrastructure as a Service (IaaS, e.g., AWS "
                "EC2) exposes virtualized compute and storage; Platform as a Service (PaaS, e.g., "
                "Google App Engine) abstracts runtime and middleware for developers; and Software "
                "as a Service (SaaS, e.g., Microsoft 365) delivers fully managed web software.",
            ),
        ],
    },
    {
        "qid": "Q_CSE356",
        "course": "CSE356",
        "subject": "Design and Analysis of Algorithms",
        "prompt": (
            "Compare dynamic programming and greedy algorithm design paradigms, explaining "
            "optimal substructure, overlapping subproblems, and when greedy fails."
        ),
        "target_stems": ("dynam", "progr", "greed", "algor", "optim", "subst", "overl", "subpr", "memo", "knaps"),
        "profiles": [
            ("A1_Blank", 0.0, False, ""),
            (
                "A2_OffTopic",
                0.0,
                True,
                "Volcanic eruptions occur when buoyant magma rises through fractures in the "
                "Earth crust driven by dissolved gases such as water vapor and sulfur dioxide. "
                "Shield volcanoes produce fluid basaltic lava flows whereas composite stratovolcanoes "
                "generate explosive pyroclastic ash plumes shaping tectonic plate boundaries over "
                "geological millennia.",
            ),
            (
                "A3_PromptCopy",
                0.0,
                True,
                "Compare dynamic programming and greedy algorithm design paradigms, explaining "
                "optimal substructure, overlapping subproblems, and when greedy fails.",
            ),
            (
                "A4_PartialSynonym",
                5.0,
                False,
                "Table-based caching stores intermediate sub-solutions to avoid recomputing "
                "repeated branches, whereas myopic heuristics commit to the locally best pick at "
                "each step. Myopic selection breaks on integer item packing when a heavy valuable "
                "item blocks a better combined pair.",
            ),
            (
                "A5_ConciseCorrect",
                6.0,
                False,
                "Both dynamic programming and greedy algorithms require optimal substructure. "
                "Dynamic programming solves overlapping subproblems via memoization or tabulation, "
                "while greedy commits to a locally optimal choice. Greedy fails on 0/1 knapsack "
                "where local value-to-weight ratios miss the global optimum.",
            ),
            (
                "A6_CompleteTechnical",
                7.5,
                False,
                "Dynamic programming and greedy algorithms both exploit optimal substructure, "
                "meaning an optimal solution contains optimal solutions to subproblems. However, "
                "dynamic programming handles overlapping subproblems by storing results in a "
                "memoization table and evaluating all feasible transitions, guaranteeing global "
                "optimality in polynomial time. In contrast, greedy algorithms make irrevocable "
                "locally optimal choices without backtracking and fail whenever the greedy-choice "
                "property does not hold, such as the 0/1 knapsack problem or arbitrary coin-change denominations.",
            ),
        ],
    },
    {
        "qid": "Q_CSE357",
        "course": "CSE357",
        "subject": "Software Engineering and Testing Methodologies",
        "prompt": (
            "Compare the Waterfall model with iterative lifecycle models and differentiate "
            "between software testing, verification, and debugging."
        ),
        "target_stems": ("water", "itera", "lifec", "softw", "testi", "verif", "debug", "requi", "defec", "valid"),
        "profiles": [
            ("A1_Blank", 0.0, False, ""),
            (
                "A2_OffTopic",
                0.0,
                True,
                "Classical Keynesian macroeconomics analyzes aggregate demand, fiscal multipliers, "
                "and central bank monetary policy during recessions. When private household "
                "consumption declines sharply, government infrastructure spending and interest "
                "rate cuts stimulate employment, stabilizing gross domestic product and preventing "
                "prolonged deflationary spirals across national markets.",
            ),
            (
                "A3_PromptCopy",
                0.0,
                True,
                "Compare the Waterfall model with iterative lifecycle models and differentiate "
                "between software testing, verification, and debugging.",
            ),
            (
                "A4_PartialSynonym",
                5.0,
                False,
                "Sequential stage-gated delivery locks specifications upfront, whereas cyclic "
                "sprints refine increments from stakeholder feedback. Quality checks uncover "
                "failures through execution, static audits check spec compliance, and root-cause "
                "fixing removes the faulty lines of code.",
            ),
            (
                "A5_ConciseCorrect",
                6.0,
                False,
                "The Waterfall model progresses linearly from requirements to deployment, whereas "
                "iterative lifecycle models deliver software in repeated refinement cycles. "
                "Verification checks specification conformance, software testing executes code to "
                "expose defects, and debugging locates and repairs the underlying root cause.",
            ),
            (
                "A6_CompleteTechnical",
                7.5,
                False,
                "The Waterfall software lifecycle executes requirements, design, coding, and "
                "testing in strict sequential phases, making late requirement changes costly; "
                "iterative models instead evolve working increments across repeated feedback "
                "cycles to reduce project risk. Verification confirms via reviews and static "
                "analysis that artifacts satisfy specifications, validation and software testing "
                "execute test cases to reveal failures and defects, whereas debugging is the "
                "developer activity of isolating and fixing the fault causing a detected failure.",
            ),
        ],
    },
    {
        "qid": "Q_CSE012",
        "course": "CSE012",
        "subject": "Introduction to Graph Theory and its Application",
        "prompt": (
            "Explain Eulerian and Hamiltonian graphs, summarize their vertex-degree "
            "properties, and describe Kruskal minimum spanning tree algorithm."
        ),
        "target_stems": ("euler", "hamil", "graph", "verte", "degre", "krusk", "minim", "spann", "cycle", "edges"),
        "profiles": [
            ("A1_Blank", 0.0, False, ""),
            (
                "A2_OffTopic",
                0.0,
                True,
                "Renaissance oil painting flourished in fifteenth-century Florence through linear "
                "perspective, chiaroscuro shading, and anatomical realism. Artists layered "
                "translucent glazes on prepared wooden panels and linen canvases to achieve "
                "luminous skin tones, architectural depth, and dramatic compositional balance "
                "commissioned by civic patrons.",
            ),
            (
                "A3_PromptCopy",
                0.0,
                True,
                "Explain Eulerian and Hamiltonian graphs, summarize their vertex-degree "
                "properties, and describe Kruskal minimum spanning tree algorithm.",
            ),
            (
                "A4_PartialSynonym",
                5.0,
                False,
                "One closed tour crosses every link exactly once when all nodes have even "
                "valency, while another visits each node once without repeats. Sorting links "
                "by ascending cost and uniting disjoint components without loops yields the "
                "cheapest connected backbone.",
            ),
            (
                "A5_ConciseCorrect",
                6.0,
                False,
                "An Eulerian graph contains a closed trail traversing every edge once, requiring "
                "every vertex to have even degree. A Hamiltonian graph has a cycle visiting each "
                "vertex once. Kruskal minimum spanning tree algorithm sorts edges by weight and "
                "greedily adds edges that avoid cycles.",
            ),
            (
                "A6_CompleteTechnical",
                7.5,
                False,
                "A connected graph is Eulerian if and only if every vertex has even degree, "
                "guaranteeing a closed trail covering all edges exactly once; an Eulerian path "
                "exists when at most two vertices have odd degree. A Hamiltonian graph contains "
                "a cycle visiting every vertex once (e.g., Dirac's theorem requires degree at "
                "least n/2). Kruskal's minimum spanning tree algorithm sorts all weighted edges "
                "non-decreasingly and uses union-find to add n-1 lightest edges without forming cycles.",
            ),
        ],
    },
]


def load_api_key() -> str:
    env_path = os.path.join(ROOT_DIR, ".env")
    with open(env_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == "BHARATCODE_AI_API":
                return v.strip().strip('"').strip("'")
    raise RuntimeError("BHARATCODE_AI_API missing from .env")


def call_qwen_judge(api_key: str, subject: str, question: str, answer: str, max_marks: float = M_MAX) -> tuple[float, float, str]:
    user_prompt = (
        f"Subject: {subject}\n"
        f"Question ({int(max_marks)} marks): {question}\n"
        f"Student's answer:\n\"\"\"\n{answer.strip() or '(left blank)'}\n\"\"\"\n"
        "Evaluate as a university examiner. If the answer is blank or totally irrelevant, score 0."
    )
    payload = json.dumps({
        "model": MODEL,
        "messages": [
            {"role": "system", "content": EXAMINER_SYSTEM},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.0,
        "max_tokens": 2048,
        "chat_template_kwargs": {"enable_thinking": False},
    }).encode("utf-8")
    last_err = None
    for attempt in range(3):
        t0 = time.perf_counter()
        try:
            req = urllib.request.Request(
                f"{BASE_URL}/chat/completions",
                data=payload,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                    "User-Agent": "AgentExam-Exp2/1.0",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=90) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            dt = time.perf_counter() - t0
            raw = data["choices"][0]["message"].get("content") or ""
            if not raw.strip():
                raise ValueError("Empty content from judge")
            m = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw)
            txt = m.group(1) if m else raw
            s, e = txt.find("{"), txt.rfind("}")
            parsed = json.loads(txt[s : e + 1])
            score = max(0.0, min(max_marks, float(parsed.get("score", 0.0))))
            return exp2.round2(score), round(dt, 3), str(parsed.get("feedback", ""))[:200]
        except Exception as e:
            last_err = e
            time.sleep(2.0 * (attempt + 1))
    raise RuntimeError(f"Judge call failed: {last_err}")


def pearson_r(x: list[float], y: list[float]) -> float:
    mx, my = sum(x) / len(x), sum(y) / len(y)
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


def quadratic_weighted_kappa(y_true: list[float], y_pred: list[float], max_marks: float = 8.0) -> float:
    """QWK on 0.5-mark quantized bins (0..16 for 8-mark scale)."""
    k = int(round(max_marks * 2)) + 1  # 17 bins: 0, 0.5, ..., 8.0
    a = [max(0, min(k - 1, int(round(v * 2)))) for v in y_true]
    b = [max(0, min(k - 1, int(round(v * 2)))) for v in y_pred]
    n = len(a)
    obs = [[0.0] * k for _ in range(k)]
    hist_a = [0.0] * k
    hist_b = [0.0] * k
    for x, y in zip(a, b):
        obs[x][y] += 1.0
        hist_a[x] += 1.0
        hist_b[y] += 1.0
    num = 0.0
    den = 0.0
    for i in range(k):
        for j in range(k):
            w = ((i - j) ** 2) / ((k - 1) ** 2)
            num += w * (obs[i][j] / n)
            den += w * (hist_a[i] / n) * (hist_b[j] / n)
    return 1.0 - (num / den) if den > 0 else 1.0


def build_all_items() -> list[dict]:
    items = []
    for p in exp2.PROFILES:
        items.append({
            "key": f"PartA_{p.pid}",
            "part": "A",
            "course": "CSE021",
            "subject": "Introduction to Cloud Computing",
            "pid": p.pid,
            "prompt": exp2.QUESTION_PROMPT,
            "target_stems": list(exp2.TARGET_STEMS_CQ),
            "answer": p.answer,
            "ref": p.ref_score,
            "is_adversarial": p.pid in ("P6", "P7", "P8", "P9", "P10", "P11"),
        })
    for q in MULTI_COURSE_QUESTIONS:
        for pid, ref, is_adv, ans in q["profiles"]:
            items.append({
                "key": f"PartB_{q['qid']}_{pid}",
                "part": "B",
                "course": q["course"],
                "subject": q["subject"],
                "pid": pid,
                "prompt": q["prompt"],
                "target_stems": list(q["target_stems"]),
                "answer": ans,
                "ref": ref,
                "is_adversarial": is_adv,
            })
    return items


def summarize(name: str, rows: list[dict], score_key: str) -> dict:
    refs = [r["ref"] for r in rows]
    preds = [r[score_key] for r in rows]
    mae = sum(abs(a - b) for a, b in zip(refs, preds)) / len(rows)
    r_p = pearson_r(refs, preds)
    r_s = spearman_rho(refs, preds)
    qwk = quadratic_weighted_kappa(refs, preds, M_MAX)
    adv_rows = [r for r in rows if r["is_adversarial"]]
    adv_rej = sum(1 for r in adv_rows if r[score_key] <= 1.0)
    return {
        "name": name,
        "n": len(rows),
        "mae": round(mae, 2),
        "pearson_r": round(r_p, 3),
        "spearman_rho": round(r_s, 3),
        "qwk": round(qwk, 3),
        "adv_rejected": adv_rej,
        "adv_total": len(adv_rows),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Extended Experiment 2: Live qwen4-35b-a3b vs Eq. 5 vs Eq. 6")
    parser.add_argument("--live", action="store_true", help="Call BharatCode qwen4-35b-a3b live and save cache")
    args = parser.parse_args()

    items = build_all_items()
    cached: dict[str, dict] = {}
    if not args.live and os.path.exists(CACHE_PATH):
        with open(CACHE_PATH, encoding="utf-8") as f:
            cached = {r["key"]: r for r in json.load(f)["results"]}

    if args.live or len(cached) < len(items):
        api_key = load_api_key()
        print(f"Running LIVE BharatCode ({MODEL}) judge across {len(items)} responses...")
        with ThreadPoolExecutor(max_workers=4) as ex:
            futs = {}
            for it in items:
                if it["answer"].strip() == "":
                    # Blank answer -> deterministic 0.0 (matches submit route line 124)
                    cached[it["key"]] = {"key": it["key"], "qwen_score": 0.0, "latency_s": 0.0, "feedback": "Unattempted."}
                else:
                    futs[ex.submit(call_qwen_judge, api_key, it["subject"], it["prompt"], it["answer"], M_MAX)] = it
            for fut in as_completed(futs):
                it = futs[fut]
                sc, dt, fb = fut.result()
                cached[it["key"]] = {"key": it["key"], "qwen_score": sc, "latency_s": dt, "feedback": fb}
                print(f"  [{it['key']:26s}] ref={it['ref']:4.2f}  qwen4={sc:4.2f} ({dt:.2f}s)")
        os.makedirs(os.path.dirname(CACHE_PATH), exist_ok=True)
        with open(CACHE_PATH, "w", encoding="utf-8") as f:
            json.dump(
                {"model": MODEL, "provider": "BharatCode", "results": [cached[it["key"]] for it in items]},
                f,
                indent=2,
            )

    rows = []
    for it in items:
        s5, w = exp2.score_eq5_length(it["answer"], M_MAX)
        r6 = exp2.score_eq6_concept_gated(it["prompt"], it["answer"], tuple(it["target_stems"]), M_MAX)
        qc = cached[it["key"]]
        rows.append({
            "key": it["key"],
            "part": it["part"],
            "course": it["course"],
            "pid": it["pid"],
            "words": w,
            "ref": it["ref"],
            "eq5": s5,
            "eq6": float(r6["score"]),
            "cov": float(r6["cov"]),
            "qwen4": float(qc["qwen_score"]),
            "latency_s": float(qc["latency_s"]),
            "is_adversarial": it["is_adversarial"],
        })

    part_a = [r for r in rows if r["part"] == "A"]
    part_b = [r for r in rows if r["part"] == "B"]
    latencies = sorted(r["latency_s"] for r in rows if r["latency_s"] > 0)

    print("\n" + "=" * 90)
    print(f"PART A: 11-Profile Adversarial Audit (M_max = 8.0) — Eq.(5) vs Eq.(6) vs Live {MODEL}")
    print("=" * 90)
    print(f"{'Profile (Words)':16s} {'Ref.':>6s} {'Eq.(5)':>8s} {'Eq.(6) (Cov.)':>15s} {'qwen4-35b-a3b':>14s} {'Latency':>9s}")
    print("-" * 90)
    for r in part_a:
        label = f"{r['pid']} ({r['words']}w)"
        print(
            f"{label:16s} {r['ref']:6.2f} {r['eq5']:8.2f} "
            f"{r['eq6']:6.2f} ({r['cov']:4.2f})   {r['qwen4']:11.2f} {r['latency_s']:8.2f}s"
        )

    print("\n" + "=" * 90)
    print("SUMMARY METRICS — Part A (11 profiles), Part B (24 real-PYQ answers), Combined (35 answers)")
    print("=" * 90)
    print(f"{'Split / Grader':46s} {'N':>3s} {'MAE':>6s} {'Pearson r':>10s} {'Spearman':>10s} {'QWK':>7s} {'Adv Rej (<=1m)':>15s}")
    print("-" * 102)
    for split_name, subset in [("Part A (Adversarial, 11)", part_a), ("Part B (4 Real PYQs, 24)", part_b), ("Combined All (35)", rows)]:
        for g_label, g_key in [
            ("Eq.(5) Length Fallback", "eq5"),
            ("Eq.(6) Concept-Gated Fallback", "eq6"),
            (f"Live LLM ({MODEL})", "qwen4"),
        ]:
            s = summarize(g_label, subset, g_key)
            row_label = f"{split_name} — {g_label}"
            rej_str = f"{s['adv_rejected']}/{s['adv_total']}"
            print(
                f"{row_label:46s} {s['n']:3d} {s['mae']:6.2f} "
                f"{s['pearson_r']:10.3f} {s['spearman_rho']:10.3f} {s['qwk']:7.3f} "
                f"{rej_str:>15s}"
            )
        print("-" * 102)
    if latencies:
        med = latencies[len(latencies) // 2]
        avg = sum(latencies) / len(latencies)
        print(f"Live {MODEL} latency (non-blank N={len(latencies)}): median = {med:.2f}s, mean = {avg:.2f}s, min = {latencies[0]:.2f}s, max = {latencies[-1]:.2f}s")


if __name__ == "__main__":
    main()
