/* ============================================================
   AgentExam RAG layer — SERVER ONLY.

   Database-free boosted lexical-IDF retrieval over uploaded course
   materials, aligned with APIET 2027 (Section III-B, Eqs. 2–4):
     • Eq. (2): L = 900-char windows, O = 120-char overlap (stride S = 780),
                capped at 120 chunks per file.
     • Tokenization: split on /[^a-z0-9+#.-]+/, keep 3 <= |t| <= 29,
                optional stop-word filtering (deduplicated set).
     • Eq. (3): Priority(t) = w_t + 2 * f_t^PYQ, top K_HOT topics.
     • Eq. (4): Score(c_i, Q) = beta_type * beta_fresh *
                sum_{q in Q ∩ T(c_i)} (1 + ln(N / (1 + df(q))))
                with beta_type = 1.15 (SYLLABUS) and beta_fresh = 2.50 (m_fresh).
     • Context assembly: front-load up to 10 chunks from m_fresh, then up to
                30 prefix-deduplicated (64-char key) chunks within 9,000 chars.
   ============================================================ */
import { db } from '@/lib/db'

/* ---------- Paper-aligned retrieval constants ---------- */

export const CHUNK_SIZE = 900
export const CHUNK_OVERLAP = 120
export const CHUNK_STRIDE = CHUNK_SIZE - CHUNK_OVERLAP // S = 780
export const MAX_CHUNKS_PER_FILE = 120

