/* ============================================================
   AgentExam file text extraction — SERVER ONLY.
   Extracts plain text from uploaded materials so the AI can
   analyse them (subjects/units/topics/questions generation).

   Aligned with APIET 2027 (Section III-A):
     • DOCX: Mammoth primary extractor with XML (word/document.xml) fallback.
     • PDF: Poppler `pdftotext -enc UTF-8 -layout` (30 s timeout), with an
       in-process `pdf-parse` fallback only when `pdftotext` is absent on host.
     • Scanned PDF heuristic: extracted text length <= 80 characters triggers
       `pdftoppm` rasterization of up to 4 pages at 110 DPI for VLM OCR
       (`GLM-4.6V-Flash` in `src/lib/ai.ts`).
     • Failed extractions log a warning and return empty text (persisted as NULL).
   ============================================================ */
import fs from 'fs/promises'
import path from 'path'
import { execFile } from 'child_process'
import { promisify } from 'util'

const execFileP = promisify(execFile)

/* ---------- Paper-aligned extraction & OCR fallback constants ---------- */

/** PDFs yielding <= 80 extracted characters are treated as scanned (Section III-A). */
export const SCANNED_PDF_CHAR_THRESHOLD = 80
/** Up to 4 pages of a scanned PDF are rasterized for VLM OCR. */
export const MAX_VLM_PAGES = 4
/** Rasterization resolution (DPI) passed to `pdftoppm -r`. */
export const PDF_RASTER_DPI = 110
/** Child-process timeout for `pdftotext -enc UTF-8 -layout` (30 s). */
export const PDFTOTEXT_TIMEOUT_MS = 30_000
/** Child-process timeout for `pdftoppm` rasterization (60 s). */
export const PDFTOPPM_TIMEOUT_MS = 60_000
/** Child-process timeout for DOCX XML fallback (30 s). */
export const DOCX_XML_FALLBACK_TIMEOUT_MS = 30_000
export const CHILD_MAX_BUFFER_BYTES = 16 * 1024 * 1024

export interface ExtractResult {
  text: string
  /** true when the caller must run the VLM over `vlmFiles` to obtain text */
  usedVlm: boolean
  /** image files to OCR (a single uploaded image, or rendered PDF pages) */
  vlmFiles: string[]
  method: 'text' | 'pdf' | 'docx' | 'image' | 'none'
}

/** Light whitespace normalization so extractions feed cleanly into chunking. */
function cleanText(raw: string): string {
  return raw
    .replace(/\r\n/g, '\n')
    .replace(/[ \t]+/g, ' ')
    .replace(/\n{3,}/g, '\n\n')
    .trim()
}

export function resolveMaterialPath(filePath: string): string {
  if (process.platform === 'win32') {
    if (
      filePath.startsWith('/home/') ||
      filePath.startsWith('\\home\\') ||
      filePath.startsWith('/home\\')
    ) {
      const drive = process.cwd().slice(0, 2) || 'C:'
      return path.normalize(`${drive}${filePath}`)
    }
  }
  return path.resolve(filePath)
}

/**
 * Primary PDF extractor: Poppler `pdftotext -enc UTF-8 -layout` (30 s timeout).
 * Falls back to in-process `pdf-parse` only if the `pdftotext` binary is missing
 * on the host OS (e.g. local Windows dev without Poppler installed).
 */
async function pdfTextLayer(filePath: string): Promise<string> {
  const actualPath = resolveMaterialPath(filePath)

  // 1. Poppler pdftotext CLI (primary documented extractor in Section III-A)
  try {
    const { stdout } = await execFileP(
      'pdftotext',
      ['-enc', 'UTF-8', '-layout', actualPath, '-'],
      {
        maxBuffer: CHILD_MAX_BUFFER_BYTES,
        timeout: PDFTOTEXT_TIMEOUT_MS,
      }
    )
    return cleanText(stdout)
  } catch (err) {
    const code = (err as NodeJS.ErrnoException)?.code
    if (code !== 'ENOENT') {
      // pdftotext exists on host and ran (or timed out) on a broken/scanned PDF
      return ''
    }
  }

  // 2. Host lacks Poppler CLI (ENOENT) — fall back to in-process pdf-parse
  try {
    const { PDFParse } = await import('pdf-parse')
    const buf = await fs.readFile(actualPath)
    const parser = new PDFParse({ data: buf })
    const result = await parser.getText()
    return cleanText(result?.text || '')
  } catch (err) {
    console.warn(`[AgentExam Extract] PDF text extraction failed for ${filePath}:`, err)
    return ''
  }
}

