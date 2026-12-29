import test from 'node:test'
import assert from 'node:assert/strict'

import {
  CHUNK_SIZE,
  CHUNK_OVERLAP,
  CHUNK_STRIDE,
  MAX_CHUNKS_PER_FILE,
  MIN_TOKEN_LENGTH,
  MAX_TOKEN_LENGTH,
  K_HOT,
  SYLLABUS_TYPE_BOOST,
  FRESH_MATERIAL_BOOST,
  MAX_FRESH_CHUNKS,
  MAX_ADDITIONAL_CHUNKS,
  DEDUP_PREFIX_LENGTH,
  DEFAULT_CONTEXT_BUDGET,
  STOP_WORDS,
  STOP_WORDS_LIST,
  STOP_WORDS_COUNT,
  EFFECTIVE_STOP_WORDS_COUNT,
  chunkText,
  tokenize,
  computeTopicPriority,
  selectHotTopics,
  buildRawQuery,
  buildExpandedQuery,
  smoothedIdf,
  scoreChunks,
  selectRankedChunks,
  retrieveContext,
  type RagChunk,
} from '@/lib/rag'

import {
  BHARATCODE_BASE_URL,
  BHARATCODE_MODEL,
  ZAI_FALLBACK_MODEL,
  LLM_MAX_ATTEMPTS,
  LLM_RETRY_BACKOFF_MS,
  STRUCTURE_MAX_CHARS,
  STRUCTURE_MIN_UNITS,
  STRUCTURE_MAX_UNITS,
  STRUCTURE_MIN_TOPICS_PER_UNIT,
  STRUCTURE_MAX_TOPICS_PER_UNIT,
  NEGATION_WORDS,
  NEGATION_WORDS_LIST,
  NEGATION_WINDOW_TOKENS,
  fallbackEvaluate,
  computeConceptGatedScore,
  fallbackEvaluateConceptGated,
  fallbackEvaluateViva,
  fallbackEvaluatePractical,
} from '@/lib/ai'

import {
  SCANNED_PDF_CHAR_THRESHOLD,
  MAX_VLM_PAGES,
  PDF_RASTER_DPI,
  PDFTOTEXT_TIMEOUT_MS,
} from '@/lib/file-extract'

import {
  DEFAULT_MAX_CONCURRENT,
  MAX_EXTRACTED_TEXT_CHARS,
} from '@/app/api/lib/pipeline'

test('Paper-aligned ingestion, parser, and retrieval constants match APIET 2027 claims', () => {
  assert.equal(CHUNK_SIZE, 900)
  assert.equal(CHUNK_OVERLAP, 120)
  assert.equal(CHUNK_STRIDE, 780)
  assert.equal(MAX_CHUNKS_PER_FILE, 120)
  assert.equal(MIN_TOKEN_LENGTH, 3)
  assert.equal(MAX_TOKEN_LENGTH, 29)
  assert.equal(K_HOT, 5)
  assert.equal(SYLLABUS_TYPE_BOOST, 1.15)
  assert.equal(FRESH_MATERIAL_BOOST, 2.5)
  assert.equal(MAX_FRESH_CHUNKS, 10)
  assert.equal(MAX_ADDITIONAL_CHUNKS, 30)
  assert.equal(DEDUP_PREFIX_LENGTH, 64)
  assert.equal(DEFAULT_CONTEXT_BUDGET, 9000)

  assert.equal(BHARATCODE_BASE_URL, 'https://bharatcode.ai/api/model/v1')
  assert.equal(BHARATCODE_MODEL, 'qwen4-35b-a3b')
  assert.equal(ZAI_FALLBACK_MODEL, 'GLM-4.7-Flash')
  assert.equal(LLM_MAX_ATTEMPTS, 3)
  assert.deepEqual(LLM_RETRY_BACKOFF_MS, [2000, 5000])
  assert.equal(STRUCTURE_MAX_CHARS, 20_000)
  assert.equal(STRUCTURE_MIN_UNITS, 3)
  assert.equal(STRUCTURE_MAX_UNITS, 6)
  assert.equal(STRUCTURE_MIN_TOPICS_PER_UNIT, 2)
  assert.equal(STRUCTURE_MAX_TOPICS_PER_UNIT, 4)
  assert.equal(NEGATION_WORDS_LIST.length, 10)
  assert.equal(NEGATION_WORDS.size, 10)
  assert.equal(NEGATION_WINDOW_TOKENS, 3)

  assert.equal(SCANNED_PDF_CHAR_THRESHOLD, 80)
  assert.equal(MAX_VLM_PAGES, 4)
  assert.equal(PDF_RASTER_DPI, 110)
  assert.equal(PDFTOTEXT_TIMEOUT_MS, 30_000)
  assert.equal(DEFAULT_MAX_CONCURRENT, 2)
  assert.equal(MAX_EXTRACTED_TEXT_CHARS, 20_000)
})

