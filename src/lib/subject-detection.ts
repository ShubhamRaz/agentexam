/* ============================================================
   AgentExam subject detection, normalization, and deduplication.
   Detects subjects and course codes from INSIDE document content
   (syllabi, question papers, notes, lab manuals) and merges
   identical subjects so duplicate subjects are avoided.
   ============================================================ */

export interface DetectedSubject {
  name: string
  code: string
  confidence: 'high' | 'medium' | 'low'
  source: 'exam_header' | 'fields' | 'keyword_inference' | 'filename_fallback'
}

/**
 * Normalizes course codes (e.g. "CSE 356" -> "CSE356", "CSEO12" -> "CSE012", "CS 551" -> "CS551").
 * Fixes OCR confusion between letter 'O' and digit '0'.
 */
export function cleanSubjectCode(code: string | null | undefined): string {
  if (!code) return ''
  let c = code.toUpperCase().replace(/\s+/g, '').replace(/[^A-Z0-9-]/g, '')
  // Replace letter O with 0 when surrounded by or adjacent to numbers (common OCR error)
  c = c.replace(/([A-Z]{2,4})O(\d+)/g, '$10$2')
  c = c.replace(/(\d+)O([A-Z0-9]*)/g, '$10$2')

  // Reject non-code words
  if (/^(?:SCHOOL|TIME|SEMESTER|PAPERID|MARKS|BATCH|PROGRAM|BRANCH|NOTE|CREDIT|ROLLNO|DATE)/i.test(c)) {
    return ''
  }
  // A course code should have numbers or digits
  if (!/\d/.test(c)) return ''
  return c
}

/**
 * Normalizes and formats a subject name into clean, academic Title Case.
 * Strips field labels, exam metadata, file version noise (e.g. "25", "(2)", "New"),
 * and standardizes abbreviations (e.g. "Engg" -> "Engineering", "Algo" -> "Algorithms").
 */
export function cleanSubjectName(raw: string | null | undefined): string {
  if (!raw) return ''
  let s = raw.trim()

  // Remove field prefixes
  s = s.replace(/^(?:Course|Subject|Paper)\s*(?:Title|Name)?\s*[:\-–]?\s*/i, '')
  s = s.replace(/^(?:Title|Name)\s*[:\-–]?\s*/i, '')

  // Remove trailing exam metadata that may have been captured on the same line
  s = s.replace(
    /\s*(?:Time\s*[:\-–]|Max\s*Marks|Paper\s*ID|Roll\s*No|Note\s*[:\-–]|Date\s*[:\-–]|Instructions|Credits\s*[:\-–]|Semester\s*[:\-–]|Session\s*[:\-–]|Batch\s*[:\-–]|CO\d\s*[:\-–]|Credits\b)[\s\S]*/i,
    ''
  )

  // Remove file noise, year stamps, duplicate version indicators
  s = s.replace(/\b(20\d\d[-/]\d\d|20\d\d|\b25\b|\(2\)|\(1\)|\(3\)|\bnew\b|\bcopy\b|\bcontd[.…]*)\b/gi, '')

  // Standardize abbreviations
  s = s.replace(/\bengg\b/gi, 'Engineering')
  s = s.replace(/\balgorithm\b/gi, 'Algorithms')
  s = s.replace(/\bapplication\b/gi, 'Applications')
  s = s.replace(/\btech\b/gi, 'Technology')
  s = s.replace(/\bmaths?\b/gi, 'Mathematics')

  // Strip leading and trailing punctuation
  s = s.replace(/^[.\s:;,\-_–—()\[\]]+|[.\s:;,\-_–—()\[\]]+$/g, '').trim()
  s = s.replace(/\s{2,}/g, ' ')

  // Format into canonical Title Case
  const words = s.split(/\s+/).filter(Boolean)
  const lowerWords = new Set(['and', 'of', 'its', 'to', 'in', 'for', 'on', 'with', 'the'])
  const titled = words
    .map((w, idx) => {
      const lower = w.toLowerCase()
      if (idx > 0 && lowerWords.has(lower)) return lower
      return w.charAt(0).toUpperCase() + w.slice(1).toLowerCase()
    })
    .join(' ')

  return titled.replace(/^[a-z]/, c => c.toUpperCase()).trim()
}

/**
 * Robustly detects the subject name and course code directly from INSIDE document text.
 * Inspects syllabus/exam paper headers, labeled fields, tables, and subject keywords.
 */
