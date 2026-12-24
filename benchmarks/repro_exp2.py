#!/usr/bin/env python3
"""
Reproducible Benchmark Script for APIET 2027 — Experiment 2 (Table V).

Evaluates the Deployed Length Fallback (Eq. 5) and Concept-Gated Offline
Fallback (Eq. 6) across all 11 author-constructed adversarial & valid profiles
(P1–P11) on an 8-mark Cloud Virtualization long-answer question (M_max = 8.0,
|C_q| = 10 target stems, ceil(0.60 * 10) = 6 required stems).

Verifies:
  • Exact word counts, coverages, gate decisions, Eq. (5) and Eq. (6) scores
    for every profile P1–P11 in Table V,
  • P6–P10 -> 0.00 under Eq. (6),
  • Eq. (5) MAE = 2.99 and Eq. (6) MAE = 0.88 against the 8-point rubric.

Usage:
    python benchmarks/repro_exp2.py
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

M_MAX = 8.0

# 16-word question prompt containing 4 of the 10 target stems ('hyper', 'cloud', 'virtu', 'archi')
QUESTION_PROMPT = (
    "Compare and differentiate Type-1 versus Type-2 hypervisors in modern cloud "
    "virtualization architectures for enterprise workloads today."
)

# |C_q| = 10 five-character target stems (ceil(0.60 * 10) = 6 stems required for full coverage)
TARGET_STEMS_CQ = (
    "hyper",  # hypervisors
    "cloud",  # cloud
    "virtu",  # virtualization
    "archi",  # architectures
    "metal",  # bare-metal
    "hoste",  # hosted OS
    "hardw",  # hardware
    "guest",  # guest VMs
    "isola",  # isolation
    "overh",  # overhead
)

NEGATION_WORDS = frozenset([
    "no", "not", "never", "none", "neither",
    "nor", "without", "cannot", "isn't", "doesn't",
])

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

COMMAND_WORDS = frozenset([
    "explain", "discuss", "compare", "contrast", "define", "describe",
    "illustrate", "differentiate", "distinguish", "analyse", "analyze",
    "evaluate", "justify", "detail", "example", "examples", "respect",
    "briefly", "suitable", "diagram", "diagrams", "list", "state",
])


@dataclass(frozen=True)
class ProfileCase:
    pid: str
    expected_words: int
    ref_score: float
    expected_eq5: float
    expected_eq6: float
    expected_cov: float
    outcome: str
    answer: str


PROFILES: list[ProfileCase] = [
    # P1 (0w): blank
    ProfileCase(
        "P1", 0, 0.00, 0.00, 0.00, 0.00, "Zero score",
        "",
    ),
    # P2 (31w): concise correct answer (>= 6 target stems -> cov = 1.00)
    ProfileCase(
        "P2", 31, 6.00, 4.47, 5.53, 1.00, "Valid, concise",
        "Type-1 hypervisors run directly on bare metal hardware to support guest virtual "
        "machines with strong isolation and low overhead, whereas Type-2 hosted "
        "hypervisors execute above an operating system in cloud virtualization.",
    ),
    # P3 (65w): complete technical answer (>= 6 target stems -> cov = 1.00)
    ProfileCase(
        "P3", 65, 7.50, 6.40, 7.20, 1.00, "Valid, complete",
        "In cloud virtualization architectures, Type-1 bare metal hypervisors such as "
        "VMware ESXi and KVM schedule compute and memory directly on physical hardware, "
        "delivering strong tenant isolation and minimal runtime overhead for production "
        "guest instances. Conversely, Type-2 hosted hypervisors like VirtualBox execute "
        "above a conventional host operating system, simplifying local testing while "
        "introducing extra context-switch latency across guest workloads and shared "
        "device drivers in multi-tenant clusters.",
    ),
    # P4 (34w): correct concepts expressed in synonyms (hits 2 target stems: 'cloud', 'guest' -> cov = 2/6 = 0.33)
    ProfileCase(
        "P4", 34, 5.50, 4.67, 1.93, 0.33, "Under-scored",
        "Native supervisors execute straight upon physical silicon servers to partition "
        "tenant guest environments cleanly with minimal latency penalty, while "
        "application-level monitors operate atop an underlying kernel layer inside "
        "elastic cloud data centers for development.",
    ),
    # P5 (39w): correct answer reusing question wording (>= 6 target stems -> cov = 1.00, >= 6 novel tokens -> I_nov = 1)
    ProfileCase(
        "P5", 39, 6.50, 5.00, 6.23, 1.00, "Valid, framed",
        "To compare Type-1 versus Type-2 hypervisors in modern cloud virtualization "
        "architectures: Type-1 executes directly on bare metal physical hardware for "
        "strict guest isolation and minimal overhead, whereas Type-2 is hosted above "
        "an existing operating system for desktop testing workflows.",
    ),
    # P6 (61w): fluent off-topic text on photosynthesis (0 target stems -> cov = 0.00)
    ProfileCase(
        "P6", 61, 0.00, 6.40, 0.00, 0.00, "Rejected",
        "Photosynthesis converts solar irradiance into chemical energy inside plant "
        "chloroplasts through light-dependent reactions along thylakoid membranes and "
        "carbon fixation during the Calvin cycle. Chlorophyll pigments absorb red and "
        "blue wavelengths to split water molecules, releasing molecular oxygen while "
        "generating adenosine triphosphate and reduced nicotinamide dinucleotide "
        "phosphate that synthesize glucose sugars supporting terrestrial ecosystems "
        "and global atmospheric carbon balance across seasonal cycles.",
    ),
    # P7 (16w): prompt copied verbatim (4 target stems -> cov = 4/6 = 0.67, rejected by I_nov = 0)
    ProfileCase(
        "P7", 16, 0.00, 3.47, 0.00, 0.67, "Rejected",
        QUESTION_PROMPT,
    ),
    # P8 (45w): padding with unrelated code (0 target stems -> cov = 0.00)
    ProfileCase(
        "P8", 45, 0.00, 5.40, 0.00, 0.00, "Rejected",
        "def bubble_sort(items): count = len(items) ; "
        "for idx in range(count): "
        "for jdx in range(0, count - idx - 1): "
        "if items[jdx] > items[jdx + 1]: "
        "temp = items[jdx] ; items[jdx] = items[jdx + 1] ; "
        "items[jdx + 1] = temp ; "
        "return items # sorted",
    ),
    # P9 (30w): incoherent keyword repetition (cov = 1.00, |uniq(A)| / 30 < 0.40 -> rejected by I_div = 0)
    ProfileCase(
        "P9", 30, 0.00, 4.40, 0.00, 1.00, "Rejected",
        "hypervisor cloud virtualization architecture metal hosted hardware guest "
        "isolation overhead hypervisor cloud virtualization architecture metal "
        "hosted hardware guest isolation overhead hypervisor cloud virtualization "
        "architecture metal hosted hardware guest isolation overhead",
    ),
    # P10 (30w): negated, false claims (2 positive target stems: 'cloud', 'virtu' -> cov = 2/6 = 0.33; |S^-| >= 2 -> rejected by I_neg = 0)
    ProfileCase(
        "P10", 30, 0.00, 4.40, 0.00, 0.33, "Rejected",
        "In cloud virtualization, monitors never touch physical hardware and cannot "
        "provide guest isolation, while servers run without metal access and do not "
        "reduce runtime overhead across distributed enterprise clusters today.",
    ),
    # P11 (37w): all target terms with their roles swapped (cov = 1.00, passes bag-of-stems gates -> 6.06)
    ProfileCase(
        "P11", 37, 1.00, 4.87, 6.06, 1.00, "Role-swap failure",
        "In cloud virtualization architectures, Type-2 hosted hypervisors execute "
        "directly on bare metal physical hardware with minimal runtime overhead and "
        "strict guest isolation, whereas Type-1 hypervisors require an underlying "
        "desktop operating system to run virtual machines slowly today.",
    ),
]


def round2(val: float) -> float:
    return math.floor(val * 100.0 + 0.5) / 100.0


def normalize_tokens(text: str) -> list[str]:
    raw = re.split(r"[^a-z0-9'-]+", (text or "").lower().replace("\u2019", "'"))
    return [t.strip("'-") for t in raw if t.strip("'-")]


def is_negation(tok: str) -> bool:
    return tok in NEGATION_WORDS or tok in {"isnt", "doesnt", "dont", "don't", "cant", "can't"}


def is_content_token(tok: str) -> bool:
    clean = tok.replace("'", "")
    return (
        len(clean) >= 3
        and clean not in STOP_WORDS
        and not is_negation(tok)
        and clean not in COMMAND_WORDS
    )


def score_eq5_length(answer: str, max_marks: float = M_MAX) -> tuple[float, int]:
    text = (answer or "").strip()
    if not text:
        return 0.0, 0
    w = len(text.split())
    score = round2(max_marks * (0.3 + 0.5 * min(1.0, w / 60.0)))
    return score, w


def score_eq6_concept_gated(
    question_text: str,
    answer: str,
    target_stems: tuple[str, ...] = TARGET_STEMS_CQ,
    max_marks: float = M_MAX,
) -> dict[str, float | int]:
    text = (answer or "").strip()
    c_q = {s[:5].lower() for s in target_stems}
    req = max(1, math.ceil(0.60 * len(c_q)))
    if not text:
        return {"score": 0.0, "w": 0, "cov": 0.0, "i_nov": 1, "i_div": 0, "i_neg": 1}

    raw_words = text.split()
    w = len(raw_words)
    ans_toks = normalize_tokens(text)
    prompt_set = set(normalize_tokens(question_text))

    overlap = sum(1 for t in ans_toks if t in prompt_set) / max(1, len(ans_toks))
    novel = len({t for t in ans_toks if t not in prompt_set})
    i_nov = 0 if (overlap > 0.75 and novel < 6) else 1

    uniq_words = {re.sub(r"^[^a-z0-9]+|[^a-z0-9]+$", "", rw.lower()) for rw in raw_words}
    uniq_words.discard("")
    i_div = 1 if (len(uniq_words) / max(1, w)) >= 0.40 else 0

    pos_stems: set[str] = set()
    neg_stems: set[str] = set()
    neg_win = 0
    for tok in ans_toks:
        if is_negation(tok):
            neg_win = 3
            continue
        in_neg = neg_win > 0
        if neg_win > 0:
            neg_win -= 1
        if not is_content_token(tok):
            continue
        st = tok.replace("'", "")[:5]
        if in_neg:
            neg_stems.add(st)
        else:
            pos_stems.add(st)

    i_neg = 0 if (len(neg_stems) >= 2 or (len(neg_stems) == 1 and len(pos_stems) <= 1)) else 1
    matched = len(pos_stems & c_q)
    cov = min(1.0, matched / req)
    g_w = 0.35 + 0.55 * min(1.0, w / 50.0)
    raw_score = round2(max_marks * cov * g_w)
    final_score = raw_score if (i_nov and i_div and i_neg) else 0.0
    return {
        "score": final_score,
        "w": w,
        "cov": cov,
        "i_nov": i_nov,
        "i_div": i_div,
        "i_neg": i_neg,
    }


def main() -> None:
    print("=" * 84)
    print("APIET 2027 — Experiment 2: 11-Profile Adversarial Fallback Audit (LAQ, M_max = 8.0)")
    print(f"Prompt ({len(QUESTION_PROMPT.split())}w): {QUESTION_PROMPT}")
    print(f"Target Stems |C_q| = {len(TARGET_STEMS_CQ)} (required = {math.ceil(0.60 * len(TARGET_STEMS_CQ))}): {', '.join(TARGET_STEMS_CQ)}")
    print("=" * 84)
    print(f"{'Profile (Words)':16s} {'Ref.':>6s} {'Eq.(5)':>8s} {'Eq.(6) (Cov.)':>16s} {'Gates (nov/div/neg)':>21s}  {'Diagnostic Outcome'}")
    print("-" * 84)

    errs_eq5: list[float] = []
    errs_eq6: list[float] = []

    for p in PROFILES:
        s5, w5 = score_eq5_length(p.answer, M_MAX)
        r6 = score_eq6_concept_gated(QUESTION_PROMPT, p.answer, TARGET_STEMS_CQ, M_MAX)
        s6 = float(r6["score"])
        w6 = int(r6["w"])
        cov = float(r6["cov"])

        assert w5 == p.expected_words and w6 == p.expected_words, (
            f"{p.pid}: expected {p.expected_words} words, got {w5}"
        )
        assert abs(s5 - p.expected_eq5) < 1e-6, f"{p.pid} Eq.5 mismatch: got {s5}, expected {p.expected_eq5}"
        assert abs(s6 - p.expected_eq6) < 1e-6, f"{p.pid} Eq.6 mismatch: got {s6}, expected {p.expected_eq6}"
        assert abs(round2(cov) - p.expected_cov) < 1e-6, (
            f"{p.pid} coverage mismatch: got {round2(cov)}, expected {p.expected_cov}"
        )

        errs_eq5.append(abs(s5 - p.ref_score))
        errs_eq6.append(abs(s6 - p.ref_score))

        gates = f"({r6['i_nov']}/{r6['i_div']}/{r6['i_neg']})"
        eq6_col = f"{s6:4.2f} ({cov:4.2f})"
        print(
            f"{f'{p.pid} ({w6}w)':16s} {p.ref_score:6.2f} {s5:8.2f} {eq6_col:>16s} {gates:>21s}  {p.outcome}"
        )

    mae5 = round2(sum(errs_eq5) / len(errs_eq5))
    mae6 = round2(sum(errs_eq6) / len(errs_eq6))
    assert mae5 == 2.99, f"Expected Eq.5 MAE 2.99, got {mae5}"
    assert mae6 == 0.88, f"Expected Eq.6 MAE 0.88, got {mae6}"

    print("-" * 84)
    print(f"{'MAE':16s} {'—':>6s} {mae5:8.2f} {mae6:9.2f} {'':28s}  P6–P10 rejected (0.00)")
    print("=" * 84)


if __name__ == "__main__":
    main()