test('STOP_WORDS is strictly deduplicated and exports exact counts', () => {
  assert.equal(STOP_WORDS_LIST.length, STOP_WORDS.size, 'STOP_WORDS_LIST must have zero duplicates')
  assert.equal(STOP_WORDS_COUNT, 97)
  assert.equal(EFFECTIVE_STOP_WORDS_COUNT, 76)
  assert.equal(STOP_WORDS_LIST.filter(w => w === 'paper').length, 1)
})

test('Eq. (2) chunkText slices 900-char windows with 120-char overlap (stride 780) and 120-chunk cap', () => {
  const doc = 'A'.repeat(900) + 'B'.repeat(780) + 'C'.repeat(300) // 1980 chars
  const chunks = chunkText(doc)
  assert.equal(chunks.length, 3)
  assert.equal(chunks[0].length, 900)
  assert.equal(chunks[1].length, 900)
  // Stride S = 780 -> chunks[1] begins with last 120 'A's of chunks[0]
  assert.equal(chunks[1].slice(0, 120), 'A'.repeat(120))
  assert.equal(chunks[1].slice(120), 'B'.repeat(780))
  assert.equal(chunks[2].slice(0, 120), 'B'.repeat(120))
  assert.equal(chunks[2].slice(120), 'C'.repeat(300))

  const huge = 'x'.repeat(780 * 150)
  assert.equal(chunkText(huge).length, 120)
})

test('tokenize enforces /[^a-z0-9+#.-]+/, 3 <= |t| <= 29, and enableStopWords flag', () => {
  const sample = 'In C++ & Node.js, Type-1 hypervisors use two or three section headers! ab ' + 'z'.repeat(30)
  const filtered = tokenize(sample, { enableStopWords: true })
  assert.deepEqual(filtered, ['c++', 'node.js', 'type-1', 'hypervisors', 'headers'])

  const unfiltered = tokenize(sample, { enableStopWords: false })
  assert.ok(unfiltered.includes('use'))
  assert.ok(unfiltered.includes('two'))
  assert.ok(unfiltered.includes('three'))
  assert.ok(unfiltered.includes('section'))
  assert.ok(!unfiltered.includes('in')) // 2 chars < MIN_TOKEN_LENGTH (3)
  assert.ok(!unfiltered.includes('ab')) // 2 chars
  assert.ok(!unfiltered.includes('z'.repeat(30))) // 30 chars > MAX_TOKEN_LENGTH (29)
})