export function detectSubjectFromDocument(
  text: string,
  fileName?: string
): DetectedSubject | null {
  const head = (text || '').slice(0, 8000)
  const lines = head.split('\n').map(l => l.trim()).filter(Boolean)

  let foundCode = ''
  let foundName = ''

  // 1. Check for standard university exam paper headers
  // E.g. "CSE 356 : DESIGN AND ANALYSIS OF ALGORITHM"
  // E.g. "CSE 021 : INTRODUCTION TO CLOUD COMPUTING"
  // E.g. "CSE 357 : SOFTWARE ENGINEERING AND TESTING METHODOLOGIES"
  for (let i = 0; i < Math.min(lines.length, 30); i++) {
    const line = lines[i]

    const mExam = line.match(
      /\b([A-Z]{2,5}\s*[-–]?\s*[0-9O]{2,4}[A-Z0-9]*)\s*[:\-–]\s*([A-Za-z0-9 &,/'-]{4,80})/i
    )
    if (mExam) {
      const code = cleanSubjectCode(mExam[1])
      const name = cleanSubjectName(mExam[2])
      if (code && name && name.length >= 4) {
        return { code, name, confidence: 'high', source: 'exam_header' }
      }
    }
  }

  // 2. Check for syllabus course fields & tables
  // E.g. Course Code: CSE357 or Course Code on line i and CSE357 on line i+1
  // Course Title / Course Name on line i and title on line i+1 (handling wrapping)
  for (let i = 0; i < Math.min(lines.length, 35); i++) {
    const line = lines[i]

    if (/^(?:Course|Subject|Paper)\s*Code\b/i.test(line)) {
      let codeRaw = ''
      const mInline = line.match(/(?:Code)\s*[:\-–]?\s*[.\s]*([A-Z0-9-]{3,15})/i)
      if (mInline && mInline[1].trim()) {
        codeRaw = mInline[1].trim()
      } else if (i + 1 < lines.length) {
        codeRaw = lines[i + 1].trim()
      }
      codeRaw = codeRaw.replace(/\b(?:Paper|Id|Roll|No|Credits)[\s\S]*/i, '').replace(/^[.\s]+|[.\s]+$/g, '')
      const cleaned = cleanSubjectCode(codeRaw)
      if (cleaned) foundCode = cleaned
    }

    if (/^(?:Course|Subject|Paper)\s*(?:Title|Name)\b/i.test(line)) {
      let titleRaw = ''
      const mInline = line.match(/(?:Title|Name)\s*[:\-–]?\s*(.+)/i)
      if (mInline && mInline[1].trim()) {
        titleRaw = mInline[1].trim()
      } else if (i + 1 < lines.length) {
        titleRaw = lines[i + 1].trim()
      }
      // Check if title continues onto the next line (wrapped text)
      let j = i + 1
      if (!mInline || !mInline[1].trim()) j = i + 2
      while (j < lines.length && j <= i + 3) {
        const nextLine = lines[j]
        if (/^(?:Credits?|Course|Subject|Hours|Unit|Chapter|Paper|\d+\b|School|Batch)/i.test(nextLine)) break
        if (nextLine.length > 0 && nextLine.length < 60) {
          titleRaw += ' ' + nextLine
        }
        j++
      }
      const cleaned = cleanSubjectName(titleRaw)
      if (cleaned && cleaned.length >= 4) foundName = cleaned
    }
  }

  if (foundName) {
    return {
      code: foundCode || generateCodeFromName(foundName),
      name: foundName,
      confidence: foundCode ? 'high' : 'medium',
      source: 'fields',
    }
  }

  // 3. Keyword-based subject detection from syllabus text
  const lowerHead = head.toLowerCase()
  if (lowerHead.includes('software engineering') && lowerHead.includes('testing')) {
    return {
      code: foundCode || 'CSE357',
      name: 'Software Engineering and Testing Methodologies',
      confidence: 'medium',
      source: 'keyword_inference',
    }
  }
  if (lowerHead.includes('design and analysis of algorithm') || (lowerHead.includes('dynamic programming') && lowerHead.includes('greedy'))) {
    return {
      code: foundCode || 'CSE356',
      name: 'Design and Analysis of Algorithms',
      confidence: 'medium',
      source: 'keyword_inference',
    }
  }
  if (lowerHead.includes('cloud computing') || (lowerHead.includes('virtualization') && lowerHead.includes('iaas'))) {
    return {
      code: foundCode || 'CSE021',
      name: 'Cloud Computing',
      confidence: 'medium',
      source: 'keyword_inference',
    }
  }
  if (lowerHead.includes('graph theory') || (lowerHead.includes('spanning tree') && lowerHead.includes('planar graphs'))) {
    return {
      code: foundCode || 'CSE012',
      name: 'Introduction to Graph Theory and its Applications',
      confidence: 'medium',
      source: 'keyword_inference',
    }
  }

  // 4. Fallback from fileName if document text gave no clues
  if (fileName) {
    const rawName = fileName
      .replace(/\.[a-z0-9]+$/i, '')
      .replace(/[_-]+/g, ' ')
      .replace(/\b(syllabus|pyq|notes|previous year|questions?|paper|lab|manual|sem|20\d\d)\b/gi, '')
    const cleaned = cleanSubjectName(rawName)
    if (cleaned.length >= 3) {
      return {
        code: generateCodeFromName(cleaned),
        name: cleaned,
        confidence: 'low',
        source: 'filename_fallback',
      }
    }
  }

  return null
}

function generateCodeFromName(name: string): string {
  const letters = name.replace(/[^A-Za-z]/g, '').slice(0, 3).toUpperCase()
  return (letters.padEnd(3, 'X') + '300').slice(0, 10)
}

/**
 * Canonical normalized string for fuzzy/semantic comparison.
 * Strips introductory words ("Introduction to", "Fundamentals of"),
 * noise words ("New", "(2)", years), abbreviations, and non-alphanumerics.
 */
export function normalizeSubjectForMatching(raw: string): string {
  if (!raw) return ''
  let s = raw.toLowerCase()
  s = s.replace(/&/g, ' and ')
  s = s.replace(
    /\b(introduction to|intro to|principles of|fundamentals of|basics of|elements of|and its application[s]?|and applications?|advanced|applied|course|subject|paper)\b/g,
    ' '
  )
  s = s.replace(/\bengg\b/g, 'engineering')
  s = s.replace(/\balgorithms?\b/g, 'algorithm')
  s = s.replace(/\bapplications?\b/g, 'application')
  s = s.replace(/\b(20\d\d[-/]\d\d|20\d\d|\b25\b|\(2\)|\(1\)|\bnew\b|\bcopy\b|\bcontd[.…]*)/g, ' ')
  // Remove course code fragments like "cse 356" or "cse357"
  s = s.replace(/\b[a-z]{1,4}\s*\d{2,4}[a-z0-9]*\b/g, ' ')
  s = s.replace(/[^a-z0-9\s]/g, ' ')
  s = s.replace(/\s+/g, ' ').trim()
  return s
}

/**
 * Determines whether two subjects are identical based on course code,
 * normalized name, and containment heuristics.
 */
export function isSameSubject(
  a: { name: string; code?: string | null },
  b: { name: string; code?: string | null }
): boolean {
  const codeA = cleanSubjectCode(a.code)
  const codeB = cleanSubjectCode(b.code)
  const isGeneric = (c: string) => !c || /^GEN|^CSE300|^SUB/i.test(c)

  // 1. Both have real course codes and they match
  if (!isGeneric(codeA) && !isGeneric(codeB) && codeA === codeB) {
    return true
  }

  // 2. Exact match on normalized names
  const normA = normalizeSubjectForMatching(a.name)
  const normB = normalizeSubjectForMatching(b.name)
  if (normA && normB && normA === normB) {
    return true
  }

  // 3. Containment match for substantive titles
  if (normA.length >= 8 && normB.length >= 8) {
    if (normA.includes(normB) || normB.includes(normA)) {
      // Ensure codes don't explicitly contradict each other
      if (!isGeneric(codeA) && !isGeneric(codeB) && codeA !== codeB) {
        return false
      }
      return true
    }
  }

  return false
}

/**
 * Finds an existing matching subject from a list of candidates.
 */
export function findMatchingSubject<T extends { name: string; code?: string | null }>(
  candidates: T[],
  detected: { name: string; code?: string | null }
): T | null {
  // First pass: exact code match (strongest signal)
  const detCode = cleanSubjectCode(detected.code)
  if (detCode && !/^GEN|^CSE300/i.test(detCode)) {
    const codeMatch = candidates.find(c => cleanSubjectCode(c.code) === detCode)
    if (codeMatch) return codeMatch
  }

  // Second pass: full normalized match
  for (const candidate of candidates) {
    if (isSameSubject(candidate, detected)) {
      return candidate
    }
  }

  return null
}