export const TOKEN_SPLIT_REGEX = /[^a-z0-9+#.-]+/
export const MIN_TOKEN_LENGTH = 3
export const MAX_TOKEN_LENGTH = 29

/** Default hot-topic expansion size K_hot (matches paper cross-course P@1 = 80.8%). */
export const K_HOT = 5

export const SYLLABUS_TYPE_BOOST = 1.15 // beta_type for SYLLABUS chunks
export const FRESH_MATERIAL_BOOST = 2.5 // beta_fresh for newly uploaded m_fresh

export const MAX_FRESH_CHUNKS = 10
export const MAX_ADDITIONAL_CHUNKS = 30
export const DEDUP_PREFIX_LENGTH = 64
export const DEFAULT_CONTEXT_BUDGET = 9000

export const EXAM_BOILERPLATE_QUERY = 'important exam topics concepts definitions'

export interface RagChunk {
  materialId: string
  title: string
  materialType: string // SYLLABUS | PYQ | NOTES | LAB_MANUAL
  text: string
}

/**
 * Eq. (2): Slice normalized material text D into L = 900-character windows
 * with 120-character overlap (stride S = 780), capped at 120 chunks per file:
 *   c_{m,k} = D[k*S : min(|D|, k*S + L)], k in {0, ..., 119}.
 */
export function chunkText(
  text: string,
  size = CHUNK_SIZE,
  overlap = CHUNK_OVERLAP,
  maxChunks = MAX_CHUNKS_PER_FILE
): string[] {
  const clean = (text || '').replace(/\s+/g, ' ').trim()
  if (!clean) return []
  const chunks: string[] = []
  const step = Math.max(1, size - overlap)
  for (let i = 0; i < clean.length && chunks.length < maxChunks; i += step) {
    chunks.push(clean.slice(i, i + size))
    if (i + size >= clean.length) break
  }
  return chunks
}

/**
 * English and exam-boilerplate stop-word list (deduplicated: duplicate 'paper'
 * entry present at commit f55011e removed so every entry is unique).
 * Contains 97 unique entries total, of which 76 have length 3 <= |t| <= 29
 * (the remaining 21 short tokens of length <= 2 are also excluded by MIN_TOKEN_LENGTH = 3).
 */
export const STOP_WORDS_LIST = [
  'the', 'a', 'an', 'and', 'or', 'of', 'in', 'to', 'is', 'are', 'for', 'with', 'on',
  'that', 'this', 'as', 'by', 'it', 'be', 'from', 'at', 'was', 'were', 'will', 'can',
  'their', 'its', 'into', 'using', 'used', 'use', 'how', 'what', 'why', 'which',
  'between', 'different', 'various', 'such', 'also', 'more', 'than', 'then', 'each',
  'other', 'may', 'must', 'should', 'would', 'could', 'new', 'one', 'two', 'three',
  'unit', 'part', 'section', 'marks', 'mark', 'question', 'questions', 'paper',
  'end', 'semester', 'examination', 'instructions', 'instruction', 'following',
  'given', 'student', 'students', 'write', 'note', 'notes', 'page', 'pages', 'contd',
  'roll', 'no', 'id', 'print', 'printed', 'attempt', 'any', 'all', 'your',
  'answer', 'answers', 'q', 'per', 'via', 'eg', 'ie', 'etc', 'en', 'de', 'la',
] as const

export const STOP_WORDS: ReadonlySet<string> = new Set(STOP_WORDS_LIST)
export const STOP_WORDS_COUNT = STOP_WORDS.size
export const EFFECTIVE_STOP_WORDS_COUNT = STOP_WORDS_LIST.filter(
  w => w.length >= MIN_TOKEN_LENGTH && w.length <= MAX_TOKEN_LENGTH
).length

export interface TokenizeOptions {
  /** Filter out STOP_WORDS (default true; set false for multi-course retrieval per ablation #6). */
  enableStopWords?: boolean
}

/**
 * Split on /[^a-z0-9+#.-]+/, keep tokens with 3 <= |t| <= 29, and optionally
 * filter against STOP_WORDS.
 */
export function tokenize(s: string, opts: TokenizeOptions = {}): string[] {
  const enableStopWords = opts.enableStopWords ?? true
  return (s || '')
    .toLowerCase()
    .split(TOKEN_SPLIT_REGEX)
    .filter(
      t =>
        t.length >= MIN_TOKEN_LENGTH &&
        t.length <= MAX_TOKEN_LENGTH &&
        (!enableStopWords || !STOP_WORDS.has(t))
    )
}

/**
 * Eq. (3): Priority(t) = w_t + 2 * f_t^PYQ.
 */
export function computeTopicPriority(topic: {
  weightage: number
  pyqFrequency: number
}): number {
  return topic.weightage + 2 * topic.pyqFrequency
}

/**
 * Rank topics by Eq. (3) Priority(t) descending and return the top K_hot topics.
 */
export function selectHotTopics<
  T extends { name: string; weightage: number; pyqFrequency: number },
>(topics: readonly T[], kHot = K_HOT): T[] {
  if (kHot <= 0) return []
  return [...topics]
    .sort((a, b) => computeTopicPriority(b) - computeTopicPriority(a))
    .slice(0, kHot)
}

/**
 * Build an unexpanded raw query Q_0 (e.g., topic + unit title, without hot-topic
 * expansion or subject/boilerplate injection).
 */
export function buildRawQuery(input: {
  topicName?: string
  unitName?: string
  extraQuery?: string
}): string {
  return [input.topicName ?? '', input.unitName ?? '', input.extraQuery ?? '']
    .map(s => s.trim())
    .filter(Boolean)
    .join(' ')
}

/**
 * Expand a raw query Q_0 with top-K_hot priority-ranked topic names and optional
 * application-level subject/unit headers.
 *
 * Note on commit f55011e behavior:
 *   `buildSubjectContext` (called solely by `src/app/api/lib/pipeline.ts`) built:
 *   `[subjectName, 'important exam topics concepts definitions', allUnitNames, hotTopics, extraQuery].join(' ')`
 *   with `hotTopics` sliced to 15; setting `kHot = K_HOT` (5) aligns expansion
 *   with the paper's 80.8% cross-course P@1 benchmark.
 */
export function buildExpandedQuery(input: {
  rawQuery?: string
  hotTopicNames?: readonly string[]
  subjectName?: string
  unitNames?: readonly string[]
  includeSubjectName?: boolean
  includeExamBoilerplate?: boolean
}): string {
  const parts: string[] = []
  if ((input.includeSubjectName ?? false) && input.subjectName) {
    parts.push(input.subjectName)
  }
  if (input.includeExamBoilerplate ?? false) {
    parts.push(EXAM_BOILERPLATE_QUERY)
  }
  if (input.unitNames && input.unitNames.length > 0) {
    parts.push(input.unitNames.join(' '))
  }
  if (input.rawQuery) {
    parts.push(input.rawQuery)
  }
  if (input.hotTopicNames && input.hotTopicNames.length > 0) {
    parts.push(input.hotTopicNames.join(' '))
  }
  return parts.map(s => s.trim()).filter(Boolean).join(' ')
}

/** Smoothed IDF term weight: 1 + ln(N / (1 + df(q))). */
export function smoothedIdf(totalChunks: number, docFreq: number): number {
  return 1 + Math.log(totalChunks / (1 + docFreq))
}

/** All material texts of a subject, chunked and tagged with their source. */
export async function getSubjectRagChunks(subjectId: string): Promise<RagChunk[]> {
  const materials = await db.material.findMany({
    where: { subjectId, extractedText: { not: null } },
    select: { id: true, title: true, materialType: true, extractedText: true },
    orderBy: { createdAt: 'asc' },
  })
  const chunks: RagChunk[] = []
  for (const m of materials) {
    for (const text of chunkText(m.extractedText ?? '')) {
      chunks.push({ materialId: m.id, title: m.title, materialType: m.materialType, text })
    }
  }
  return chunks
}

export interface RetrieveOptions {
  /** chunks from this material receive beta_fresh = 2.50 and are front-loaded (up to 10) */
  prioritizeMaterialId?: string
  /** max characters of context to return (default 9,000) */
  budget?: number
  /** filter tokens against STOP_WORDS (default true; disable for multi-course pools per ablation #6) */
  enableStopWords?: boolean
  /** apply beta_type = 1.15 to SYLLABUS chunks (default true; disable for multi-course pools per ablation #5) */
  enableSyllabusBoost?: boolean
  /** apply beta_fresh = 2.50 to prioritizeMaterialId chunks (default true; ablation #3) */
  enableFreshnessBoost?: boolean
  /** use smoothed IDF weights vs. unweighted overlap 1.0 (default true; ablation #2) */
  enableSmoothedIdf?: boolean
  /** deduplicate chunks by 64-char prefix key (default true; ablation #4) */
  enableDeduplication?: boolean
  /**
   * Deduplicate query tokens Q into a Set so summation strictly follows Eq. (4)
   * `sum_{q in Q ∩ T(c_i)}`. Defaults to true; set false to reproduce commit
   * f55011e's multiset query-token iteration.
   */
  deduplicateQueryTokens?: boolean
}

export interface ScoredRagChunk {
  chunk: RagChunk
  score: number
}

/**
 * Eq. (4): Score every candidate chunk c_i against query Q:
 *   Score(c_i, Q) = beta_type * beta_fresh * sum_{q in Q ∩ T(c_i)} (1 + ln(N / (1 + df(q))))
 */
export function scoreChunks(
  chunks: readonly RagChunk[],
  query: string,
  opts: RetrieveOptions = {}
): ScoredRagChunk[] {
  if (chunks.length === 0) return []

  const enableStopWords = opts.enableStopWords ?? true
  const enableSyllabusBoost = opts.enableSyllabusBoost ?? true
  const enableFreshnessBoost = opts.enableFreshnessBoost ?? true
  const enableSmoothedIdf = opts.enableSmoothedIdf ?? true
  const deduplicateQueryTokens = opts.deduplicateQueryTokens ?? true

  const rawQueryTokens = tokenize(query, { enableStopWords })
  const queryTokens = deduplicateQueryTokens
    ? Array.from(new Set(rawQueryTokens))
    : rawQueryTokens

  if (queryTokens.length === 0) {
    return chunks.map(c => ({ chunk: c, score: 0 }))
  }

  const chunkTokenSets = chunks.map(c => new Set(tokenize(c.text, { enableStopWords })))
  const df = new Map<string, number>()
  for (const tokens of chunkTokenSets) {
    for (const t of tokens) df.set(t, (df.get(t) ?? 0) + 1)
  }

  const N = chunks.length
  return chunks.map((c, i) => {
    let sumIdf = 0
    for (const q of queryTokens) {
      if (chunkTokenSets[i].has(q)) {
        sumIdf += enableSmoothedIdf ? smoothedIdf(N, df.get(q) ?? 0) : 1
      }
    }
    const betaType = enableSyllabusBoost && c.materialType === 'SYLLABUS' ? SYLLABUS_TYPE_BOOST : 1.0
    const betaFresh =
      enableFreshnessBoost && opts.prioritizeMaterialId && c.materialId === opts.prioritizeMaterialId
        ? FRESH_MATERIAL_BOOST
        : 1.0
    return { chunk: c, score: betaType * betaFresh * sumIdf }
  })
}

function dedupKey(c: RagChunk): string {
  return `${c.materialId}|${c.text.slice(0, DEDUP_PREFIX_LENGTH)}`
}

/**
 * Rank chunks by Eq. (4) and assemble ordered chunks:
 * front-load up to 10 chunks from `prioritizeMaterialId` (`m_fresh`),
 * then append up to 30 prefix-deduplicated (64-char key) chunks.
 */
export function selectRankedChunks(
  chunks: readonly RagChunk[],
  query: string,
  opts: RetrieveOptions = {}
): RagChunk[] {
  if (chunks.length === 0) return []
  const enableStopWords = opts.enableStopWords ?? true
  const enableDeduplication = opts.enableDeduplication ?? true

  const queryTokens = tokenize(query, { enableStopWords })
  if (queryTokens.length === 0) {
    const budget = opts.budget ?? DEFAULT_CONTEXT_BUDGET
    return chunks.slice(0, Math.max(4, Math.floor(budget / CHUNK_SIZE)))
  }

  const scored = scoreChunks(chunks, query, opts)
  // Stable descending sort by score (ties preserve original chunk order)
  const indexed = scored.map((item, idx) => ({ ...item, idx }))
  indexed.sort((a, b) => b.score - a.score || a.idx - b.idx)

  const picked: RagChunk[] = []
  const seen = new Set<string>()

  // 1. Front-load up to MAX_FRESH_CHUNKS (10) chunks from newly uploaded material m_fresh
  if (opts.prioritizeMaterialId) {
    for (const s of indexed) {
      if (s.chunk.materialId !== opts.prioritizeMaterialId) continue
      if (picked.length >= MAX_FRESH_CHUNKS) break
      const key = dedupKey(s.chunk)
      if (enableDeduplication && seen.has(key)) continue
      seen.add(key)
      picked.push(s.chunk)
    }
  }

  // 2. Append up to MAX_ADDITIONAL_CHUNKS (30) prefix-deduplicated chunks from remaining materials
  let additional = 0
  for (const s of indexed) {
    if (opts.prioritizeMaterialId && s.chunk.materialId === opts.prioritizeMaterialId) continue
    if (additional >= MAX_ADDITIONAL_CHUNKS) break
    const key = dedupKey(s.chunk)
    if (enableDeduplication && seen.has(key)) continue
    seen.add(key)
    picked.push(s.chunk)
    additional++
  }

  return picked
}

/**
 * Boosted lexical-IDF context retrieval: ranks chunks via Eq. (4), front-loads
 * up to 10 `m_fresh` chunks + up to 30 prefix-deduplicated chunks, and formats
 * within the 9,000-character context budget.
 */
export function retrieveContext(
  chunks: RagChunk[],
  query: string,
  opts: RetrieveOptions = {}
): string {
  const budget = opts.budget ?? DEFAULT_CONTEXT_BUDGET
  if (chunks.length === 0) return ''
  const picked = selectRankedChunks(chunks, query, opts)
  return renderChunks(picked, budget)
}

function renderChunks(chunks: readonly RagChunk[], budget: number): string {
  const parts: string[] = []
  let used = 0
  for (const c of chunks) {
    if (used >= budget) break
    const header = `### [${c.materialType}] ${c.title}`
    const body = c.text.slice(0, Math.max(200, budget - used - header.length))
    parts.push(`${header}\n${body}`)
    used += header.length + body.length + 2
  }
  return parts.join('\n\n').slice(0, budget)
}

export interface BuildSubjectContextOptions extends RetrieveOptions {
  subjectName?: string
  extraQuery?: string
  /** Number of priority-ranked hot topics to append (defaults to K_HOT = 5). */
  kHot?: number
  /** Enable hot-topic query expansion (default true; ablation #1). */
  enableHotTopicExpansion?: boolean
  /** Inject subjectName header into query (default true in app pipeline). */
  includeSubjectName?: boolean
  /** Inject EXAM_BOILERPLATE_QUERY into query (default true in app pipeline). */
  includeExamBoilerplate?: boolean
  /** Inject subject unit titles into query (default true in app pipeline). */
  includeUnitNames?: boolean
}

/**
 * Build the full RAG context for a subject in one call:
 * every material chunk, retrieval-ranked against the subject's priority-ordered
 * top-K_HOT topics (Eq. 3: Priority(t) = w_t + 2 * f_t^PYQ) + the fresh upload.
 */
export async function buildSubjectContext(
  subjectId: string,
  opts: BuildSubjectContextOptions = {}
): Promise<string> {
  const [chunks, topics, units] = await Promise.all([
    getSubjectRagChunks(subjectId),
    db.topic.findMany({
      where: { unit: { subjectId } },
      select: { name: true, importance: true, weightage: true, pyqFrequency: true },
    }),
    db.unit.findMany({ where: { subjectId }, select: { name: true } }),
  ])

  const kHot = opts.kHot ?? K_HOT
  const enableExpansion = opts.enableHotTopicExpansion ?? true
  const hotTopics = enableExpansion
    ? selectHotTopics(topics, kHot).map(t => t.name)
    : []

  const rawQuery = buildRawQuery({ extraQuery: opts.extraQuery })
  const query = buildExpandedQuery({
    rawQuery,
    hotTopicNames: hotTopics,
    subjectName: opts.subjectName,
    unitNames: (opts.includeUnitNames ?? true) ? units.map(u => u.name) : [],
    includeSubjectName: opts.includeSubjectName ?? true,
    includeExamBoilerplate: opts.includeExamBoilerplate ?? true,
  })

  const context = retrieveContext(chunks, query, opts)
  if (!context) return ''
  const topicHint = hotTopics.length
    ? `\n\nKey topics by exam weight: ${hotTopics.join('; ')}.`
    : ''
  return `${context}${topicHint}`.slice(0, (opts.budget ?? DEFAULT_CONTEXT_BUDGET) + 600)
}

/**
 * Refresh every topic's pyqFrequency with REAL evidence — the number of
 * PYQ-tagged bank questions mapped to that topic (monotonically non-decreasing,
 * capped at 6: f_t in [0, 6]).
 */
export async function updateTopicPyqFrequency(subjectId: string): Promise<void> {
  const pyqQuestions = await db.question.findMany({
    where: { subjectId, source: 'PYQ' },
    select: { topicId: true },
  })
  const counts = new Map<string, number>()
  for (const q of pyqQuestions) {
    if (!q.topicId) continue
    counts.set(q.topicId, (counts.get(q.topicId) ?? 0) + 1)
  }
  const topics = await db.topic.findMany({
    where: { unit: { subjectId } },
    select: { id: true, pyqFrequency: true },
  })
  for (const t of topics) {
    const evidence = Math.min(6, counts.get(t.id) ?? 0)
    const next = Math.max(t.pyqFrequency, evidence)
    if (next !== t.pyqFrequency) {
      await db.topic.update({ where: { id: t.id }, data: { pyqFrequency: next } })
    }
  }
}