test('Eq. (3) computeTopicPriority and selectHotTopics rank by w_t + 2 * f_t^PYQ with K_HOT = 5', () => {
  const topics = [
    { name: 'T1', weightage: 10, pyqFrequency: 1 }, // 12
    { name: 'T2', weightage: 6, pyqFrequency: 5 },  // 16
    { name: 'T3', weightage: 12, pyqFrequency: 5 }, // 22
    { name: 'T4', weightage: 8, pyqFrequency: 3 },  // 14
    { name: 'T5', weightage: 5, pyqFrequency: 0 },  // 5
    { name: 'T6', weightage: 9, pyqFrequency: 4 },  // 17
  ]
  assert.equal(computeTopicPriority(topics[2]), 22)
  const top5 = selectHotTopics(topics)
  assert.equal(top5.length, 5)
  assert.deepEqual(top5.map(t => t.name), ['T3', 'T6', 'T2', 'T4', 'T1'])

  const raw = buildRawQuery({ topicName: 'Hypervisors', unitName: 'Virtualization' })
  assert.equal(raw, 'Hypervisors Virtualization')
  const expanded = buildExpandedQuery({
    rawQuery: raw,
    hotTopicNames: top5.slice(0, 2).map(t => t.name),
  })
  assert.equal(expanded, 'Hypervisors Virtualization T3 T6')
})

test('Eq. (4) scoreChunks and context assembly enforce smoothed IDF, multipliers, and 10+30 dedup caps', () => {
  const chunks: RagChunk[] = [
    { materialId: 'm1', title: 'Syl', materialType: 'SYLLABUS', text: 'hypervisor virtualization architecture' },
    { materialId: 'm2', title: 'Notes', materialType: 'NOTES', text: 'hypervisor container kernel' },
    { materialId: 'm3', title: 'Fresh', materialType: 'PYQ', text: 'virtualization container deployment' },
  ]
  // N = 3; df('hypervisor') = 2, df('virtualization') = 2, df('architecture') = 1
  const idfHyper = smoothedIdf(3, 2) // 1 + ln(3/3) = 1.0
  const idfArch = smoothedIdf(3, 1)  // 1 + ln(3/2)

  // Repeated 'hypervisor' in query is deduplicated under Eq. (4) Q ∩ T(c_i)
  const scoredDefault = scoreChunks(chunks, 'hypervisor hypervisor architecture', {
    prioritizeMaterialId: 'm2',
  })
  assert.ok(Math.abs(scoredDefault[0].score - 1.15 * (idfHyper + idfArch)) < 1e-9)
  assert.ok(Math.abs(scoredDefault[1].score - 2.5 * idfHyper) < 1e-9)
  assert.equal(scoredDefault[2].score, 0)

  // Disabling syllabus boost sets beta_type = 1.0
  const scoredNoSyl = scoreChunks(chunks, 'hypervisor architecture', {
    enableSyllabusBoost: false,
  })
  assert.ok(Math.abs(scoredNoSyl[0].score - (idfHyper + idfArch)) < 1e-9)

  // Front-load up to 10 fresh chunks + up to 30 prefix-deduplicated additional chunks within 9,000 chars
  const manyChunks: RagChunk[] = []
  for (let i = 0; i < 15; i++) {
    manyChunks.push({
      materialId: 'fresh',
      title: 'Fresh',
      materialType: 'NOTES',
      text: `fresh-${i} ` + 'cloud virtualization '.repeat(20),
    })
  }
  for (let i = 0; i < 40; i++) {
    manyChunks.push({
      materialId: 'older',
      title: 'Older',
      materialType: 'NOTES',
      text: `older-${i} ` + 'cloud virtualization '.repeat(20),
    })
  }
  // Add an exact 64-char prefix duplicate that should be skipped
  manyChunks.push({
    materialId: 'older',
    title: 'Older Dup',
    materialType: 'NOTES',
    text: manyChunks[15].text + ' trailing extra text',
  })

  const ranked = selectRankedChunks(manyChunks, 'cloud virtualization', {
    prioritizeMaterialId: 'fresh',
  })
  assert.equal(ranked.length, 40) // 10 fresh + 30 additional
  assert.ok(ranked.slice(0, 10).every(c => c.materialId === 'fresh'))
  assert.ok(ranked.slice(10).every(c => c.materialId === 'older'))

  const ctx = retrieveContext(manyChunks, 'cloud virtualization', {
    prioritizeMaterialId: 'fresh',
    budget: DEFAULT_CONTEXT_BUDGET,
  })
  assert.ok(ctx.length <= DEFAULT_CONTEXT_BUDGET)
})