/** Render up to MAX_VLM_PAGES (4) pages of a scanned PDF at PDF_RASTER_DPI (110 DPI) to PNG for VLM OCR. */
async function renderPdfPages(filePath: string, baseDir: string): Promise<string[]> {
  const prefix = path.join(baseDir, `page-${Date.now()}-${Math.floor(Math.random() * 1e4)}`)
  try {
    await execFileP(
      'pdftoppm',
      [
        '-png',
        '-r',
        String(PDF_RASTER_DPI),
        '-f',
        '1',
        '-l',
        String(MAX_VLM_PAGES),
        filePath,
        prefix,
      ],
      { maxBuffer: CHILD_MAX_BUFFER_BYTES, timeout: PDFTOPPM_TIMEOUT_MS }
    )
  } catch (err) {
    console.warn(`[AgentExam Extract] pdftoppm rasterization unavailable/failed for ${filePath}:`, err)
    return []
  }
  const files: string[] = []
  for (let p = 1; p <= MAX_VLM_PAGES; p++) {
    for (const padded of [String(p), String(p).padStart(2, '0')]) {
      const candidate = `${prefix}-${padded}.png`
      try {
        await fs.access(candidate)
        files.push(candidate)
        break
      } catch {
        /* try next naming */
      }
    }
  }
  return files
}

/** Mammoth in-process first; zipfile + word/document.xml regex as XML fallback. */
async function docxText(filePath: string): Promise<string> {
  const actualPath = resolveMaterialPath(filePath)
  try {
    const mammoth = await import('mammoth')
    const buf = await fs.readFile(actualPath)
    const out = await mammoth.extractRawText({ buffer: buf })
    const text = cleanText(out.value || '')
    if (text.length > 0) return text
  } catch {
    /* fall through to XML fallback */
  }
  const pythonCmd = process.platform === 'win32' ? 'python' : 'python3'
  try {
    const { stdout } = await execFileP(
      pythonCmd,
      [
        '-c',
        `import zipfile,re,sys
z=zipfile.ZipFile(sys.argv[1])
xml=z.read('word/document.xml').decode('utf-8','ignore')
xml=re.sub(r'<w:p[ >]','\\n<w:p',xml)
txt=re.sub(r'<[^>]+>','',xml)
sys.stdout.write(txt)`,
        actualPath,
      ],
      { maxBuffer: CHILD_MAX_BUFFER_BYTES, timeout: DOCX_XML_FALLBACK_TIMEOUT_MS }
    )
    return cleanText(stdout)
  } catch (err) {
    console.warn(`[AgentExam Extract] DOCX XML fallback failed for ${filePath}:`, err)
    return ''
  }
}

export async function extractTextFromFile(
  filePath: string,
  mimeType: string,
  fileName: string
): Promise<ExtractResult> {
  const actualPath = resolveMaterialPath(filePath)
  const ext = (fileName.split('.').pop() || '').toLowerCase()

  // 1. Plain-text family
  if (mimeType.startsWith('text/') || ['txt', 'md', 'csv', 'json'].includes(ext)) {
    try {
      const raw = await fs.readFile(actualPath, 'utf-8')
      return { text: cleanText(raw), usedVlm: false, vlmFiles: [], method: 'text' }
    } catch (err) {
      console.warn(`[AgentExam Extract] Text read failed for ${fileName}:`, err)
      return { text: '', usedVlm: false, vlmFiles: [], method: 'none' }
    }
  }

  // 2. Images — caller OCRs with GLM-4.6V-Flash VLM
  if (mimeType.startsWith('image/') || ['png', 'jpg', 'jpeg', 'webp', 'gif', 'bmp'].includes(ext)) {
    return { text: '', usedVlm: true, vlmFiles: [actualPath], method: 'image' }
  }

  // 3. PDF — Poppler pdftotext layer; <= 80 chars treated as scanned -> 110 DPI VLM OCR
  if (mimeType === 'application/pdf' || ext === 'pdf') {
    const text = await pdfTextLayer(actualPath)
    if (text.length > SCANNED_PDF_CHAR_THRESHOLD) {
      return { text, usedVlm: false, vlmFiles: [], method: 'pdf' }
    }
    const pages = await renderPdfPages(actualPath, path.dirname(actualPath))
    if (pages.length > 0) {
      return { text: '', usedVlm: true, vlmFiles: pages, method: 'image' }
    }
    if (!text) {
      console.warn(
        `[AgentExam Extract] PDF yielded <= ${SCANNED_PDF_CHAR_THRESHOLD} chars and rasterization returned 0 pages for ${fileName}`
      )
    }
    return { text, usedVlm: false, vlmFiles: [], method: 'pdf' }
  }

  // 4. DOCX — Mammoth + XML fallback
  if (mimeType.includes('wordprocessingml') || ext === 'docx') {
    const text = await docxText(actualPath)
    if (!text) {
      console.warn(`[AgentExam Extract] DOCX extraction returned empty text for ${fileName}`)
    }
    return { text, usedVlm: false, vlmFiles: [], method: text ? 'docx' : 'none' }
  }

  // 5. Legacy .doc and everything else — best effort utf-8 read
  try {
    const raw = await fs.readFile(actualPath, 'utf-8')
    const printable = cleanText(raw).replace(/[^\x20-\x7E\n]/g, '')
    if (printable.length > 120) {
      return { text: printable, usedVlm: false, vlmFiles: [], method: 'text' }
    }
  } catch {
    /* fallthrough */
  }
  console.warn(`[AgentExam Extract] Unsupported or empty extraction for ${fileName}`)
  return { text: '', usedVlm: false, vlmFiles: [], method: 'none' }
}