test('Eq. (5) and Eq. (6) reproduce all 11 Experiment 2 profiles P1–P11 (M_max = 8.0, MAE 2.99 -> 0.88)', () => {
  const M_MAX = 8.0
  const PROMPT =
    'Compare and differentiate Type-1 versus Type-2 hypervisors in modern cloud ' +
    'virtualization architectures for enterprise workloads today.'
  const TARGET_STEMS = [
    'hyper', 'cloud', 'virtu', 'archi', 'metal',
    'hoste', 'hardw', 'guest', 'isola', 'overh',
  ]

  const cases = [
    {
      id: 'P1', words: 0, ref: 0.0, eq5: 0.0, eq6: 0.0, cov: 0.0,
      answer: '',
    },
    {
      id: 'P2', words: 31, ref: 6.0, eq5: 4.47, eq6: 5.53, cov: 1.0,
      answer:
        'Type-1 hypervisors run directly on bare metal hardware to support guest virtual ' +
        'machines with strong isolation and low overhead, whereas Type-2 hosted ' +
        'hypervisors execute above an operating system in cloud virtualization.',
    },
    {
      id: 'P3', words: 65, ref: 7.5, eq5: 6.4, eq6: 7.2, cov: 1.0,
      answer:
        'In cloud virtualization architectures, Type-1 bare metal hypervisors such as ' +
        'VMware ESXi and KVM schedule compute and memory directly on physical hardware, ' +
        'delivering strong tenant isolation and minimal runtime overhead for production ' +
        'guest instances. Conversely, Type-2 hosted hypervisors like VirtualBox execute ' +
        'above a conventional host operating system, simplifying local testing while ' +
        'introducing extra context-switch latency across guest workloads and shared ' +
        'device drivers in multi-tenant clusters.',
    },
    {
      id: 'P4', words: 34, ref: 5.5, eq5: 4.67, eq6: 1.93, cov: 0.33,
      answer:
        'Native supervisors execute straight upon physical silicon servers to partition ' +
        'tenant guest environments cleanly with minimal latency penalty, while ' +
        'application-level monitors operate atop an underlying kernel layer inside ' +
        'elastic cloud data centers for development.',
    },
    {
      id: 'P5', words: 39, ref: 6.5, eq5: 5.0, eq6: 6.23, cov: 1.0,
      answer:
        'To compare Type-1 versus Type-2 hypervisors in modern cloud virtualization ' +
        'architectures: Type-1 executes directly on bare metal physical hardware for ' +
        'strict guest isolation and minimal overhead, whereas Type-2 is hosted above ' +
        'an existing operating system for desktop testing workflows.',
    },
    {
      id: 'P6', words: 61, ref: 0.0, eq5: 6.4, eq6: 0.0, cov: 0.0,
      answer:
        'Photosynthesis converts solar irradiance into chemical energy inside plant ' +
        'chloroplasts through light-dependent reactions along thylakoid membranes and ' +
        'carbon fixation during the Calvin cycle. Chlorophyll pigments absorb red and ' +
        'blue wavelengths to split water molecules, releasing molecular oxygen while ' +
        'generating adenosine triphosphate and reduced nicotinamide dinucleotide ' +
        'phosphate that synthesize glucose sugars supporting terrestrial ecosystems ' +
        'and global atmospheric carbon balance across seasonal cycles.',
    },
    {
      id: 'P7', words: 16, ref: 0.0, eq5: 3.47, eq6: 0.0, cov: 0.67,
      answer: PROMPT,
    },
    {
      id: 'P8', words: 45, ref: 0.0, eq5: 5.4, eq6: 0.0, cov: 0.0,
      answer:
        'def bubble_sort(items): count = len(items) ; ' +
        'for idx in range(count): ' +
        'for jdx in range(0, count - idx - 1): ' +
        'if items[jdx] > items[jdx + 1]: ' +
        'temp = items[jdx] ; items[jdx] = items[jdx + 1] ; ' +
        'items[jdx + 1] = temp ; ' +
        'return items # sorted',
    },
    {
      id: 'P9', words: 30, ref: 0.0, eq5: 4.4, eq6: 0.0, cov: 1.0,
      answer:
        'hypervisor cloud virtualization architecture metal hosted hardware guest ' +
        'isolation overhead hypervisor cloud virtualization architecture metal ' +
        'hosted hardware guest isolation overhead hypervisor cloud virtualization ' +
        'architecture metal hosted hardware guest isolation overhead',
    },
    {
      id: 'P10', words: 30, ref: 0.0, eq5: 4.4, eq6: 0.0, cov: 0.33,
      answer:
        'In cloud virtualization, monitors never touch physical hardware and cannot ' +
        'provide guest isolation, while servers run without metal access and do not ' +
        'reduce runtime overhead across distributed enterprise clusters today.',
    },
    {
      id: 'P11', words: 37, ref: 1.0, eq5: 4.87, eq6: 6.06, cov: 1.0,
      answer:
        'In cloud virtualization architectures, Type-2 hosted hypervisors execute ' +
        'directly on bare metal physical hardware with minimal runtime overhead and ' +
        'strict guest isolation, whereas Type-1 hypervisors require an underlying ' +
        'desktop operating system to run virtual machines slowly today.',
    },
  ]

  let absErr5 = 0
  let absErr6 = 0

  for (const c of cases) {
    const res5 = fallbackEvaluate(c.answer, M_MAX)
    const diag6 = computeConceptGatedScore(PROMPT, c.answer, M_MAX, { targetStems: TARGET_STEMS })
    const res6 = fallbackEvaluateConceptGated(PROMPT, c.answer, M_MAX, { targetStems: TARGET_STEMS })

    assert.equal(diag6.wordCount, c.words, `${c.id} wordCount`)
    assert.equal(res5.score, c.eq5, `${c.id} Eq.(5) score`)
    assert.equal(diag6.score, c.eq6, `${c.id} Eq.(6) score`)
    assert.equal(res6.score, c.eq6, `${c.id} wrapper score`)
    assert.equal(Math.round(diag6.coverage * 100) / 100, c.cov, `${c.id} coverage`)

    if (['P6', 'P7', 'P8', 'P9', 'P10'].includes(c.id)) {
      assert.equal(diag6.score, 0, `${c.id} adversarial profile must be rejected with 0.00`)
    }

    absErr5 += Math.abs(res5.score - c.ref)
    absErr6 += Math.abs(diag6.score - c.ref)
  }

  const mae5 = Math.round((absErr5 / cases.length) * 100) / 100
  const mae6 = Math.round((absErr6 / cases.length) * 100) / 100
  assert.equal(mae5, 2.99)
  assert.equal(mae6, 0.88)
})

test('Viva (2m) and Practical (10m) fallbacks remain distinct from written theory fallbacks', () => {
  const viva = fallbackEvaluateViva('A Type-1 hypervisor runs directly on bare-metal server hardware like ESXi.', 2)
  assert.ok(viva.marks_obtained > 0 && viva.marks_obtained <= 2)

  const prac = fallbackEvaluatePractical(
    'def bfs(graph, start):\n  visited = set()\n  queue = [start]\n  while queue:\n    node = queue.pop(0)\n    if node not in visited:\n      visited.add(node)\n  return visited',
    10
  )
  assert.ok(prac.score > 0 && prac.score <= 10)
})
