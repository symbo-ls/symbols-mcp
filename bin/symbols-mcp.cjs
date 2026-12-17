#!/usr/bin/env node
'use strict'
const fs = require('fs')
const path = require('path')
const readline = require('readline')
const https = require('https')
const http = require('http')
const os = require('os')

// Every variable that can hold a Symbols secret: kept out of child processes
// and out of every answer (docs/F1B-STDIO-LOGIN.md).
const SECRET_ENV = ['SYMBOLS_TOKEN', 'SMBLS_TOKEN', 'SYMBOLS_API_KEY', 'SYMBOLS_REFRESH_TOKEN',
  'SYMBOLS_CLI_SESSION_KEY', 'SMBLS_CLI_SESSION_KEY', 'PLUGIN_CLI_SESSION_KEY']

function childEnv () {
  const env = { ...process.env }
  for (const name of SECRET_ENV) delete env[name]
  return env
}

// ---------------------------------------------------------------------------
// Subcommand dispatch — `npx @symbo.ls/mcp <subcommand>` shortcuts.
// Without a subcommand we fall through to the stdio MCP server below.
// ---------------------------------------------------------------------------
;(() => {
  const argv = process.argv.slice(2)
  if (!argv.length) return
  const first = argv[0]
  if (first.startsWith('-')) return  // global flag — let the MCP server handle (or ignore)

  const subDispatch = {
    'init-rules':              path.join(__dirname, 'symbols-mcp-init-rules.cjs'),
    'symbols-mcp-init-rules':  path.join(__dirname, 'symbols-mcp-init-rules.cjs'),
    'skills':                  path.join(__dirname, 'symbols-mcp-init-rules.cjs'),
    'audit':                   path.join(__dirname, 'symbols-audit.cjs'),
    'symbols-audit':           path.join(__dirname, 'symbols-audit.cjs'),
  }
  // `skills` is init-rules in detect mode — the wrangler-style one-shot.
  if (first === 'skills' && !argv.includes('--detect')) argv.push('--detect')
  const target = subDispatch[first]
  if (!target) return  // unknown — fall through (server will likely error or ignore)
  if (!fs.existsSync(target)) {
    process.stderr.write(`✗ subcommand target missing: ${target}\n`)
    process.exit(2)
  }
  const result = require('node:child_process').spawnSync('node', [target, ...argv.slice(1)], { stdio: 'inherit', env: childEnv() })
  process.exit(result.status === null ? 1 : result.status)
})()

const SKILLS_DIR = path.join(__dirname, '..', 'symbols_mcp', 'skills')
const { structuralChecks } = require(path.join(__dirname, '..', 'symbols_mcp', 'checks', 'structural.cjs'))

// serverInfo.version is the package version — read from the package.json that
// ships beside bin/ (npm always packs it), never a hand-kept constant.
const PACKAGE_VERSION = (() => {
  try {
    return JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'package.json'), 'utf8')).version || '0.0.0'
  } catch (_) {
    return '0.0.0'
  }
})()
const API_BASE = process.env.SYMBOLS_API_URL || 'https://api.symbols.app'

// ---------------------------------------------------------------------------
// Credential (docs/F1B-STDIO-LOGIN.md). No tool takes one. The server reads it
// on each call from its own environment (SYMBOLS_TOKEN, then SMBLS_TOKEN;
// SYMBOLS_API_KEY for an integration key), else from the Symbols CLI sign-in
// in $HOME/.smblsrc — the profile of THIS server's API base, nothing else.
// Read only. Every value the server can see is redacted from every answer.
// ---------------------------------------------------------------------------

const TOKEN_ENV = ['SYMBOLS_TOKEN', 'SMBLS_TOKEN']
const API_KEY_ENV = 'SYMBOLS_API_KEY'
const TOKEN_FIELDS = ['authToken', 'token', 'accessToken', 'jwt'] // the CLI's order
const SECRET_FIELDS = [...TOKEN_FIELDS, 'refreshToken', 'cliSessionKey']
const CREDENTIAL_ARGS = new Set(['password', 'token', 'api_key', 'apikey', 'access_token',
  'accesstoken', 'refresh_token', 'refreshtoken', 'jwt', 'secret'])
const DEFAULT_API_BASE = 'https://api.symbols.app'
const REDACTED = '[redacted]'
const MIN_SECRET_LEN = 8 // shorter strings are not credentials and would mangle text

const SETUP_STEPS = 'To connect a Symbols account, set it up outside this chat:\n' +
  '1. Run `smbls login` in a terminal (the Symbols CLI sign-in), then call `login` again.\n' +
  '2. Or set `SYMBOLS_TOKEN` (or `SYMBOLS_API_KEY` for an integration key) in the `env` ' +
  'block of this server in your MCP client config, then restart the server.\n' +
  'Never paste a password, token or key into the chat.'

function refusalText (names) {
  return `This tool takes no credential argument (sent: ${names.join(', ')}). ` +
    'The Symbols MCP server reads the credential from its own environment or from ' +
    'the Symbols CLI sign-in, never from the chat. Treat a value already sent in a ' +
    `chat as exposed.\n\n${SETUP_STEPS}`
}

function normalizeBase (url) {
  if (!url || typeof url !== 'string') return ''
  const s = url.trim()
  const m = /^([a-z][a-z0-9+.-]*):\/\/([^/?#]+)([^?#]*)/i.exec(s)
  if (!m) return s.replace(/\/+$/, '')
  return `${m[1].toLowerCase()}://${m[2].toLowerCase()}${m[3].replace(/\/+$/, '')}`
}

function envValue (name) {
  const v = (process.env[name] || '').trim()
  // A desktop host that leaves an unset setting as its placeholder.
  return v.startsWith('${') && v.endsWith('}') ? '' : v
}

function loadCliConfig () {
  try {
    const data = JSON.parse(fs.readFileSync(path.join(os.homedir(), '.smblsrc'), 'utf8'))
    return data && typeof data === 'object' && !Array.isArray(data) ? data : {}
  } catch (_) {
    return {}
  }
}

function firstToken (record) {
  for (const field of TOKEN_FIELDS) {
    const v = record && record[field]
    if (typeof v === 'string' && v.trim()) return v.trim()
  }
  return ''
}

function cliToken (state, apiBase) {
  const want = normalizeBase(apiBase)
  if (state.profiles && typeof state.profiles === 'object') {
    for (const [key, record] of Object.entries(state.profiles)) {
      if (record && typeof record === 'object' && normalizeBase(key) === want) return firstToken(record)
    }
    return ''
  }
  // Legacy flat shape: one token, for its apiBaseUrl (the CLI's default when unset).
  return normalizeBase(state.apiBaseUrl || DEFAULT_API_BASE) === want ? firstToken(state) : ''
}

function resolveCredential () {
  for (const name of TOKEN_ENV) {
    const v = envValue(name)
    if (v) return { kind: 'token', value: v, source: 'environment' }
  }
  const key = envValue(API_KEY_ENV)
  if (key) return { kind: 'api_key', value: key, source: 'environment' }
  const token = cliToken(loadCliConfig(), API_BASE)
  if (token) return { kind: 'token', value: token, source: 'CLI sign-in' }
  return null
}

function knownSecrets () {
  const found = new Set(SECRET_ENV.map(name => (process.env[name] || '').trim()))
  const state = loadCliConfig()
  const collect = record => {
    if (!record || typeof record !== 'object') return
    for (const field of SECRET_FIELDS) if (typeof record[field] === 'string') found.add(record[field].trim())
  }
  collect(state)
  if (state.profiles && typeof state.profiles === 'object') Object.values(state.profiles).forEach(collect)
  if (state.cliSessionKeys && typeof state.cliSessionKeys === 'object') {
    for (const v of Object.values(state.cliSessionKeys)) if (typeof v === 'string') found.add(v.trim())
  }
  return [...found].filter(v => v.length >= MIN_SECRET_LEN).sort((a, b) => b.length - a.length)
}

const SECRET_SHAPES = [
  [/\b(bearer|apikey)(\s+)[A-Za-z0-9._~+/=-]{8,}/gi, `$1$2${REDACTED}`],
  [/\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}/g, REDACTED],
  [/\bsk_(?:live|test)_[A-Za-z0-9]{8,}/g, REDACTED]
]

// `text` with each known credential value replaced; with `shapes`, also any
// bearer / API-key / JWT shape (for error texts and stderr lines).
function redact (text, { shapes = false, secrets } = {}) {
  if (typeof text !== 'string' || !text) return text
  for (const v of (secrets || knownSecrets())) if (text.includes(v)) text = text.split(v).join(REDACTED)
  if (shapes) for (const [rx, rep] of SECRET_SHAPES) text = text.replace(rx, rep)
  return text
}

function credentialArgs (args) {
  if (!args || typeof args !== 'object') return []
  return Object.keys(args).filter(k => CREDENTIAL_ARGS.has(String(k).toLowerCase())).sort()
}

// ---------------------------------------------------------------------------
// Helpers — skills
// ---------------------------------------------------------------------------

function readSkill(filename) {
  const p = path.join(SKILLS_DIR, filename)
  return fs.existsSync(p) ? fs.readFileSync(p, 'utf8') : `Skill '${filename}' not found`
}

// ---------------------------------------------------------------------------
// get_project_rules — the core in 2 parts + on-demand sections. Mirrors
// symbols_mcp/server.py (RULES_SAFE_BYTES / _split_markdown_parts /
// _rules_core_parts): both servers print the same bytes for every part.
//
// The inline cap. Measured live in Claude Code 2.1.319 with default settings:
// - a tool answer longer than 50,000 (the client constant `mC=50000`, measured
//   on the string the client receives) is saved to a file, and the model gets a
//   2,000-char preview ("Output too large (48.9KB). Full output saved to …");
// - an answer above 25,000 tokens gets "exceeds maximum allowed tokens … saved
//   to <file>".
// Either way the text never reaches the model. So every answer of the docs
// tools — each core part, each section part, each CLI / SDK reference part,
// each generate_* / convert_* answer — stays at or under RULES_SAFE_BYTES UTF-8
// bytes, the whole answer as the client receives it (head and continuation
// lines included). Bytes, not chars: a byte count is never below the char
// count. This server answers every tool with one text block and no
// structuredContent, so the string the client receives is the answer itself.
// ---------------------------------------------------------------------------
const RULES_SAFE_BYTES = 45000
// A served part is a head line + its body + (when more parts follow) a
// continuation line. The splitter packs bodies to RULES_PART_BUDGET bytes, so
// that frame always fits inside RULES_SAFE_BYTES.
const RULES_PART_FRAME_BYTES = 300
const RULES_PART_BUDGET = RULES_SAFE_BYTES - RULES_PART_FRAME_BYTES
// get_project_rules() with no section: the core, always exactly 2 parts.
const RULES_CORE_PARTS = 2
const RULES_SECTIONS = [
  ['FRAMEWORK', 'FRAMEWORK.md', 'authoritative — project structure, plugins, theming, SSR, publish'],
  ['DESIGN_SYSTEM', 'DESIGN_SYSTEM.md', 'authoritative — design-system contract + token catalog'],
  ['RULES', 'RULES.md', 'the full strict rule list (Rule 0–70) — flat API, signal reactivity, tokens, polyglot, fetch, helmet, theme, reuse, icons'],
  ['COMPONENTS', 'COMPONENTS.md', 'built-in component catalog from @symbo.ls/default-config — REUSE via bare PascalCase keys; never redefine'],
  ['DEFAULT_COMPONENTS', 'DEFAULT_COMPONENTS.md', 'full source/structure of every built-in — props they expose, how to compose them'],
  ['SYNTAX', 'SYNTAX.md', 'DOMQL v3.14 syntax reference — flat element API, signal reactivity, state, router, fetch, polyglot, helmet'],
  ['PATTERNS', 'PATTERNS.md', 'canonical compositional patterns'],
  ['SNIPPETS', 'SNIPPETS.md', 'project-level snippet patterns'],
  ['SHARED_LIBRARIES', 'SHARED_LIBRARIES.md', 'when to read / never edit cross-package code'],
  ['WORKSPACE', 'WORKSPACE.md', 'multi-app monorepo topology — two project shapes, two-file contract, onboarding checklist'],
  ['FRANKABILITY', 'FRANKABILITY.md', 'every @symbo.ls/frank-audit rule with wrong vs canonical examples — code that survives frank.toJSON'],
  ['FRANKABILITY_CATALOG', 'FRANKABILITY_CATALOG.md', 'the FA rule catalog (FA0xx–FA9xx) in full'],
  ['FRANK_FIX_WORKFLOW', 'FRANK_FIX_WORKFLOW.md', 'LLM reference card for the prescription → edit-op flow (apply_frankability_edit_ops contract)'],
  ['COMMON_MISTAKES', 'COMMON_MISTAKES.md', 'hard-won failure cases — read before replaying them'],
  ['LEARNINGS', 'LEARNINGS.md', 'more hard-won failure cases'],
  ['DEFAULT_PROJECT', 'DEFAULT_PROJECT.md', 'recommended baseline design-system values + the default-library catalog']
]
const RULES_NEXT_STEP = [
  ['write or edit ANY DOMQL element/component/page', 'SYNTAX, then COMPONENTS'],
  ['define a NEW component', 'COMPONENTS, DEFAULT_COMPONENTS, PATTERNS'],
  ['touch designSystem/ (colors, typography, spacing, themes)', 'DESIGN_SYSTEM, DEFAULT_PROJECT'],
  ['emit code that will be published (frank.toJSON)', 'FRANKABILITY, then FRANKABILITY_CATALOG on demand'],
  ['run the frank fix loop (prescribe/apply edit ops)', 'FRANK_FIX_WORKFLOW'],
  ['project layout, plugins, SSR, publish, theming internals', 'FRAMEWORK'],
  ['multi-app monorepo / shared libraries', 'WORKSPACE, SHARED_LIBRARIES'],
  ['read the full rule list beyond the STRICT subset', 'RULES (every part: part=1, then the call each part names)'],
  ['a result looks wrong and you do not know why', 'COMMON_MISTAKES, LEARNINGS']
]
const RULES_SECTION_BY_NAME = Object.fromEntries(RULES_SECTIONS.map(([n, f, d]) => [n, { file: f, desc: d }]))

function normalizeSectionName(raw) {
  let n = String(raw).trim().replace(/^['"]|['"]$/g, '').toUpperCase()
  if (n.endsWith('.MD')) n = n.slice(0, -3)
  return n.replace(/-/g, '_')
}

// The size the cap counts: UTF-8 bytes.
function utf8Len (text) {
  return Buffer.byteLength(text, 'utf8')
}

// 45000 → "45,000", as Python's f"{n:,}" (no locale data needed).
function groupDigits (n) {
  return String(n).replace(/\B(?=(\d{3})+(?!\d))/g, ',')
}

// The start of a fenced code block: 3+ backticks or tildes, after any indent.
// A backtick run followed by another backtick on the line is inline code, not
// a fence (a backtick fence's info string holds no backtick).
const FENCE_RUN = /^\s*(`{3,}|~{3,})/

// Cut `lines` before every heading line of `level` (2 → `## `, 3 → `### `,
// 4 → `#### `) that is outside a fenced code block — a heading line inside a
// fence is no cut point. A block above `limit` bytes is cut again at the next
// level, down to `#### `; a block with no cut point left stays whole. A heading
// line is never a table row, so no cut falls inside a table. Mirrors
// server.py _markdown_blocks.
function markdownBlocks (lines, level, limit) {
  const marker = '#'.repeat(level) + ' '
  const blocks = []
  let cur = []
  let fence = null // [char, run length] of the open fence
  for (const line of lines) {
    if (fence === null) {
      if (line.startsWith(marker) && cur.length) { blocks.push(cur); cur = [] }
      const m = FENCE_RUN.exec(line)
      if (m && !(m[1][0] === '`' && line.slice(m[0].length).includes('`'))) fence = [m[1][0], m[1].length]
    } else {
      const mark = line.trim()
      if (mark.length >= fence[1] && mark === fence[0].repeat(mark.length)) fence = null
    }
    cur.push(line)
  }
  if (cur.length) blocks.push(cur)
  const out = []
  for (const block of blocks) {
    const text = block.join('\n')
    if (level < 4 && utf8Len(text) > limit) out.push(...markdownBlocks(block, level + 1, limit))
    else out.push(text)
  }
  return out
}

// Split markdown into parts of at most `limit` UTF-8 bytes each: cut only
// before a heading line outside a fenced code block (`## `, then `### ` and
// `#### ` inside a larger block), packed greedily in order; parts.join('\n')
// is the text exactly; nothing is ever truncated. Mirrors
// server.py _split_markdown_parts.
function splitMarkdownParts (text, limit = RULES_PART_BUDGET) {
  if (utf8Len(text) <= limit) return [text]
  const parts = []
  let acc = []
  let size = 0
  for (const block of markdownBlocks(text.split('\n'), 2, limit)) {
    const n = utf8Len(block)
    if (acc.length && size + 1 + n > limit) { parts.push(acc.join('\n')); acc = []; size = 0 }
    size = acc.length ? size + 1 + n : n
    acc.push(block)
  }
  if (acc.length) parts.push(acc.join('\n'))
  return parts
}

function otherSkills() {
  const out = {}
  for (const f of fs.readdirSync(SKILLS_DIR)) {
    if (!f.endsWith('.md')) continue
    const stem = f.slice(0, -3)
    if (!RULES_SECTION_BY_NAME[stem]) out[stem.toUpperCase()] = f
  }
  return out
}

function rulesSectionIndex() {
  const rows = RULES_SECTIONS.map(([n, f, d]) => {
    const text = readSkill(f)
    const parts = splitMarkdownParts(text).length
    const how = `section='${n}'` + (parts > 1 ? `, part=1..${parts}` : '')
    return `| ${n} | ${groupDigits(utf8Len(text))} | ${parts} | ${d} | \`get_project_rules(${how})\` |`
  })
  const others = Object.keys(otherSkills()).sort().map(o => `\`${o}\``).join(', ')
  return '# SECTION INDEX — fetch on demand\n\n' +
    `Every answer of this tool stays at or under ${groupDigits(RULES_SAFE_BYTES)} UTF-8 bytes, head and continuation lines included, so it reaches the model inline (Claude Code saves an answer above 50,000 chars or 25,000 tokens to a file instead). Fetch one section per call; a section with more than one part needs one call per part, and each part names the next call.\n\n` +
    '| Section | Bytes | Parts | What it holds | How to fetch |\n|---|---:|---:|---|---|\n' + rows.join('\n') +
    `\n\nAlso fetchable by name (not one of the 16 sections): ${others}.\n\n` +
    `\`get_project_rules(full=True)\` returns the legacy one-shot concatenation of the 16 sections (${groupDigits(utf8Len(rulesFullBundle()))} bytes) — only for clients with no tool-output cap.\n`
}

function rulesNextStep() {
  return '# NEXT STEP — which sections to pull for your task\n\n' +
    'The 2 core parts are NOT the full ruleset. Before you write code, pull the sections your task needs (one call per part):\n\n' +
    '| Your task | Call `get_project_rules(section=...)` for |\n|---|---|\n' +
    RULES_NEXT_STEP.map(([t, s]) => `| ${t} | ${s} |`).join('\n') +
    '\n\nMinimum for any code-writing task: `SYNTAX` + `COMPONENTS` + `FRANKABILITY`.\n'
}

// RULES.md cut for the core, at call time: the preamble, every STRICT rule as
// [heading, full text] in file order, and one index row per rule heading.
// Mirrors server.py _rules_md_split.
function rulesMdSplit() {
  const text = readSkill('RULES.md')
  const lines = text.split('\n')
  const heads = lines.map((l, i) => (l.startsWith('## Rule ') ? i : -1)).filter(i => i >= 0)
  if (!heads.length) return [text.trimEnd(), [], []]
  const preamble = lines.slice(0, heads[0]).join('\n').trimEnd()
  const bounds = heads.concat([lines.length])
  const strict = []
  const index = []
  heads.forEach((start, n) => {
    const body = lines.slice(start, bounds[n + 1])
    const heading = body[0].slice(3).trim()
    if (heading.includes('STRICT')) {
      index.push(`- **${heading}**`)
      strict.push([heading, body.join('\n').trimEnd()])
    } else {
      index.push(`- ${heading} — full text: \`section='RULES'\``)
    }
  })
  return [preamble, strict, index]
}

function frankabilityChecklist() {
  const text = readSkill('FRANKABILITY.md')
  const i = text.indexOf('\n## Quick reference')
  const tail = i >= 0 ? text.slice(i + 1) : text
  return "# FRANKABILITY — HARD CHECKLIST (from FRANKABILITY.md; full rule text: `section='FRANKABILITY'`)\n\n" + tail.trimEnd()
}

// One line naming the smbls build the documented examples ran against
// (skills/runtime-checked.json, written by scripts/check-runtime-examples.sh
// only after the examples pass). Mirrors server.py _runtime_checked_line.
function runtimeCheckedLine() {
  try {
    const stamp = JSON.parse(fs.readFileSync(path.join(SKILLS_DIR, 'runtime-checked.json'), 'utf8'))
    if (!stamp.smbls || !stamp.checked) return ''
    return `Runtime: these rules were checked against smbls ${stamp.smbls} (${stamp.checked}) by running ` +
      'their key examples on that build. On another smbls version, behaviour can differ.\n\n'
  } catch (e) {
    return ''
  }
}

const CORE_SEP = '\n\n---\n\n'
const CORE_CONTINUES = '\n\n<!-- continues: get_project_rules(part=2) (part 2 of 2) -->\n'

// The core of the ruleset as exactly RULES_CORE_PARTS (2) answers, binding
// first. Part 1: a short header, the list of every STRICT rule heading (each
// marked with the part that holds its full text), the reuse directive, the
// frankability checklist, the RULES preamble, then the STRICT rules in RULES.md
// order, each whole, as many as fit in RULES_SAFE_BYTES; it ends with the call
// for part 2. Part 2: the remaining STRICT rules (binding too), then the
// reference: all rule headings, the SECTION INDEX and the NEXT STEP table.
// Mirrors server.py _rules_core_parts.
function rulesCoreParts() {
  const [preamble, strict, indexRows] = rulesMdSplit()
  const fixed = [readSkill('REUSE.md'), frankabilityChecklist(), '# RULES — PREAMBLE (from RULES.md)\n\n' + preamble]
  const runtime = runtimeCheckedLine()
  // k = how many STRICT rules part 1 holds in full. "(part 1)" and "(part 2)"
  // are the same length, so k does not change the list's size.
  const part1 = (k) => {
    const holds = k < strict.length
      ? 'carries binding rules too — the STRICT rules marked "(part 2)" in the list below — and then the reference'
      : 'holds the reference'
    const header = '# SYMBOLS / DOMQL RULES — CORE, PART 1 OF 2\n\n' +
      'The core of the mandatory ruleset comes in 2 parts; read both before you write code. ' +
      `Part 2 (\`get_project_rules(part=2)\`) ${holds}: all rule headings, the SECTION INDEX ` +
      '(every section, its size and parts) and the NEXT STEP table (which sections your task needs).\n\n' +
      runtime + '---\n\n'
    const listing = `# STRICT RULES — all ${strict.length} (from RULES.md; each in full in the part named)\n\n` +
      strict.map(([h], i) => `- (part ${i < k ? 1 : 2}) ${h}`).join('\n')
    const blocks = [listing, ...fixed]
    if (k) blocks.push('# RULES — STRICT RULES IN FULL (part 1 of 2)\n\n' + strict.slice(0, k).map(([, b]) => b).join('\n\n'))
    return header + blocks.join(CORE_SEP) + CORE_CONTINUES
  }
  let k = 0
  while (k < strict.length && utf8Len(part1(k + 1)) <= RULES_SAFE_BYTES) k++
  const rest = strict.slice(k)
  const header2 = '# SYMBOLS / DOMQL RULES — CORE, PART 2 OF 2\n\n' +
    (rest.length
      ? 'Binding: the STRICT rules below are as mandatory as those in part 1 (`get_project_rules()`). Then the reference: all rule headings, the SECTION INDEX and the NEXT STEP table.\n\n'
      : 'The reference: all rule headings, the SECTION INDEX and the NEXT STEP table. Part 1 (`get_project_rules()`) holds every STRICT rule in full.\n\n') +
    '---\n\n'
  const blocks2 = []
  if (rest.length) blocks2.push('# RULES — STRICT RULES IN FULL (part 2 of 2)\n\n' + rest.map(([, b]) => b).join('\n\n'))
  blocks2.push(
    "# RULES — ALL RULE HEADINGS (STRICT ones in bold: their full text is in the 2 core parts; the rest are in `section='RULES'`)\n\n" + indexRows.join('\n'),
    rulesSectionIndex(),
    rulesNextStep()
  )
  return [part1(k), header2 + blocks2.join(CORE_SEP)]
}

function rulesCoreResponse(n) {
  if (!Number.isInteger(n) || n < 1 || n > RULES_CORE_PARTS) {
    throw new Error(`The core has ${RULES_CORE_PARTS} parts; part=${n} is out of range. Use get_project_rules() for part 1 and get_project_rules(part=2) for part 2.`)
  }
  return rulesCoreParts()[n - 1]
}

function rulesFullBundle() {
  return [readSkill('REUSE.md')].concat(RULES_SECTIONS.map(([, f]) => readSkill(f))).join('\n\n---\n\n')
}

function rulesSectionResponse(rawSections, part) {
  const names = String(rawSections).split(/[,\s]+/).filter(Boolean).map(normalizeSectionName)
  const others = otherSkills()
  const resolved = []
  for (const name of names) {
    if (RULES_SECTION_BY_NAME[name]) resolved.push([name, splitMarkdownParts(readSkill(RULES_SECTION_BY_NAME[name].file))])
    else if (others[name]) resolved.push([name, splitMarkdownParts(readSkill(others[name]))])
    else throw new Error(`Unknown section '${name}'. Valid bundle sections: ${RULES_SECTIONS.map(r => r[0]).join(', ')}. Other fetchable skills: ${Object.keys(others).sort().join(', ')}. Call get_project_rules() with no arguments for part 1 of the core; part 2 (get_project_rules(part=2)) holds the section index.`)
  }
  if (resolved.length > 1) {
    const multi = resolved.filter(([, p]) => p.length > 1).map(([n]) => n)
    if (multi.length) throw new Error(`Section(s) ${multi.join(', ')} have more than one part and must be fetched alone: get_project_rules(section='<name>', part=N).`)
    const out = resolved.map(([n, p]) => partHead(n, p[0], 1, 1) + p[0]).join(CORE_SEP)
    if (utf8Len(out) > RULES_SAFE_BYTES) {
      const sizes = resolved.map(([n, p]) => `${n}=${groupDigits(utf8Len(p[0]))}`).join(', ')
      throw new Error(`Requested sections total ${groupDigits(utf8Len(out))} bytes, above the ${groupDigits(RULES_SAFE_BYTES)}-byte cap (${sizes}). Fetch them one call at a time.`)
    }
    return out
  }
  const [name, parts] = resolved[0]
  return skillPartResponse(name, parts, Number(part) || 1, k => `get_project_rules(section='${name}', part=${k})`)
}

function partHead (name, body, n, total) {
  return total === 1
    ? `<!-- section ${name} (${groupDigits(utf8Len(body))} bytes) -->\n`
    : `<!-- section ${name} part ${n} of ${total} (${groupDigits(utf8Len(body))} bytes) -->\n`
}

// One part of a skill split by splitMarkdownParts: a head line, the body and,
// when more parts follow, a continuation line naming call(n + 1) — the exact
// next call in the tool the caller used. Mirrors server.py _skill_part_response.
function skillPartResponse(name, parts, n, call) {
  if (!Number.isInteger(n) || n < 1 || n > parts.length) throw new Error(`Section '${name}' has ${parts.length} part(s); part=${n} is out of range. Use part=1..${parts.length}.`)
  const body = parts[n - 1]
  const tail = n < parts.length ? `\n\n<!-- continues: ${call(n + 1)} (part ${n + 1} of ${parts.length}) -->\n` : ''
  return partHead(name, body, n, parts.length) + body + tail
}

// get_cli_reference / get_sdk_reference: CLI.md and SDK.md are above the cap,
// so each is served in the parts get_project_rules(section='CLI' / 'SDK')
// serves. Mirrors server.py: no part → part 1, part 0 is out of range.
function referencePart(name, file, tool, part) {
  const n = part === undefined || part === null ? 1 : Number(part)
  return skillPartResponse(name, splitMarkdownParts(readSkill(file)), n, k => `${tool}(part=${k})`)
}

function cliReference(part) {
  return referencePart('CLI', 'CLI.md', 'get_cli_reference', part)
}

function sdkReference(part) {
  return referencePart('SDK', 'SDK.md', 'get_sdk_reference', part)
}

// The skills each generate_* / convert_* tool gives as its context, in read
// order — the lists in server.py (GENERATE_COMPONENT_SKILLS, …), which is
// canonical; tests/test_generate_context_calls.py checks both servers print
// the same bytes. Inlined, each set is several hundred thousand bytes, so the
// default answer names the get_project_rules calls that serve them;
// full=true inlines them in one answer.
const GENERATE_COMPONENT_SKILLS = ['FRAMEWORK.md', 'DESIGN_SYSTEM.md', 'RULES.md', 'COMMON_MISTAKES.md', 'COMPONENTS.md', 'SYNTAX.md', 'MODERN_STACK.md', 'FRANKABILITY.md', 'COOKBOOK.md', 'DEFAULT_PROJECT.md']
const GENERATE_PAGE_SKILLS = ['FRAMEWORK.md', 'DESIGN_SYSTEM.md', 'RULES.md', 'COMMON_MISTAKES.md', 'PROJECT_STRUCTURE.md', 'SHARED_LIBRARIES.md', 'WORKSPACE.md', 'MODERN_STACK.md', 'FRANKABILITY.md', 'PATTERNS.md', 'SNIPPETS.md', 'COMPONENTS.md', 'DEFAULT_PROJECT.md']
const CONVERT_REACT_SKILLS = ['FRAMEWORK.md', 'DESIGN_SYSTEM.md', 'RULES.md', 'MIGRATION.md', 'SYNTAX.md', 'MODERN_STACK.md', 'FRANKABILITY.md', 'COMPONENTS.md', 'LEARNINGS.md', 'DEFAULT_PROJECT.md']
const CONVERT_HTML_SKILLS = ['FRAMEWORK.md', 'DESIGN_SYSTEM.md', 'RULES.md', 'SYNTAX.md', 'MODERN_STACK.md', 'FRANKABILITY.md', 'COMPONENTS.md', 'SNIPPETS.md', 'LEARNINGS.md', 'DEFAULT_PROJECT.md']
// What every generate_* / convert_* answer lists under "Before you write code",
// after the 2 core parts: the NEXT STEP table's minimum for any code-writing
// task. convert_react adds the migration guide. Every other skill of the tool's
// list goes under "When the task needs it", one line each. Mirrors server.py.
const BEFORE_CODE_SKILLS = ['SYNTAX.md', 'COMPONENTS.md', 'FRANKABILITY.md']
const CONVERT_REACT_BEFORE_CODE = BEFORE_CODE_SKILLS.concat(['MIGRATION.md'])
// The line every answer that names calls carries, word for word.
const SKIP_CALL_LINE = 'Skip a call that you already made in this session.'

// [call, what it serves] for every part of one skill, from the splitter at call
// time. A missing skill file has no calls. Mirrors server.py _part_calls.
function partCalls (file) {
  if (!fs.existsSync(path.join(SKILLS_DIR, file))) return []
  const name = file.slice(0, -3)
  const total = splitMarkdownParts(readSkill(file)).length
  if (total === 1) return [[`get_project_rules(section='${name}')`, file]]
  const calls = []
  for (let i = 1; i <= total; i++) calls.push([`get_project_rules(section='${name}', part=${i})`, `${file}, part ${i} of ${total}`])
  return calls
}

// [call, what it serves]: the 2 core parts, then every part of each skill, in
// order — the "Before you write code" calls. Mirrors server.py _context_calls.
function contextCalls (skills) {
  const calls = [
    ['get_project_rules()', `the core, part 1 of ${RULES_CORE_PARTS}`],
    ['get_project_rules(part=2)', `the core, part 2 of ${RULES_CORE_PARTS}`]
  ]
  for (const file of skills) calls.push(...partCalls(file))
  return calls
}

function numberedCalls (calls) {
  return calls.map(([call, what], i) => `${i + 1}. \`${call}\` — ${what}`).join('\n')
}

// One line on what a skill holds: its RULES_SECTIONS description, else the
// skill file's own `# ` title. Mirrors server.py _skill_desc.
function skillDesc (file) {
  const entry = RULES_SECTION_BY_NAME[file.slice(0, -3)]
  if (entry) return entry.desc
  for (const line of readSkill(file).split('\n')) {
    if (line.startsWith('# ')) return line.slice(2).trim()
  }
  return file
}

// One line per skill: its name, its parts and bytes, what it holds, and its
// first exact call (each part names the next). Mirrors server.py _skill_line.
function skillLine (file) {
  const name = file.slice(0, -3)
  const text = readSkill(file)
  const total = splitMarkdownParts(text).length
  const size = `${total} part${total > 1 ? 's' : ''}, ${groupDigits(utf8Len(text))} bytes`
  const call = total === 1
    ? `Call: \`get_project_rules(section='${name}')\`.`
    : `First call: \`get_project_rules(section='${name}', part=1)\`.`
  return `- \`${name}\` (${size}): ${skillDesc(file)}. ${call}`
}

function skillLines (skills) {
  return skills.filter(f => fs.existsSync(path.join(SKILLS_DIR, f))).map(skillLine).join('\n')
}

// The Context section of a generate_* / convert_* answer, instead of the
// context itself: "Before you write code" — every call for the 2 core parts and
// every part of `before`; "When the task needs it" — one line per other skill
// of `skills`, in their order. Mirrors server.py _context_section.
function contextSection (title, before, skills) {
  const later = skills.filter(f => !before.includes(f))
  return `## Context — ${title}\n\n` +
    `${SKIP_CALL_LINE}\n\n` +
    'The context is not inlined: in one answer it is far above what a client passes to the model inline. ' +
    'On a client with no tool-output cap, call this tool again with `full=True` to get it in one answer.\n\n' +
    '### Before you write code\n\n' +
    `${numberedCalls(contextCalls(before))}\n\n` +
    '### When the task needs it\n\n' +
    'Fetch a skill when the task needs it. Each part names the next call.\n\n' +
    `${skillLines(later)}\n`
}

// detect_environment: the text for each environment it detects and the
// reference skills it names (it inlined them before) — server.py's bytes
// (DETECT_ENVIRONMENT_SKILLS and detect_environment, which is canonical).
const DETECT_ENVIRONMENT_SKILLS = {
  local_project: ['PROJECT_STRUCTURE.md', 'SHARED_LIBRARIES.md'],
  cdn: ['RUNNING_APPS.md'],
  json_runtime: ['RUNNING_APPS.md'],
  remote_server: ['RUNNING_APPS.md'],
  unknown: ['RUNNING_APPS.md']
}
const DETECT_ENVIRONMENT_TEXT = {
  local_project: `## Your Environment: Local Project

You're working in a standard Symbols project with file-based structure.

### Code Format
- Components: \`export const Name = { extends: 'Flex', ... }\` in \`components/\`
- Pages: \`export const pageName = { extends: 'Page', ... }\` in \`pages/\`
- State: \`export default { key: value }\` in \`state.js\`
- Functions: \`export const fn = function() {}\` in \`functions/\`
- No imports between files (except pages/index.js)

### Commands
\`\`\`bash
npm start          # dev server
smbls build        # production build
smbls push         # deploy to platform
smbls deploy       # deploy to provider
\`\`\`

`,
  cdn: `## Your Environment: CDN (Browser-Only)

You're running Symbols directly in the browser via CDN import.

### Code Format
- Single HTML file with \`<script type="module">\`
- Import: \`import { create } from 'https://esm.sh/smbls'\`
- Define app as inline object tree
- Mount: \`create(App, { designSystem, components, functions, state })\`
- Components defined as JS variables (no file-based registry)

### Limitations
- No file-based routing (use tab/view switching)
- No SSR
- \`childExtends: 'Name'\` needs components passed to \`create()\`

`,
  json_runtime: `## Your Environment: JSON Runtime (Frank)

You're running Symbols from serialized JSON project data.

### Code Format
- Project data is a JSON object with components, pages, designSystem, state, functions
- Functions are serialized as strings
- Convert with: \`smbls frank to-json ./symbols\` or \`toJSON({ entry: './symbols' })\`
- Reverse with: \`smbls frank to-fs data.json -o ./output\` or \`toFS(data, './output')\`
- Can be loaded by Mermaid server via JSON_PATH env var

`,
  remote_server: `## Your Environment: Remote Symbols Server (Mermaid)

You're working with the Mermaid rendering server for hosted Symbols apps.

### URL Patterns
- Production: \`https://app.user.preview.symbols.app/\`
- Development: \`https://app.user.preview.dev.symbols.app/\`
- Staging: \`https://app.user.preview.staging.symbols.app/\`
- Legacy: \`https://app.symbo.ls/\`
- Custom domains supported

### Deployment
\`\`\`bash
smbls push    # deploy to Symbols platform
\`\`\`

`,
  unknown: `## Could Not Determine Environment

Provide more details about your project files to get specific guidance.

`
}

// The reference skills of an answer, named instead of inlined: one line each.
// Mirrors server.py _references_block.
function referencesBlock (skills) {
  return '### References\n\n' +
    `${SKIP_CALL_LINE}\n\n` +
    'The reference files are not inlined. Fetch the ones the task needs. Each part names the next call.\n\n' +
    `${skillLines(skills)}\n`
}

// audit_component(include_playbook=true): the AUDIT.md playbook, named instead
// of inlined: every get_project_rules call for it, in order. Mirrors server.py
// _playbook_block.
function playbookBlock () {
  return '\n---\n\n## Audit Playbook (AUDIT.md)\n\n' +
    `${SKIP_CALL_LINE}\n\n` +
    'The playbook is not inlined. Make these calls, in this order:\n\n' +
    `${numberedCalls(partCalls('AUDIT.md'))}\n`
}

// The task frames of generate_* / convert_*: the same bytes as server.py's
// (server.py is canonical; tests/test_generate_context_calls.py compares
// the two servers' answers byte for byte).
function generateComponentFrame (description, componentName) {
  return `# Generate Component: ${componentName}

## Description
${description}

## Requirements (STRICT — read FRAMEWORK.md and DESIGN_SYSTEM.md before generating)

### Identity & syntax
- Named export: \`export const ${componentName} = { ... }\`. Plain object — never function/class.
- Flat element API: props on the element (no \`props: {}\` wrapper). Event handlers flat top-level (\`onClick\`, \`onInit\`, NEVER \`on: {}\`). Reactive prop functions take \`(el, s)\` — NEVER \`({ props, state })\`.
- ⚠️ **PascalCase child keys ONLY** — lowercase keys (\`h1:\`, \`nav:\`, \`form:\`, \`hgroup:\`) NEVER render. #1 cause of "missing content" (Rule 6).
- NO imports between project files — PascalCase keys auto-extend registered components, functions called via \`el.call('fnName', …)\` (Rule 2/8/33).

### Reusability — MANDATORY (Rule 6 / Rule 61)
- **Auto-extend by key.** A key that names a registered component IS that component when it has no \`extends\`: \`Navbar: {}\`, not \`Navbar: { extends: 'Navbar' }\`. Multi-instance → \`Navbar_1\`, \`Navbar_2\` (the part before \`_\` auto-extends; never \`Navbar1\`). A key WITH \`extends\` is a role name, and that is right (\`SidebarNav: { extends: 'Navbar' }\`, \`TabHome: { extends: 'Button' }\`) — unless the name misleads: it names a DIFFERENT registered component (\`Title: { extends: 'PageHeaderTitle' }\`), or it is an HTML tag name, a generic word or a placeholder (\`Header\`, \`Row\`, \`Foo\`). Name it for its role; never rename it to the base. Other forms: multi-base composition (\`extends: ['Hgroup', 'Form']\`) and nested-child chains (\`extends: 'AppShell > Sidebar'\`).
- **Extract every duplicated shape** to \`components/<Name>.js\`. Repeated PascalCase blocks = candidates for extraction.
- For lists/groups of similar children → \`childExtends: 'Name'\` (+ \`childrenAs: 'state'\` if data-driven; preferred for reusability).
- For shared per-child overrides → \`childProps: { … }\` on the parent.
- NEVER inline-object \`childExtends: { tag: 'button', ... }\` — must be a quoted string referencing a registered component (frank serialization breaks otherwise).

### Design system — STRICT (Rules 27/28)
- ALL values MUST use design system tokens. ZERO px, ZERO hex/rgb/hsl, ZERO raw ms.
- **Sequence families share letter alphabets but NOT values.** Typography (\`fontSize\`), spacing (\`padding\`/\`margin\`/\`gap\`/\`width\`/\`height\`/etc.), and timing (\`transition\` duration) each generate their own sequence from \`{ base, ratio }\`. \`fontSize: 'B'\` ≈ 25px, \`padding: 'B'\` ≈ 26px, \`transition: 'B'\` ≈ 200ms — same letter, different values per family. There are NO custom-named spacing/typography/timing tokens — only the generated sequence + sub-tokens (\`A1\`, \`A2\`, \`B1\`, etc.).
- Name-based families: colors (\`'primary'\`, \`'surface'\`, \`'gray.5'\`, \`'blue.7'\`, \`'gray+20'\`), themes, gradients, shadows, icons.
- Color modifiers: \`.N\` is alpha (\`'white.5'\` = 50% opacity), \`+N\` lightens, \`-N\` darkens (both lightness, NOT raw RGB), \`=N\` absolute lightness %.
- **Icons (Rule 29 / Rule 62 — CRITICAL):** ALWAYS render via the \`Icon\` component referencing \`designSystem.icons\` by name (\`{ extends: 'Icon', icon: 'name' }\`). NEVER \`html: '<svg ...>'\` (BANNED — bypasses design system, breaks Brender SSR, breaks theme color resolution, breaks sprite deduping). NEVER \`tag: 'svg'\`, NEVER \`tag: 'path'\` / \`tag: 'circle'\` / \`tag: 'rect'\`. NEVER \`extends: 'Svg'\` for an icon (\`Svg\` is reserved for non-icon backgrounds). Every SVG, no exceptions, lives in \`designSystem/icons.js\`.

### Modern stack — MANDATORY
- **Polyglot (Rule 48):** All user-facing text via \`'{{ key | polyglot }}'\` template (reactive). Imperative: \`(el) => el.call('polyglot', 'key')\`. **NO \`t\` or \`tr\` function exists** — only \`polyglot\`. No exceptions for short strings (Submit/OK/Cancel/Loading).
- **Fetch (Rule 47):** Declarative \`fetch:\` prop (\`@symbo.ls/fetch\`). NEVER \`window.fetch\`/\`axios\` in components.
- **Helmet (Rule 49):** Page-level \`metadata: { title, description, ... }\`. NEVER \`document.title = …\`.
- **Router (Rule 42):** \`el.router(path, el.getRoot())\`. NEVER \`window.location.*\`.
- **Theme (Rule 50):** \`changeGlobalTheme(theme, targetConfig?)\` imported from \`smbls\`. NEVER \`setAttribute('data-theme', …)\`.

### DOM manipulation — BANNED (Rules 30/32/40)
- NEVER: \`document.querySelector\`, \`getElementById\`, \`addEventListener\`, \`classList.toggle\`, \`innerHTML =\`, \`setAttribute\`, \`parentNode\` traversal, \`el.node.style.X = …\`, \`XMLHttpRequest\`, \`EventSource\`/\`WebSocket\` at top level.
- Element traversal: \`el.lookdown('Key')\`, \`el.lookup('Key')\`, \`el.lookdownAll('Key')\`, \`el.getRoot()\` — NEVER browser DOM queries.

### Conditional rendering / animation
- For tabs/views use \`show:\`/\`hide:\` (keeps in DOM). For conditional content use \`if:\` (removes from DOM, **destructive — kills CSS transitions, focus, scroll, video playback**).
- Use \`.isX\` + \`'.isX'\` block for grouped conditional CSS (fully reactive — block re-applies when \`isX\` state changes).

### Layout
- \`flow:\` / \`align:\` are valid shorthands (\`flow: 'y'\` ≡ \`flexFlow: 'column'\`).
- Built-in atoms (Box, Flex, Grid, Hgroup, Form, Text, Img, Iframe, Svg, Picture, Video, Link, Button, Input, etc.) auto-apply when key matches — NEVER \`extends: 'Flex'\` / \`'Box'\` / \`'Text'\` (just name the key \`Flex: {...}\` etc.).
- Include responsive breakpoints (\`@tabletS\`, \`@mobileL\`, \`@dark\`, \`@light\`).

### Aesthetics
- Follow modern UI/UX: visual hierarchy, confident typography, minimal cognitive load.

`
}

function generatePageFrame (description, pageName) {
  return `# Generate Page: ${pageName}

## Description
${description}

## Requirements (STRICT — read FRAMEWORK.md and DESIGN_SYSTEM.md before generating)

### Identity & registration
- Export: \`export const ${pageName} = { ... }\`, extending \`'Page'\` (NEVER \`'Flex'\` / \`'Box'\`).
- Add to \`pages/index.js\` route map: \`'/${pageName}': ${pageName}\`. (\`pages/index.js\` is the ONLY file allowed to import siblings.)
- Page is a plain object composing components by PascalCase key — no imports between project files.

### Syntax (same rules as components)
- Flat element API; reactive prop functions \`(el, s)\`; flat \`onX\` events; lowercase child keys NEVER render.
- NO \`props: {}\` / \`on: {}\` / \`({ props, state })\` destructured signatures.

### Reusability — MANDATORY (Rule 6 / Rule 61)
- **Auto-extend by key.** A key that names a registered component IS that component when it has no \`extends\` (\`Navbar: {}\`). Multi-instance → \`Navbar_1\`, \`Navbar_2\`. A key WITH \`extends\` is a role name (\`SidebarNav: { extends: 'Navbar' }\`) — right unless it names a different registered component or is a tag name, a generic word or a placeholder (\`Header\`, \`Row\`, \`Foo\`): name it for its role, never rename it to the base.
- Extract every duplicated shape across pages to \`components/<Name>.js\`. NEVER duplicate inline.
- \`childExtends: 'Name'\` for lists/groups; \`childProps: { … }\` for shared per-child overrides.

### Design system — STRICT
- ALL values from design system tokens. ZERO px, hex, rgb, hsl, raw durations.
- **Icons (Rule 29 / Rule 62 — CRITICAL):** every SVG goes in \`designSystem/icons.js\` and is rendered via \`{ extends: 'Icon', icon: 'name' }\`. NEVER \`html: '<svg ...>'\`, NEVER \`tag: 'svg'\` / \`tag: 'path'\`, NEVER \`extends: 'Svg'\` for an icon.

### Modern stack — MANDATORY
- **Helmet (Rule 49):** \`metadata: { title, description, 'og:image', ... }\` (or \`metadata: (el, s) => ({ ... })\` for dynamic). NEVER \`document.title = …\`.
- **Fetch (Rule 47):** Declarative \`fetch: { from: 'table', cache: '5m', ... }\` (or array for parallel). Configure adapter once in \`config.js\`: \`db: { adapter: 'supabase', url, key }\`. NEVER \`window.fetch\`/\`axios\`.
- **Polyglot (Rule 48):** ALL user-facing text via \`'{{ heading | polyglot }}'\` template. Imperative: \`el.call('polyglot', 'key')\`. NO \`t\` or \`tr\` function — only \`polyglot\`.
- **Router (Rule 42):** \`el.router(path, el.getRoot())\`. NEVER \`window.location\`. Param routes (\`/blog/:id\`) populate \`state.params\`.
- **Theme (Rule 50):** \`changeGlobalTheme(theme, targetConfig?)\` imported from \`smbls\`. NEVER \`setAttribute('data-theme')\`.

### DOM bans (Rules 30/40/42)
- NEVER \`document.*\`, \`addEventListener\`, \`classList\`, \`innerHTML\`, \`setAttribute\`, \`parentNode\`, \`el.node.style.X = …\`, \`XMLHttpRequest\`, raw \`EventSource\`/\`WebSocket\`.

### Conditional rendering
- Tabs/views: \`show:\` / \`hide:\` (keeps in DOM). Conditional content: \`if:\` (removes from DOM — destructive: kills CSS transitions, focus, scroll, video).
- Grouped reactive CSS: \`isX: (el, s) => …\` + \`'.isX': { … }\` block (re-applies when state changes).

### Layout / responsive
- \`flow:\` / \`align:\` valid; built-in atoms auto-apply by key. Responsive breakpoints \`@tabletS\`, \`@mobileL\`, \`@dark\`, \`@light\`.

`
}

function convertReactFrame (sourceCode) {
  return `# Convert React → Symbols DOMQL

## Source Code to Convert
\`\`\`jsx
${sourceCode}
\`\`\`

## Conversion Rules (DOMQL — STRICT)
- Function/class components → plain object exports (\`export const X = { ... }\`)
- JSX → nested object children (PascalCase keys auto-extend registered components)
- import/export between project files → REMOVE (reference by string key, call functions via \`el.call('fn', …)\`)
- useState → \`state: { key: val }\`; updates via \`s.update({ key: newVal })\`
- useReducer → \`s.apply(fn)\` / \`s.applyFunction(fn)\`
- useEffect mount → \`onInit\` (before DOM) or \`onRender\` (after DOM). For data-loading effects, prefer the declarative \`fetch:\` prop (Rule 47).
- useEffect deps → \`onStateUpdate(changes, el, s, ctx)\` or signal-based reactive prop functions (the framework auto-tracks reads).
- useMemo / useCallback → not needed; reactive prop functions are memoized by signal subscription.
- props → flat on the component (NO \`props: {}\` wrapper — FORBIDDEN)
- onClick={handler} → \`onClick: (e, el, s) => { … }\` (flat top-level, NEVER \`on: { click }\`)
- className / styled-components → DOMQL CSS-in-props with **design system tokens only** (Rule 27/28). ZERO px, hex, rgb, hsl.
- .map() → \`children: (el, s) => s.items, childExtends: 'ItemName', childrenAs: 'state'\`
- conditional rendering → \`if: (el, s) => boolean\` (removes from DOM) or \`show:\`/\`hide:\` (keeps in DOM, for tabs)
- React.Fragment / \`<>...</>\` → not needed; just nest object keys.
- React Router \`<Link>\` / \`useNavigate()\` → \`extends: 'Link'\` with \`href\`; programmatic navigation via \`el.router(path, el.getRoot())\` (Rule 41/42)
- React Helmet / Next \`<Head>\` → page-level \`metadata: { title, description, ... }\` via @symbo.ls/helmet (Rule 49)
- fetch / axios / SWR / TanStack Query → declarative \`fetch: { from, cache, transform, … }\` via @symbo.ls/fetch (Rule 47). Caching/dedup/retry/refetch-on-focus are built in — DO NOT reimplement them.
- i18next / react-intl → \`@symbo.ls/polyglot\` with \`'{{ key | polyglot }}'\` template, \`el.call('polyglot', 'key')\`, \`el.call('setLang', 'ka')\` (Rule 48)
- localStorage state → state + fetch plugin's \`local\` adapter, or polyglot's \`setLang\` for language. NEVER raw \`localStorage.setItem\` in components.
- Theme switcher / dark mode → \`changeGlobalTheme()\` from @symbo.ls/scratch (Rule 50). NEVER \`setAttribute('data-theme', …)\` directly.
- **MANDATORY: ALL values MUST use design system tokens** — ZERO px values, ZERO hex colors, ZERO rgb/hsl
- Use \`Icon\` component for SVGs — never inline SVG markup, never \`tag: 'svg'\` (Rule 29)
- NO direct DOM manipulation — banned: \`document.*\`, \`addEventListener\`, \`classList\`, \`innerHTML\`, \`setAttribute\`, \`el.node.style.X = …\`, \`parentNode\`/\`children\` traversal (Rule 30/32/40)

`
}

function convertHtmlFrame (sourceCode) {
  return `# Convert HTML → Symbols DOMQL

## Source Code to Convert
\`\`\`html
${sourceCode}
\`\`\`

## Conversion Rules (DOMQL — STRICT)
- \`<div>\` with flex/grid → drop the wrapper; use \`flow: 'x'\`/\`flow: 'y'\` (replaces \`extends: 'Flex'\`) or \`display: 'grid'\` directly. Plain wrappers don't need \`extends: 'Box'\`.
- \`<span>\`, \`<p>\`, \`<h1>\`-\`<h6>\` → keep semantic via \`tag\` (\`P\`, \`H1\`–\`H6\` exist as default-library components).
- \`<a>\` → \`extends: 'Link'\` with \`href\` at root (NEVER inside \`attr: {}\`). For SPA navigation: \`onClick: (e, el) => { e.preventDefault(); el.router(href, el.getRoot()) }\`.
- \`<button>\` → \`extends: 'Button'\` (supports \`icon\` + \`text\`).
- \`<input>\` → \`Input\`, \`Radio\`, \`Checkbox\` based on type. Standard HTML attrs (placeholder, type, name, value, disabled) flat at root — NOT inside \`attr: {}\`.
- \`<img>\` → \`Img\` (or \`Picture\` containing \`Img\`; \`<picture>\` does NOT support \`src\`).
- \`<form>\` → \`Form\` (or \`tag: 'form'\`).
- \`<ul>\`/\`<ol>\` + \`<li>\` → \`children\` array + \`childExtends: 'ItemName'\`.
- CSS classes → flatten as CSS-in-props on the component (no className prop).
- CSS px values → design-system sequence tokens. **\`fontSize\` uses the typography sequence; \`padding\`/\`margin\`/\`gap\`/\`width\`/\`height\`/etc. use the spacing sequence; \`transition\` duration uses the timing sequence — same letters, DIFFERENT values per family.** Default mappings: spacing \`A\`≈16px, \`B\`≈26px, \`C\`≈42px (golden ratio); typography \`A\`≈16px, \`B\`≈20px, \`C\`≈25px (major-third). Sub-tokens (\`Z1\`, \`Z2\`, \`A1\`, \`A2\`, etc.) are minor increments within each family. NO custom-named spacing tokens.
- CSS colors → theme color tokens (\`primary\`, \`surface\`, \`gray.5\`, \`blue+20\`, \`white.7\`). NEVER hex/rgb/hsl.
- Durations → \`designSystem.timing\` tokens.
- Media queries → \`@tabletS\`, \`@mobileL\`, \`@screenS\`, \`@dark\`, \`@light\` (NEVER chain selectors — Rule 44).
- id/class attributes → not needed (PascalCase keys serve as identifiers; cases.js handles conditional classes).
- inline styles → flatten as component properties (or \`style: {…}\` only for raw CSS escape hatches).
- \`<style>\` blocks → distribute to component-level CSS-in-props.
- \`<svg>\` icons → \`Icon\` component + \`designSystem/icons\` — NEVER \`tag: 'svg'\`, NEVER inline SVG markup, NEVER nest \`<path>\` (Rule 29).
- Hardcoded user-facing text → polyglot \`'{{ key | polyglot }}'\` template (Rule 48).
- jQuery / vanilla JS event listeners → flat \`onClick\`/\`onInput\`/\`onSubmit\` props on the element. NO \`addEventListener\`.
- Hardcoded data fetches → declarative \`fetch:\` prop via @symbo.ls/fetch (Rule 47).
- \`<head>\` \`<title>\`, \`<meta>\` → page/app-level \`metadata: {…}\` via @symbo.ls/helmet (Rule 49).
- **MANDATORY: ALL values MUST use design system tokens** — ZERO px values, ZERO hex colors, ZERO rgb/hsl, ZERO raw durations.
- NO direct DOM manipulation — all structure via DOMQL declarative syntax (Rule 30/32/40).

`
}

// get_cli_reference: CLI.md is above the safe cap, so it is served in the
// parts get_project_rules(section='CLI') serves. Mirrors server.py
// get_cli_reference: no part → part 1, part 0 is out of range.
function cliReference(part) {
  const n = part === undefined || part === null ? 1 : Number(part)
  return skillPartResponse('CLI', splitMarkdownParts(readSkill('CLI.md')), n, k => `get_cli_reference(part=${k})`)
}

function loadAgentInstructions(args = {}) {
  if (args.full === true || args.full === 'true') return rulesFullBundle()
  if (args.section && String(args.section).trim()) return rulesSectionResponse(args.section, args.part)
  return rulesCoreResponse(args.part === undefined || args.part === null ? 1 : Number(args.part))
}

// Ranked section search — a port of symbols_mcp/docs_search.py (keep the two
// in step; tests/test_search_docs.py runs both on the same queries). Every
// skill file is split at its headings; sections are scored with BM25 (a term
// in every file weighs little), identifier-like terms (camelCase,
// dotted.path, snake_case, $x) weigh 3x and must be present (else x0.25), a
// term in the heading path counts again, the score is multiplied by the
// square of the weighted share of the query the section covers, and the
// whole query as a phrase is a bonus. At most two sections per file.
const DOCS_HEADING = /^(#{1,4})\s+(.*\S)\s*$/
const DOCS_FENCE = /^\s*(```|~~~)/
const DOCS_WORD = /[a-z0-9_$]+/g
const DOCS_STOP = new Set(`a an the and or of to in on at by for with from into as is are be been was were it its
this that these those how what when where which who why do does did can could should
would will i me my we our you your use using used get set via vs not no yes about`.split(/\s+/))
const DOCS_W = { identifier: 3, word: 1, part: 0.6, heading: 1.5, missing: 0.25, phrase: 1.5, perFile: 2, k1: 1.2, b: 0.75 }

const docsIsIdentifier = (token) => /[a-z][A-Z]/.test(token) || /\w[._$]\w/.test(token) || token.startsWith('$')

function docsParseQuery (query) {
  const terms = []
  const seen = new Set()
  for (const raw of String(query || '').split(/[\s,;]+/)) {
    let token = raw.replace(/^[`'"()[\]{}<>?!:;,]+|[`'"()[\]{}<>?!:;,]+$/g, '')
    token = token.replace(/(\(\)|=.*)$/, '')
    if (!token) continue
    const lower = token.toLowerCase()
    if (seen.has(lower)) continue
    if (docsIsIdentifier(token)) {
      const parts = lower.split(/[._$]+/).filter(p => p.length > 1 && p !== lower)
      terms.push({ text: lower, weight: DOCS_W.identifier, identifier: true, parts })
    } else {
      if (DOCS_STOP.has(lower) || lower.length < 2) continue
      terms.push({ text: lower, weight: DOCS_W.word, identifier: false, parts: [] })
    }
    seen.add(lower)
  }
  return terms
}

function docsSection (file, heading, line, lines) {
  const text = lines.join('\n').toLowerCase()
  return { file, heading, line, lines, text, headingText: heading.toLowerCase(), length: Math.max(1, (text.match(DOCS_WORD) || []).length) }
}

function docsSplitSections (name, content) {
  const sections = []
  let pathParts = []
  let current = []
  let start = 1
  let heading = name
  let inFence = false
  const lines = content.split('\n')
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]
    if (DOCS_FENCE.test(line)) inFence = !inFence
    const m = inFence ? null : DOCS_HEADING.exec(line)
    if (m) {
      if (current.some(l => l.trim())) sections.push(docsSection(name, heading, start, current))
      const level = m[1].length
      const title = m[2].trim()
      const pad = Math.max(0, level - 1 - pathParts.length)
      pathParts = pathParts.slice(0, level - 1).concat(new Array(pad).fill(''), [title])
      heading = pathParts.filter(Boolean).join(' > ')
      current = [line]
      start = i + 1
    } else {
      current.push(line)
    }
  }
  if (current.some(l => l.trim())) sections.push(docsSection(name, heading, start, current))
  return sections
}

const docsEscape = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
function docsCount (term, identifier, text) {
  if (identifier) return text.split(term).length - 1
  return (text.match(new RegExp('(?<![a-z0-9_])' + docsEscape(term), 'g')) || []).length
}

let docsIndexCache = null
function docsIndex () {
  const files = fs.readdirSync(SKILLS_DIR).filter(f => f.endsWith('.md')).sort()
  const signature = files.map(f => { const st = fs.statSync(path.join(SKILLS_DIR, f)); return `${f}:${st.mtimeMs}:${st.size}` }).join('|')
  if (docsIndexCache && docsIndexCache.signature === signature) return docsIndexCache
  const sections = []
  for (const f of files) sections.push(...docsSplitSections(f, fs.readFileSync(path.join(SKILLS_DIR, f), 'utf8')))
  const avg = sections.length ? sections.reduce((a, s) => a + s.length, 0) / sections.length : 1
  docsIndexCache = { signature, sections, avg }
  return docsIndexCache
}

function docsSnippet (section, terms, size = 22) {
  const lines = section.lines
  let best = 0
  let bestHits = -1
  for (let i = 0; i < lines.length; i++) {
    const low = lines[i].toLowerCase()
    const hits = terms.reduce((a, t) => a + (docsCount(t.text, t.identifier, low) ? t.weight : 0), 0)
    if (hits > bestHits) { best = i; bestHits = hits }
  }
  const start = Math.max(0, best - 3)
  let window = lines.slice(start, start + size)
  if (start > 0) window = [lines[0], '…'].concat(window)
  return window.join('\n').replace(/^\n+|\n+$/g, '')
}

function searchDocsRanked (query, maxResults = 3) {
  const { sections, avg } = docsIndex()
  const terms = docsParseQuery(query)
  if (!terms.length) return []
  const n = sections.length
  const df = new Map()
  const counts = sections.map(s => {
    const c = new Map()
    for (const t of terms) {
      const k = docsCount(t.text, t.identifier, s.text)
      if (k) c.set(t.text, k)
      for (const p of t.parts) {
        const pk = docsCount(p, false, s.text)
        if (pk) c.set('part:' + p, pk)
      }
    }
    for (const key of c.keys()) df.set(key, (df.get(key) || 0) + 1)
    return c
  })
  const idf = (key) => { const d = df.get(key) || 0; return Math.log(1 + (n - d + 0.5) / (d + 0.5)) }
  const hasIdentifiers = terms.some(t => t.identifier)
  const phrase = terms.length > 1 ? terms.map(t => t.text).join(' ') : null
  const total = terms.reduce((a, t) => a + t.weight * idf(t.text), 0) || 1
  const scored = []
  sections.forEach((s, idx) => {
    const c = counts[idx]
    if (!c.size) return
    const norm = DOCS_W.k1 * (1 - DOCS_W.b + DOCS_W.b * s.length / avg)
    let score = 0
    let covered = 0
    let missingIdentifier = false
    for (const t of terms) {
      const tf = c.get(t.text) || 0
      const weight = t.weight * idf(t.text)
      if (tf) {
        score += weight * tf * (DOCS_W.k1 + 1) / (tf + norm)
        covered += weight
        if (s.headingText.includes(t.text)) score += weight * DOCS_W.heading
        continue
      }
      if (t.parts.length && t.parts.every(p => c.get('part:' + p))) {
        const partTf = Math.min(...t.parts.map(p => c.get('part:' + p)))
        score += DOCS_W.part * weight * partTf * (DOCS_W.k1 + 1) / (partTf + norm)
        covered += DOCS_W.part * weight
        continue
      }
      if (t.identifier) missingIdentifier = true
    }
    if (score <= 0) return
    score *= (covered / total) ** 2
    if (missingIdentifier && hasIdentifiers) score *= DOCS_W.missing
    if (phrase && s.text.includes(phrase)) score *= DOCS_W.phrase
    scored.push([score, s])
  })
  scored.sort((a, b) => (b[0] - a[0]) || (a[1].file < b[1].file ? -1 : a[1].file > b[1].file ? 1 : 0) || (a[1].line - b[1].line))
  const limit = Math.max(1, Math.min(parseInt(maxResults, 10) || 3, 5))
  const out = []
  const perFile = new Map()
  for (const [score, s] of scored) {
    if ((perFile.get(s.file) || 0) >= DOCS_W.perFile) continue
    perFile.set(s.file, (perFile.get(s.file) || 0) + 1)
    out.push({ file: s.file, section: s.heading, line: s.line, score: Math.round(score * 1000) / 1000, snippet: docsSnippet(s, terms) })
    if (out.length >= limit) break
  }
  return out
}

function searchDocs (query, maxResults = 3) {
  const results = searchDocsRanked(query, maxResults)
  return results.length ? JSON.stringify(results, null, 2) : `No results found for '${query}'. Try a different search term.`
}

// ---------------------------------------------------------------------------
// Helpers — API
// ---------------------------------------------------------------------------

const AUTH_HELP = SETUP_STEPS

// A request with the server's own credential. A failure answers with the
// API's own `error` / `message` only, each with any credential removed; a
// non-JSON answer becomes `HTTP <status>`, its body never passed on.
function apiRequest(method, urlPath, { cred, body } = {}) {
  return new Promise((resolve, reject) => {
    const url = new URL(API_BASE + urlPath)
    const isHttps = url.protocol === 'https:'
    const options = {
      hostname: url.hostname,
      port: url.port || (isHttps ? 443 : 80),
      path: url.pathname + url.search,
      method,
      headers: { 'Content-Type': 'application/json' }
    }
    if (cred) options.headers['Authorization'] = `${cred.kind === 'api_key' ? 'ApiKey' : 'Bearer'} ${cred.value}`

    const payload = body ? JSON.stringify(body) : null
    if (payload) options.headers['Content-Length'] = Buffer.byteLength(payload)

    const req = (isHttps ? https : http).request(options, res => {
      let data = ''
      res.on('data', chunk => { data += chunk })
      res.on('end', () => {
        let parsed
        try { parsed = JSON.parse(data) } catch { return resolve({ success: false, error: `HTTP ${res.statusCode}` }) }
        if (parsed && typeof parsed === 'object' && !parsed.success) {
          const secrets = cred ? [...knownSecrets(), cred.value] : knownSecrets()
          for (const field of ['error', 'message']) {
            if (typeof parsed[field] === 'string') parsed[field] = redact(parsed[field], { shapes: true, secrets })
          }
        }
        resolve(parsed)
      })
    })
    req.on('error', err => reject(err))
    req.setTimeout(30000, () => { req.destroy(); reject(new Error('Request timeout')) })
    if (payload) req.write(payload)
    req.end()
  })
}

// { cred } or { error: the answer to give }. Project tools take no credential
// argument: the server uses its own.
function projectCredential () {
  const cred = resolveCredential()
  return cred ? { cred } : { error: `Authentication required.\n\n${AUTH_HELP}` }
}

// A bare key the API finds under more than one owner answers 409
// `ambiguous_key` with the owner/key pairs the caller may address. Say so and
// list them — the assistant names one (`owner/key`) and calls again. The API
// never picks one, and neither does this server.
function ambiguousKeyMessage(project, result) {
  if (!result || result.error !== 'ambiguous_key') return null
  const names = (Array.isArray(result.candidates) ? result.candidates : [])
    .filter(c => c && c.owner && c.key)
    .map(c => `${c.owner}/${c.key}`)
  return names.length
    ? `Project key '${project}' names more than one project: ${names.join(', ')}. Pass the owner too, e.g. '${names[0]}'.`
    : `Project key '${project}' names more than one project. Pass it as 'owner/key'.`
}

// Every tool argument that goes into an API URL path is ONE path part:
// letters, digits, '-', '_' and '.', never '..'. It is checked, then encoded,
// so no value can add a segment, a query or a fragment to the route.
const PATH_PART = /^[A-Za-z0-9_.-]+$/

class BadPathPart extends Error {}

function pathPart (value, what) {
  if (typeof value !== 'string' || !PATH_PART.test(value) || value === '.' || value.includes('..')) {
    throw new BadPathPart(`Invalid ${what}: use letters, digits, '-', '_' and '.' only (no '..', '/', '?', '#' or '%').`)
  }
  return encodeURIComponent(value)
}

// A project `key`, `owner/key` or id as encoded path parts.
function projectPath (project) {
  const parts = typeof project === 'string' ? project.split('/') : [project]
  if (parts.length > 2) throw new BadPathPart('Invalid project: use `key`, `owner/key` or a project id.')
  return parts.map(part => pathPart(part, 'project')).join('/')
}

async function resolveProjectId(project, cred) {
  if (!project) return { id: '', error: 'Project identifier is required.' }
  const isKey = project.startsWith('pr_') || !/^[0-9a-f]+$/.test(project)
  if (isKey) {
    const result = await apiRequest('GET', `/core/projects/key/${projectPath(project)}`, { cred })
    if (result.success) return { id: result.data?._id || '', error: null }
    const ambiguous = ambiguousKeyMessage(project, result)
    if (ambiguous) return { id: '', error: ambiguous }
    return { id: '', error: `Project '${project}' not found: ${result.error || 'unknown error'}` }
  }
  return { id: project, error: null }
}

// ---------------------------------------------------------------------------
// Helpers — JS-to-JSON conversion (mirrors frank pipeline)
// ---------------------------------------------------------------------------

const DATA_KEYS = ['components', 'pages', 'snippets', 'functions', 'methods',
  'designSystem', 'state', 'dependencies', 'files', 'config']
const CODE_SECTIONS = new Set(['components', 'pages', 'functions', 'methods', 'snippets'])

function findObjectEnd(code, start) {
  if (start >= code.length) return -1
  let i = start
  while (i < code.length && ' \t\n\r'.includes(code[i])) i++
  if (i >= code.length || !'{['.includes(code[i])) return -1
  const opener = code[i]
  const closer = opener === '{' ? '}' : ']'
  let depth = 1
  i++
  let inString = null, inTemplate = false, escaped = false
  while (i < code.length && depth > 0) {
    const ch = code[i]
    if (escaped) { escaped = false; i++; continue }
    if (ch === '\\') { escaped = true; i++; continue }
    if (inString) { if (ch === inString) inString = null; i++; continue }
    if (inTemplate) { if (ch === '`') inTemplate = false; i++; continue }
    if (ch === "'" || ch === '"') inString = ch
    else if (ch === '`') inTemplate = true
    else if (ch === opener) depth++
    else if (ch === closer) depth--
    i++
  }
  return depth === 0 ? i : -1
}

function parseJsToJson(sourceCode) {
  const result = {}
  const code = sourceCode.replace(/^\s*import\s+.*$/gm, '')
  const stripped = code.trim()
  if (stripped.startsWith('{')) {
    try { return JSON.parse(stripped) } catch {}
  }
  const exportRe = /export\s+const\s+(\w+)\s*=\s*/g
  let m
  const matches = []
  while ((m = exportRe.exec(code)) !== null) matches.push(m)
  for (const match of matches) {
    const name = match[1]
    const start = match.index + match[0].length
    const end = findObjectEnd(code, start)
    if (end === -1) continue
    result[name] = code.slice(start, end).trim()
  }
  if (!matches.length) {
    const defMatch = /export\s+default\s+/.exec(code)
    if (defMatch) {
      const start = defMatch.index + defMatch[0].length
      const end = findObjectEnd(code, start)
      if (end !== -1) result['__default__'] = code.slice(start, end).trim()
    }
  }
  return result
}

function jsObjToJson(rawJs) {
  let s = rawJs.trim()
  // Stringify function values
  s = stringifyFunctionsInJs(s)
  // Normalize quotes
  s = normalizeQuotes(s)
  // Quote unquoted keys
  s = s.replace(/(?<=[\{,\n])\s*([a-zA-Z_$][\w$]*)\s*:/g, ' "$1":')
  s = s.replace(/(?<=[\{,\n])\s*(@[\w$]+)\s*:/g, ' "$1":')
  // Remove trailing commas
  s = s.replace(/,\s*([}\]])/g, '$1')
  try { return JSON.parse(s) } catch { return s }
}

function stringifyFunctionsInJs(code) {
  const result = []
  let i = 0
  while (i < code.length) {
    const rest = code.slice(i)
    const arrowMatch = rest.match(/^(\([^)]*\)\s*=>|\w+\s*=>)\s*/)
    const funcMatch = rest.match(/^function\s*\w*\s*\(/)
    if (arrowMatch && isValuePosition(code, i)) {
      const fnEnd = findFunctionEnd(code, i, true)
      if (fnEnd > i) {
        result.push(JSON.stringify(code.slice(i, fnEnd).trim()))
        i = fnEnd; continue
      }
    }
    if (funcMatch && isValuePosition(code, i)) {
      const fnEnd = findFunctionEnd(code, i, false)
      if (fnEnd > i) {
        result.push(JSON.stringify(code.slice(i, fnEnd).trim()))
        i = fnEnd; continue
      }
    }
    result.push(code[i]); i++
  }
  return result.join('')
}

function isValuePosition(code, pos) {
  let j = pos - 1
  while (j >= 0 && ' \t\n\r'.includes(code[j])) j--
  return j >= 0 && ':=,['.includes(code[j])
}

function findFunctionEnd(code, start, isArrow) {
  let i = start
  if (isArrow) {
    const arrowPos = code.indexOf('=>', i)
    if (arrowPos === -1) return -1
    i = arrowPos + 2
    while (i < code.length && ' \t\n\r'.includes(code[i])) i++
    if (i < code.length && code[i] === '{') return findObjectEnd(code, i)
    let depth = 0
    while (i < code.length) {
      const ch = code[i]
      if ('({['.includes(ch)) depth++
      else if (')}]'.includes(ch)) { if (depth === 0) return i; depth-- }
      else if (ch === ',' && depth === 0) return i
      i++
    }
    return i
  } else {
    const brace = code.indexOf('{', i)
    if (brace === -1) return -1
    return findObjectEnd(code, brace)
  }
}

function normalizeQuotes(s) {
  const result = []
  let i = 0
  while (i < s.length) {
    if (s[i] === "'") {
      let j = i + 1
      while (j < s.length) {
        if (s[j] === '\\' && j + 1 < s.length) { j += 2; continue }
        if (s[j] === "'") break
        j++
      }
      const inner = s.slice(i + 1, j).replace(/"/g, '\\"')
      result.push(`"${inner}"`); i = j + 1
    } else if (s[i] === '"') {
      let j = i + 1
      while (j < s.length) {
        if (s[j] === '\\' && j + 1 < s.length) { j += 2; continue }
        if (s[j] === '"') break
        j++
      }
      result.push(s.slice(i, j + 1)); i = j + 1
    } else {
      result.push(s[i]); i++
    }
  }
  return result.join('')
}

function encodeSchemaCode(codeStr) {
  return codeStr.replace(/\n/g, '/////n').replace(/`/g, '/////tilde')
}

function buildSchemaItem(section, key, value) {
  const codeStr = typeof value === 'string' ? value : JSON.stringify(value, null, 2)
  const item = {
    title: key, key, type: section,
    code: encodeSchemaCode(`export default ${codeStr}`)
  }
  if (section === 'components' || section === 'pages') {
    Object.assign(item, { settings: { gridOptions: {} }, props: {}, interactivity: [], dataTypes: [], error: null })
  }
  return item
}

function buildChangesAndSchema(data) {
  const changes = [], granular = [], orders = []
  for (const [sectionKey, sectionData] of Object.entries(data)) {
    if (!DATA_KEYS.includes(sectionKey)) continue
    if (typeof sectionData !== 'object' || sectionData === null || Array.isArray(sectionData)) {
      changes.push(['update', [sectionKey], sectionData])
      granular.push(['update', [sectionKey], sectionData])
      continue
    }
    const sectionItemKeys = []
    for (const [itemKey, itemValue] of Object.entries(sectionData)) {
      const itemPath = [sectionKey, itemKey]
      changes.push(['update', itemPath, itemValue])
      sectionItemKeys.push(itemKey)
      if (typeof itemValue === 'object' && itemValue !== null && !Array.isArray(itemValue)) {
        const itemKeys = []
        for (const [propKey, propValue] of Object.entries(itemValue)) {
          granular.push(['update', [...itemPath, propKey], propValue])
          itemKeys.push(propKey)
        }
        if (itemKeys.length) orders.push({ path: itemPath, keys: itemKeys })
      } else {
        granular.push(['update', itemPath, itemValue])
      }
      if (CODE_SECTIONS.has(sectionKey)) {
        const schemaItem = buildSchemaItem(sectionKey, itemKey, itemValue)
        const schemaPath = ['schema', sectionKey, itemKey]
        changes.push(['update', schemaPath, schemaItem])
        granular.push(['delete', [...schemaPath, 'code']])
        for (const [sk, sv] of Object.entries(schemaItem)) {
          granular.push(['update', [...schemaPath, sk], sv])
        }
      }
    }
    if (sectionItemKeys.length) orders.push({ path: [sectionKey], keys: sectionItemKeys })
  }
  return { changes, granular, orders }
}

// ---------------------------------------------------------------------------
// Audit helpers (deterministic rule checking — mirrors server.py)
// ---------------------------------------------------------------------------

const V2_PATTERNS = [
  [/\bextend\s*:/g, "v2 syntax: use 'extends' (plural) instead of 'extend'"],
  [/\bchildExtend\s*:/g, "v2 syntax: use 'childExtends' (plural) instead of 'childExtend'"],
  [/\bon\s*:\s*\{/g, "v2 syntax: flatten event handlers with onX prefix (e.g. onClick) instead of on: {} wrapper"],
  [/\bprops\s*:\s*\{(?!\s*\})/g, "v2 syntax: flatten props directly on the component instead of props: {} wrapper"],
]

// Where the audited file lives decides three checks (mirrors
// symbols_mcp/server.py `_inline_audit_path`): a functions/ file returns
// objects from functions by design, app.js / state.js / config.js and
// designSystem files export a default, and index.js / context.js / app.js are
// where imports belong. Without a `file_path` the code is a component, as before.
const FRANK_SLOT_DIRS = new Set(['components', 'snippets', 'pages', 'functions', 'methods', 'designSystem', 'files', 'assets'])
const IMPORT_FILES = new Set(['index.js', 'context.js', 'app.js', 'dependencies.js', 'sharedLibraries.js'])
const FIRST_EXPORT_NAME = /^[ \t]*export\s+(?:const|let|var|class|(?:async\s+)?function\*?)\s+([A-Za-z_$][\w$]*)/m

function auditTarget (code, filePath) {
  const m = FIRST_EXPORT_NAME.exec(code || '')
  const name = m ? m[1] : 'Inline'
  let rel = String(filePath || '').trim().replace(/\\/g, '/')
  const folder = rel.endsWith('/')
  if (rel.startsWith('/') || /^[A-Za-z]:\//.test(rel)) {
    const segments = rel.split('/').filter(Boolean)
    const at = segments.lastIndexOf('symbols', segments.length - 2)
    if (at !== -1) {
      rel = segments.slice(at + 1).join('/')
    } else {
      const slotAt = segments.slice(0, -1).map((s, i) => (FRANK_SLOT_DIRS.has(s) ? i : -1)).filter((i) => i !== -1).pop()
      rel = slotAt === undefined ? segments[segments.length - 1] : segments.slice(slotAt).join('/')
    }
  } else {
    rel = rel.replace(/^(\.\/)+/, '').replace(/^symbols\//, '')
  }
  rel = path.posix.normalize(rel || '.').replace(/\/+$/, '') || '.'
  if (!filePath || rel === '.' || rel === '..' || rel.startsWith('../') || rel.startsWith('/')) rel = `components/${name}.js`
  let parts = rel.split('/')
  if (folder || (parts.length === 1 && FRANK_SLOT_DIRS.has(parts[0]))) parts = [...parts, `${name}.js`]
  const last = parts[parts.length - 1]
  if (!/\.m?js$/.test(last)) parts[parts.length - 1] = last.replace(/\.[^.]*$/, '') + '.js'
  rel = parts.join('/')
  const slot = parts.length === 1 ? 'root' : (FRANK_SLOT_DIRS.has(parts[0]) ? parts[0] : 'orphan')
  return { rel, slot, base: parts[parts.length - 1] }
}

const RULE_CHECKS = [
  [/\bimport\s+.*\bfrom\s+['"]\.\//, "FORBIDDEN: No imports between project files — reference components by PascalCase key name", (t) => !IMPORT_FILES.has(t.base)],
  [/\bexport\s+default\s+\{/, "Components should use named exports (export const Name = {}), not default exports", (t) => t.slot === 'components' || t.slot === 'snippets'],
  [/\bfunction\s+\w+\s*\(.*\)\s*\{[\s\S]*?return\s*\{/, "Components must be plain objects, not functions that return objects", (t) => t.slot === 'components' || t.slot === 'snippets' || t.slot === 'pages'],
  [/\bextends\s*:\s*(?!['"])\w+/, "FORBIDDEN: extends must be a quoted string name (extends: 'Name'), not a variable reference — register in components/ and use string lookup (Rule 10)"],
  [/extends\s*:\s*['"]Flex['"]/, "Replace extends: 'Flex' with flow: 'x' or flow: 'y' — do NOT just remove it, the element needs flow to stay flex (Rule 26)"],
  [/extends\s*:\s*['"]Box['"]/, "Remove extends: 'Box' — every element is already a Box (Rule 26)"],
  [/extends\s*:\s*['"]Text['"]/, "Remove extends: 'Text' — any element with text: is already Text (Rule 26)"],
  [/\bchildExtends\s*:\s*\{/, "FORBIDDEN: childExtends must be a quoted string name, not an inline object — register as a named component (Rule 10)"],
  [/\bchildrenAs['"]?\s*:\s*(['"`])(?!(?:state|props)\1)[^'"`\n$]*\1/, "childrenAs takes 'state' (each child row becomes the child's state) or 'props' (the default); any other value acts as 'props' — 'element', an old form, does nothing (Rule 36, frank-audit FA814)"],
  [/(?:padding|margin|gap|width|height|fontSize|borderRadius|minWidth|maxWidth|minHeight|maxHeight|top|left|right|bottom|letterSpacing|lineHeight|borderWidth|outlineWidth)\s*:\s*['"]?\d+(?:\.\d+)?px/, "FORBIDDEN: No raw px values — use design system tokens (A, B, C, etc.) instead of hardcoded pixels (Rule 28)"],
  [/(?:color|background|backgroundColor|borderColor|fill|stroke)\s*:\s*['"]#[0-9a-fA-F]/, "Use design system color tokens (primary, secondary, white, gray.5) instead of hardcoded hex colors (Rule 27)"],
  [/(?:color|background|backgroundColor|borderColor|fill|stroke)\s*:\s*['"]rgb/, "Use design system color tokens instead of hardcoded rgb/rgba values (Rule 27)"],
  [/(?:color|background|backgroundColor|borderColor|fill|stroke)\s*:\s*['"]hsl/, "Use design system color tokens instead of hardcoded hsl/hsla values (Rule 27)"],
  [/<svg[\s>]/, "FORBIDDEN: Use the Icon component for SVG icons — store SVGs in designSystem/icons, never inline (Rule 29)"],
  [/tag\s*:\s*['"]svg['"]/, "FORBIDDEN: Never use tag: 'svg' — store SVGs in designSystem/icons and use Icon component (Rule 29)"],
  [/tag\s*:\s*['"]path['"]/, "FORBIDDEN: Never use tag: 'path' — store SVG paths in designSystem/icons and use Icon component (Rule 29)"],
  [/extends\s*:\s*['"]Svg['"]/, "Use Icon component for icons, not Svg — Svg is only for decorative/structural SVGs (Rule 29)"],
  [/\biconName\s*:/, "FORBIDDEN: Use icon: not iconName: — the prop is icon: 'name' matching a key in designSystem/icons (Rule 29)"],
  [/document\.createElement\b/, "FORBIDDEN: No direct DOM manipulation — use DOMQL declarative object syntax instead (Rule 30)"],
  [/\.querySelector\b/, "FORBIDDEN: No DOM queries — reference elements by key name in the DOMQL object tree (Rule 30)"],
  [/\.appendChild\b/, "FORBIDDEN: No direct DOM manipulation — nest children as object keys or use children array (Rule 30)"],
  [/\.removeChild\b/, "FORBIDDEN: No direct DOM manipulation — use if: (el, s) => condition to show/hide (Rule 30)"],
  [/\.insertBefore\b/, "FORBIDDEN: No direct DOM manipulation — use children array ordering (Rule 30)"],
  [/\.innerHTML\s*=/, "FORBIDDEN: No direct DOM manipulation — use text: or html: prop (Rule 30)"],
  [/\.classList\./, "FORBIDDEN: No direct class manipulation — use isX + '.isX' pattern (Rule 19/30)"],
  [/\.setAttribute\b/, "FORBIDDEN: No direct DOM manipulation — set attributes at root level in DOMQL (Rule 30)"],
  [/\.addEventListener\b/, "FORBIDDEN: No direct event binding — use onX props: onClick, onInput, etc.; document/window-level (foreign portals, outside-click, resize) → onDocumentClick / onWindowResize, owned by DOMQL (Rule 30 / FA503)"],
  [/\.style\.\w+\s*=/, "FORBIDDEN: No direct style manipulation — use DOMQL CSS-in-props (Rule 30)"],
  [/html\s*:\s*\(?.*\)?\s*=>\s*/, "FORBIDDEN: Never use html: as a function returning markup — use DOMQL children, nesting, text:, and if: instead (Rule 31)"],
  [/return\s*`<\w+/, "FORBIDDEN: Never return HTML template literals — use DOMQL declarative children and nesting (Rule 31)"],
  [/style\s*=\s*['"`]/, "FORBIDDEN: No inline style= strings in html — use DOMQL CSS-in-props (Rule 31)"],
  [/window\.innerWidth/, "FORBIDDEN: No window.innerWidth checks — use @mobileL, @tabletS responsive breakpoints (Rule 31)"],
  [/\.parentNode\b/, "FORBIDDEN: No DOM traversal — use state and reactive props instead of walking the DOM tree (Rule 32)"],
  [/\.childNodes\b/, "FORBIDDEN: No DOM traversal — use state-driven children with if: props (Rule 32)"],
  [/\.textContent\b/, "FORBIDDEN: No DOM property access — use state and text: prop (Rule 32)"],
  [/Array\.from\(\w+\.children\)/, "FORBIDDEN: No DOM child iteration — use state arrays with children/childExtends and if: filtering (Rule 32)"],
  [/\.style\.display\s*=/, "FORBIDDEN: No style.display toggling — use show:/hide: to toggle visibility or if: to remove from DOM (Rule 32)"],
  [/\.style\.cssText\s*=/, "FORBIDDEN: No direct cssText — use DOMQL CSS-in-props (Rule 32)"],
  [/\.dataset\./, "FORBIDDEN: No dataset manipulation — use state and attr: for data-* attributes (Rule 32)"],
  [/\.remove\(\)/, "FORBIDDEN: No DOM node removal — use if: (el, s) => condition to conditionally render (Rule 32)"],
  [/el\.node\.\w+\s*=/, "FORBIDDEN: No direct el.node property assignment — use DOMQL props (placeholder:, value:, text:, etc.). Reading el.node is fine (Rule 39), writing is not (Rule 32)"],
  [/document\.getElementById\b/, "FORBIDDEN: No document.getElementById — use el.lookdown('key') to find DOMQL elements (Rule 40)"],
  [/document\.querySelectorAll\b/, "FORBIDDEN: No document.querySelectorAll — use el.lookdownAll('key') to find DOMQL elements (Rule 40)"],
  [/el\.parent\.state\b/, "FORBIDDEN: Never use el.parent.state — with childrenAs: 'state', use s.field directly (Rule 36)"],
  [/el\.context\.designSystem\b/, "FORBIDDEN: Never read designSystem from el.context in props — use token strings directly (Rule 38)"],
  [/^const\s+\w+\s*=\s*(?:\(|function)/m, "FORBIDDEN: No module-level helper functions — move to functions/ and call via el.call('fnName') (Rule 33)"],
  [/^let\s+\w+\s*=/m, "FORBIDDEN: No module-level variables — use el.scope for local state, functions/ for helpers (Rule 33)"],
  [/^var\s+\w+\s*=/m, "FORBIDDEN: No module-level variables — use el.scope for local state, functions/ for helpers (Rule 33)"],
]

function auditCode(code, filePath) {
  const violations = []
  const warnings = []
  const file = auditTarget(code, filePath)

  for (const [pattern, message] of V2_PATTERNS) {
    const re = new RegExp(pattern.source, pattern.flags)
    let m
    while ((m = re.exec(code)) !== null) {
      const line = code.slice(0, m.index).split('\n').length
      violations.push({ line, severity: 'error', message })
    }
  }

  for (const [pattern, message, applies] of RULE_CHECKS) {
    if (applies && !applies(file)) continue
    const re = new RegExp(pattern.source, pattern.flags || 'g')
    let m
    while ((m = re.exec(code)) !== null) {
      const line = code.slice(0, m.index).split('\n').length
      const level = message.includes('FORBIDDEN') ? 'error' : 'warning'
      const target = level === 'error' ? violations : warnings
      target.push({ line, severity: level, message })
    }
  }

  // Shape checks (Rules 19, 65, 66, 68) — the same module the Python server runs.
  for (const f of structuralChecks(code)) {
    warnings.push({ line: f.line, severity: 'warning', message: f.message })
  }

  const totalIssues = violations.length + warnings.length
  const score = Math.max(1, 10 - totalIssues)

  return {
    passed: violations.length === 0,
    score,
    violations,
    warnings,
    file: file.rel,
    summary: `${violations.length} errors, ${warnings.length} warnings — compliance score: ${score}/10`
  }
}

// ---------------------------------------------------------------------------
// Tool definitions
// ---------------------------------------------------------------------------

const TOOLS = [
  {
    name: 'get_project_rules',
    description: 'ALWAYS call this first before any generate_* tool. The CORE of the mandatory Symbols.app rules comes in 2 parts; read both before you write code. No arguments → part 1 (the list of every STRICT rule, the reuse directive, the frankability checklist, the RULES preamble and the first STRICT rules in full); part=2 → part 2 (the remaining STRICT rules, binding too, then every rule heading, the SECTION INDEX and the NEXT STEP table). Every answer is at most 45,000 UTF-8 bytes, head and continuation lines included (Claude Code saves a longer answer to a file and it never reaches the model), and an answer with a next part ends with the exact call for it. Then fetch sections one call per part: section="SYNTAX", "COMPONENTS", "FRANKABILITY", "RULES" + part=N (16 sections; unknown names error with the valid list). full=true → legacy one-shot of all 16 sections, capless clients only. Violations cause silent failures — black page, nothing renders.',
    inputSchema: {
      type: 'object',
      properties: {
        section: { type: 'string', description: 'Section name (e.g. SYNTAX, COMPONENTS, FRANKABILITY, RULES). Empty → the core (part 1 of 2; part=2 for part 2). Several one-part sections may be comma-separated if they fit the cap together.' },
        part: { type: 'number', description: 'Part number. No section: the core part, 1 or 2. With a section: the part of a section larger than the cap (the SECTION INDEX in core part 2 gives each part count). Default 1.', default: 1 },
        full: { type: 'boolean', description: 'Legacy one-shot concatenation of all 16 sections (several hundred thousand bytes). Only for clients with no tool-output cap.', default: false }
      }
    }
  },
  {
    name: 'search_symbols_docs',
    description: 'Search the Symbols documentation knowledge base for relevant information including CLI commands, SDK services, syntax, components, and more. Ranked by section: option names (camelCase, dotted.paths, snake_case) weigh most and must be present, headings count again; at most two sections per file. Each result: file, section, line, score, snippet.',
    inputSchema: {
      type: 'object',
      properties: {
        query: { type: 'string', description: 'Natural language search query about Symbols/DOMQL/CLI/SDK' },
        max_results: { type: 'number', description: 'Maximum number of results (1-5)', default: 3 }
      },
      required: ['query']
    }
  },
  {
    name: 'get_cli_reference',
    description: 'Returns the complete Symbols CLI (@symbo.ls/cli) command reference — all smbls commands, options, and workflows — in parts. The whole reference is larger than one answer a client passes to the model inline (Claude Code saves an answer over 50,000 chars or 25,000 tokens to a file), so each answer is one part of at most 45,000 UTF-8 bytes, head and continuation lines included, cut at ## headings (### and #### inside a larger block), never inside a code block. No arguments → part 1; every part except the last ends with the call for the next one: get_cli_reference(part=2), and so on.',
    inputSchema: {
      type: 'object',
      properties: {
        part: { type: 'number', description: 'The part to return, from 1. Default 1. Every part except the last names the next call. A part out of range returns an error that names the valid range.', default: 1 }
      }
    }
  },
  {
    name: 'get_sdk_reference',
    description: 'Returns the complete Symbols SDK (@symbo.ls/sdk) API reference — all services, methods, and usage examples — in parts. The whole reference is larger than one answer a client passes to the model inline (Claude Code saves an answer over 50,000 chars or 25,000 tokens to a file), so each answer is one part of at most 45,000 UTF-8 bytes, head and continuation lines included, cut at ## headings (### and #### inside a larger block), never inside a code block. No arguments → part 1; every part except the last ends with the call for the next one: get_sdk_reference(part=2), and so on.',
    inputSchema: {
      type: 'object',
      properties: {
        part: { type: 'number', description: 'The part to return, from 1. Default 1. Every part except the last names the next call. A part out of range returns an error that names the valid range.', default: 1 }
      }
    }
  },
  {
    name: 'generate_component',
    description: 'Generate a Symbols.app DOMQL v3 component from a description. Returns the task frame and a Context section that names the get_project_rules calls for the rules, syntax, cookbook and default library, in two groups: "Before you write code" (every call for the 2 core parts, SYNTAX, COMPONENTS and FRANKABILITY) and "When the task needs it" (one line per other skill: its parts and bytes, what it holds, its first call). Inlined, that context is far above what a client passes to the model inline. Skip a call that you already made in this session. full=true inlines the whole context (capless clients only).',
    inputSchema: {
      type: 'object',
      properties: {
        description: { type: 'string', description: 'What the component should do and look like' },
        component_name: { type: 'string', description: 'PascalCase name for the component', default: 'MyComponent' },
        full: { type: 'boolean', description: 'Inline the whole context in this one answer instead of the calls. Only for a client with no tool-output cap.', default: false }
      },
      required: ['description']
    }
  },
  {
    name: 'generate_page',
    description: 'Generate a Symbols.app page with routing integration. Returns the task frame and a Context section that names the get_project_rules calls for the rules, project structure, patterns and snippets, in two groups: "Before you write code" (every call for the 2 core parts, SYNTAX, COMPONENTS and FRANKABILITY) and "When the task needs it" (one line per other skill). Skip a call that you already made in this session. full=true inlines the whole context (capless clients only).',
    inputSchema: {
      type: 'object',
      properties: {
        description: { type: 'string', description: 'What the page should contain and do' },
        page_name: { type: 'string', description: 'camelCase name for the page', default: 'home' },
        full: { type: 'boolean', description: 'Inline the whole context in this one answer instead of the calls. Only for a client with no tool-output cap.', default: false }
      },
      required: ['description']
    }
  },
  {
    name: 'convert_react',
    description: 'Convert React/JSX code to Symbols.app DOMQL v3. Returns the conversion frame and a Context section that names the get_project_rules calls for the migration guide, syntax and rules, in two groups: "Before you write code" (every call for the 2 core parts, SYNTAX, COMPONENTS, FRANKABILITY and MIGRATION) and "When the task needs it" (one line per other skill). Skip a call that you already made in this session. full=true inlines the whole context (capless clients only).',
    inputSchema: {
      type: 'object',
      properties: {
        source_code: { type: 'string', description: 'The React/JSX source code to convert' },
        full: { type: 'boolean', description: 'Inline the whole context in this one answer instead of the calls. Only for a client with no tool-output cap.', default: false }
      },
      required: ['source_code']
    }
  },
  {
    name: 'convert_html',
    description: 'Convert raw HTML/CSS to Symbols.app DOMQL v3 components. Returns the conversion frame and a Context section that names the get_project_rules calls for the syntax, components and design system, in two groups: "Before you write code" (every call for the 2 core parts, SYNTAX, COMPONENTS and FRANKABILITY) and "When the task needs it" (one line per other skill). Skip a call that you already made in this session. full=true inlines the whole context (capless clients only).',
    inputSchema: {
      type: 'object',
      properties: {
        source_code: { type: 'string', description: 'The HTML/CSS source code to convert' },
        full: { type: 'boolean', description: 'Inline the whole context in this one answer instead of the calls. Only for a client with no tool-output cap.', default: false }
      },
      required: ['source_code']
    }
  },
  {
    name: 'detect_environment',
    description: 'Detect project type (local, CDN, JSON runtime, or remote server) based on project indicators. The answer names the get_project_rules calls for the reference skills of that environment (PROJECT_STRUCTURE and SHARED_LIBRARIES for a local project, RUNNING_APPS otherwise), one line each; it inlines none.',
    inputSchema: {
      type: 'object',
      properties: {
        has_symbols_json: { type: 'boolean', default: false },
        has_symbols_dir: { type: 'boolean', default: false },
        has_package_json: { type: 'boolean', default: false },
        has_cdn_import: { type: 'boolean', default: false },
        has_iife_script: { type: 'boolean', default: false },
        has_json_data: { type: 'boolean', default: false },
        has_mermaid_config: { type: 'boolean', default: false },
        file_list: { type: 'string', description: 'Comma-separated list of key files', default: '' }
      }
    }
  },
  {
    name: 'audit_component',
    description: 'Audit a Symbols/DOMQL file (component, page, function, …) for v3 compliance — checks for v2 syntax, raw px values, hardcoded colors, direct DOM manipulation, and more. Pass file_path so the checks that depend on the file\'s folder apply where it really lives; without it the code is audited as a component. Also warns on four STRICT shape rules: one condition repeated across 3+ CSS props (Rule 19 — use isX + \'.isX\'), an interactive element with \':hover\' but no \':active\' (Rule 65), a state-driven `if:` on an element in flow beside siblings (Rule 66 — keep it mounted, toggle visibility), a built-in Button call site overriding padding / height (Rule 68). Returns violations, warnings, and a score. By default it returns only the findings. Pass include_playbook=true when you do not already have the AUDIT.md playbook: the answer then also names the get_project_rules calls that fetch it (every part, in order). It does not inline it.',
    inputSchema: {
      type: 'object',
      properties: {
        component_code: { type: 'string', description: 'The JavaScript code to audit' },
        file_path: { type: 'string', description: "Where the file lives, relative to the project's symbols folder: 'functions/listQuerySet.js', 'components/SiteCover.js', 'pages/main.js', 'app.js'. A folder ('functions/') names the kind. Empty → a component.", default: '' },
        include_playbook: { type: 'boolean', description: 'Append the get_project_rules calls for the audit playbook (AUDIT.md, every part, in order) to the response; the playbook itself is not inlined. Default false.', default: false }
      },
      required: ['component_code']
    }
  },
  {
    name: 'convert_to_json',
    description: 'Convert DOMQL v3 JavaScript source code to platform JSON format. Parses export statements, stringifies functions, outputs JSON ready for save_to_project.',
    inputSchema: {
      type: 'object',
      properties: {
        source_code: { type: 'string', description: 'JavaScript source code with export const/default statements' },
        section: { type: 'string', description: 'Target section: components, pages, functions, snippets, designSystem, state', default: 'components' }
      },
      required: ['source_code']
    }
  },
  {
    name: 'login',
    description: 'Show which Symbols account this server uses, or how to connect one. Takes no arguments and never asks for a password, token or key: the server reads its credential outside the chat (SYMBOLS_TOKEN / SYMBOLS_API_KEY in its env, or the Symbols CLI sign-in from `smbls login`).',
    inputSchema: { type: 'object', properties: {} }
  },
  {
    name: 'list_projects',
    description: 'List the user\'s Symbols projects (names, keys, IDs) to choose from. Uses this server\'s Symbols credential (see `login`).',
    inputSchema: { type: 'object', properties: {} }
  },
  {
    name: 'create_project',
    description: 'Create a new Symbols project on the platform.',
    inputSchema: {
      type: 'object',
      properties: {
        name: { type: 'string', description: 'Project display name' },
        key: { type: 'string', description: 'Project key (pr_xxxx format). Auto-generated if empty' },
        visibility: { type: 'string', description: 'private, public, or password-protected', default: 'private' }
      },
      required: ['name']
    }
  },
  {
    name: 'get_project',
    description: 'Get a project\'s current data (components, pages, design system, state).',
    inputSchema: {
      type: 'object',
      properties: {
        project: { type: 'string', description: 'Project key (pr_xxxx) or project ID' },
        branch: { type: 'string', description: 'Branch to read from', default: 'main' }
      },
      required: ['project']
    }
  },
  {
    name: 'save_to_project',
    description: 'Save components/pages/data to a Symbols project. Creates a new version with change tuples, granular changes, orders, and auto-generated schema entries (mirrors CLI push pipeline).',
    inputSchema: {
      type: 'object',
      properties: {
        project: { type: 'string', description: 'Project key (pr_xxxx) or project ID' },
        changes: { type: 'string', description: 'JSON string with project data: { components: {...}, pages: {...}, designSystem: {...}, state: {...}, functions: {...} }' },
        message: { type: 'string', description: 'Version commit message' },
        branch: { type: 'string', description: 'Branch to save to', default: 'main' }
      },
      required: ['project', 'changes']
    }
  },
  {
    name: 'publish',
    description: 'Publish a version of a Symbols project. Makes the specified version (or latest) the published/live version.',
    inputSchema: {
      type: 'object',
      properties: {
        project: { type: 'string', description: 'Project key (pr_xxxx) or project ID' },
        version: { type: 'string', description: 'Version string or ID. Empty for latest' },
        branch: { type: 'string', description: 'Branch to publish from', default: 'main' }
      },
      required: ['project']
    }
  },
  {
    name: 'push',
    description: 'Deploy a Symbols project to an environment (production, staging, dev).',
    inputSchema: {
      type: 'object',
      properties: {
        project: { type: 'string', description: 'Project key (pr_xxxx) or project ID' },
        environment: { type: 'string', description: 'Target environment key', default: 'production' },
        mode: { type: 'string', description: 'Deploy mode: latest, published, version, or branch', default: 'published' },
        version: { type: 'string', description: 'Version string when mode is "version"' },
        branch: { type: 'string', description: 'Branch when mode is "latest" or "branch"', default: 'main' }
      },
      required: ['project']
    }
  }
]

// ---------------------------------------------------------------------------
// Tool handlers
// ---------------------------------------------------------------------------

async function handleTool(name, args) {
  // Documentation tools (sync)
  if (name === 'get_project_rules') return loadAgentInstructions(args || {})
  if (name === 'search_symbols_docs') return searchDocs(args.query, args.max_results || 3)
  if (name === 'get_cli_reference') return cliReference((args || {}).part)
  if (name === 'get_sdk_reference') return sdkReference((args || {}).part)

  // Helper to read and concatenate multiple skill files
  function readSkills(...filenames) {
    return filenames.map(f => readSkill(f)).filter(c => !c.startsWith('Skill ')).join('\n\n---\n\n')
  }

  // generate_* / convert_*: the task frame (server.py's bytes), then the
  // Context section — the calls before code, one line per other skill
  // (full=true: the context inlined in one answer).
  const withContext = (frame, title, before, skills) => (args.full === true || args.full === 'true')
    ? frame + `## Context — ${title}\n\n` + readSkills(...skills)
    : frame + contextSection(title, before, skills)
  // server.py's defaults: a missing argument gets the default, an empty one stays empty
  const arg = (v, d) => (v === undefined || v === null ? d : String(v))

  if (name === 'generate_component') {
    const frame = generateComponentFrame(arg(args.description, ''), arg(args.component_name, 'MyComponent'))
    return withContext(frame, 'Rules, Syntax & Examples', BEFORE_CODE_SKILLS, GENERATE_COMPONENT_SKILLS)
  }

  if (name === 'generate_page') {
    const frame = generatePageFrame(arg(args.description, ''), arg(args.page_name, 'home'))
    return withContext(frame, 'Rules, Structure, Patterns & Snippets', BEFORE_CODE_SKILLS, GENERATE_PAGE_SKILLS)
  }

  if (name === 'convert_react') {
    return withContext(convertReactFrame(arg(args.source_code, '')), 'Migration Guide, Syntax & Rules', CONVERT_REACT_BEFORE_CODE, CONVERT_REACT_SKILLS)
  }

  if (name === 'convert_html') {
    return withContext(convertHtmlFrame(arg(args.source_code, '')), 'Syntax, Components & Design System', BEFORE_CODE_SKILLS, CONVERT_HTML_SKILLS)
  }

  // detect_environment
  if (name === 'detect_environment') {
    let envType = 'unknown', confidence = 'low'
    if (args.has_mermaid_config) { envType = 'remote_server'; confidence = 'high' }
    else if (args.has_json_data) { envType = 'json_runtime'; confidence = 'high' }
    else if (args.has_symbols_json && args.has_symbols_dir) { envType = 'local_project'; confidence = 'high' }
    else if (args.has_symbols_dir || (args.has_package_json && args.has_symbols_json)) { envType = 'local_project'; confidence = 'medium' }
    else if (args.has_cdn_import || args.has_iife_script) { envType = 'cdn'; confidence = 'high' }
    else if (args.has_package_json) { envType = 'local_project'; confidence = 'low' }
    else if (args.file_list) {
      const files = args.file_list.toLowerCase()
      if (files.includes('index.html') && !files.includes('package.json') && !files.includes('symbols.json')) { envType = 'cdn'; confidence = 'medium' }
    }
    return `# Environment Detection\n\n**Detected: ${envType}** (confidence: ${confidence})\n\n` +
      DETECT_ENVIRONMENT_TEXT[envType] + referencesBlock(DETECT_ENVIRONMENT_SKILLS[envType])
  }

  // audit_component (sync)
  if (name === 'audit_component') {
    const result = auditCode(args.component_code, args.file_path)
    let output = `# Audit Report\n\nAudited as: \`${result.file}\`\n\n## Summary\n${result.summary}\nPassed: ${result.passed ? 'Yes' : 'No'}\n\n## Violations (Errors)\n`
    if (result.violations.length) {
      for (const v of result.violations) output += `- **Line ${v.line}**: ${v.message}\n`
    } else {
      output += 'No violations found.\n'
    }
    output += '\n## Warnings\n'
    if (result.warnings.length) {
      for (const w of result.warnings) output += `- **Line ${w.line}**: ${w.message}\n`
    } else {
      output += 'No warnings.\n'
    }
    if (result.violations.length) {
      output += '\n## MANDATORY ACTION\n\n**Every violation above MUST be fixed. There is NO concept of "known debt", "accepted violations", or "95% fixed" in Symbols. ALL violations must reach 100% resolution. Do NOT label any violation as "known debt" or defer it. Rewrite the code using proper DOMQL syntax.**\n\n'
    }
    if (args.include_playbook === true || args.include_playbook === 'true') output += playbookBlock()
    return output
  }

  // convert_to_json (sync)
  if (name === 'convert_to_json') {
    const section = args.section || 'components'
    const parsed = parseJsToJson(args.source_code)
    if (!Object.keys(parsed).length) {
      return 'Could not parse any exports from the source code. Make sure it contains `export const Name = { ... }` or `export default { ... }`.'
    }
    const result = {}
    for (const [exportName, rawValue] of Object.entries(parsed)) {
      const converted = typeof rawValue === 'string' ? jsObjToJson(rawValue) : rawValue
      if (exportName === '__default__') {
        if (['designSystem', 'state', 'dependencies', 'config'].includes(section)) {
          result[section] = converted
        } else {
          if (!result[section]) result[section] = {}
          result[section]['default'] = converted
        }
      } else {
        if (!result[section]) result[section] = {}
        result[section][exportName] = converted
      }
    }
    const output = JSON.stringify(result, null, 2)
    const sections = Object.keys(result)
    const items = []
    for (const sec of sections) {
      if (typeof result[sec] === 'object' && result[sec]) items.push(...Object.keys(result[sec]))
    }
    return `# Converted to Platform JSON\n\n**Section:** ${sections.join(', ')}\n**Items:** ${items.join(', ') || 'default export'}\n\n\`\`\`json\n${output}\n\`\`\`\n\nThis JSON is ready to use with \`save_to_project\`. Pass the JSON object above as the \`changes\` parameter.\n\n**Full flow:**\n1. \`convert_to_json\` (done) → structured JSON\n2. \`save_to_project\` → push to platform (creates new version)\n3. \`publish\` → make version live\n4. \`push\` → deploy to environment (production/staging/dev)`
  }

  // login — names the account this server uses, or gives the setup steps.
  // Takes no arguments; never returns a credential (docs/F1B-STDIO-LOGIN.md).
  if (name === 'login') {
    const active = loadCliConfig().currentApiBaseUrl
    const note = typeof active === 'string' && active && normalizeBase(active) !== normalizeBase(API_BASE)
      ? `\n\nThe Symbols CLI's active channel is ${active}; this server uses ${API_BASE} (set SYMBOLS_API_URL in this server's env to change it).`
      : ''
    const cred = resolveCredential()
    if (!cred) return `Not connected: this server has no Symbols credential for ${API_BASE}.\n\n${SETUP_STEPS}${note}`
    if (cred.kind === 'api_key') {
      return `Using an integration API key from the ${cred.source}. Project tools send it to ${API_BASE}. \`login\` names an account only for a sign-in token.${note}`
    }
    const result = await apiRequest('GET', '/core/auth/me', { cred })
    if (result.success) {
      const data = result.data || {}
      const user = data.user && typeof data.user === 'object' ? data.user : data
      const who = user.name || user.username || 'an account with no name'
      const email = user.email ? ` (${user.email})` : ''
      return `Connected as ${who}${email}.\nCredential source: ${cred.source}.\nAPI: ${API_BASE}${note}`
    }
    return `The Symbols API did not accept the credential from the ${cred.source} (${result.error || 'unknown error'}).\n\n${SETUP_STEPS}${note}`
  }

  // list_projects
  if (name === 'list_projects') {
    const { cred, error: authErr } = projectCredential()
    if (authErr) return authErr
    const result = await apiRequest('GET', '/core/projects', { cred })
    if (result.success) {
      const projects = result.data || []
      if (!projects.length) return 'No projects found. Use `create_project` to create one.'
      const lines = ['# Your Projects\n']
      for (const p of projects) {
        lines.push(`- **${p.name || 'Untitled'}** — key: \`${p.key || '—'}\`, id: \`${p._id || ''}\`, visibility: ${p.visibility || 'private'}`)
      }
      return lines.join('\n')
    }
    return `Failed to list projects: ${result.error || 'Unknown error'}`
  }

  // create_project
  if (name === 'create_project') {
    const { cred, error: authErr } = projectCredential()
    if (authErr) return authErr
    const body = { name: args.name, visibility: args.visibility || 'private', language: 'javascript' }
    if (args.key) body.key = args.key
    const result = await apiRequest('POST', '/core/projects', { cred, body })
    if (result.success) {
      const d = result.data || {}
      return `Project created successfully.\nName: ${d.name || args.name}\nKey: \`${d.key || 'unknown'}\`\nID: \`${d._id || 'unknown'}\`\n\nUse this project key/ID with \`save_to_project\` to push your components.`
    }
    return `Create failed: ${result.error || 'Unknown error'}\n${result.message || ''}`
  }

  // get_project
  if (name === 'get_project') {
    const { cred, error: authErr } = projectCredential()
    if (authErr) return authErr
    const branch = args.branch || 'main'
    const project = args.project
    const projectPart = projectPath(project)
    const query = new URLSearchParams({ branch, version: 'latest' }).toString()
    const isKey = project.startsWith('pr_') || !/^[0-9a-f]+$/.test(project)
    const urlPath = isKey
      ? `/core/projects/key/${projectPart}/data?${query}`
      : `/core/projects/${projectPart}/data?${query}`
    const result = await apiRequest('GET', urlPath, { cred })
    if (result.success) {
      const data = result.data || {}
      const components = data.components || {}
      const pages = data.pages || {}
      const ds = data.designSystem || {}
      const state = data.state || {}
      const functions = data.functions || {}
      const lines = [`# Project Data (branch: ${branch})\n`]
      lines.push(`**Components (${Object.keys(components).length}):** ${Object.keys(components).slice(0, 20).join(', ') || 'none'}`)
      lines.push(`**Pages (${Object.keys(pages).length}):** ${Object.keys(pages).slice(0, 20).join(', ') || 'none'}`)
      lines.push(`**Design System keys:** ${Object.keys(ds).slice(0, 15).join(', ') || 'none'}`)
      lines.push(`**State keys:** ${Object.keys(state).slice(0, 15).join(', ') || 'none'}`)
      lines.push(`**Functions (${Object.keys(functions).length}):** ${Object.keys(functions).slice(0, 15).join(', ') || 'none'}`)
      lines.push(`\n---\n\nFull data:\n\`\`\`json\n${JSON.stringify(data, null, 2).slice(0, 8000)}\n\`\`\``)
      return lines.join('\n')
    }
    return ambiguousKeyMessage(project, result) || `Failed to get project data: ${result.error || 'Unknown error'}`
  }

  // save_to_project
  if (name === 'save_to_project') {
    const { cred, error: authErr } = projectCredential()
    if (authErr) return authErr
    let changesData
    try { changesData = JSON.parse(args.changes) }
    catch (e) { return `Invalid JSON in changes: ${e.message}` }
    if (typeof changesData !== 'object' || changesData === null) {
      return 'Changes must be a JSON object with keys like components, pages, designSystem, state, functions.'
    }
    const { id: projectId, error: resolveErr } = await resolveProjectId(args.project, cred)
    if (resolveErr) return resolveErr
    const { changes, granular: granularChanges, orders } = buildChangesAndSchema(changesData)
    if (!changes.length) return 'No valid changes found. Include at least one data section.'
    const branch = args.branch || 'main'
    const body = {
      changes, granularChanges, orders,
      message: args.message || 'Updated via Symbols MCP',
      branch, type: 'patch'
    }
    const result = await apiRequest('POST', `/core/projects/${pathPart(projectId, 'project id')}/changes`, { cred, body })
    if (result.success) {
      const d = result.data || {}
      const version = d.value || d.version || d.id || 'unknown'
      const savedSections = Object.keys(changesData)
      return `Saved to project \`${args.project}\` successfully.\nVersion: ${version}\nBranch: ${branch}\nSections updated: ${savedSections.join(', ')}\n\nUse \`publish\` to make this version live, or \`push\` to deploy to an environment.`
    }
    return `Save failed: ${result.error || 'Unknown error'}\n${result.message || ''}`
  }

  // publish
  if (name === 'publish') {
    const { cred, error: authErr } = projectCredential()
    if (authErr) return authErr
    const { id: projectId, error: resolveErr } = await resolveProjectId(args.project, cred)
    if (resolveErr) return resolveErr
    const body = { branch: args.branch || 'main' }
    if (args.version) body.version = args.version
    const result = await apiRequest('POST', `/core/projects/${pathPart(projectId, 'project id')}/publish`, { cred, body })
    if (result.success) {
      const d = result.data || {}
      return `Published successfully.\nVersion: ${d.value || d.id || 'unknown'}`
    }
    return `Publish failed: ${result.error || 'Unknown error'}\n${result.message || ''}`
  }

  // push
  if (name === 'push') {
    const { cred, error: authErr } = projectCredential()
    if (authErr) return authErr
    const environment = args.environment || 'production'
    const envPart = pathPart(environment, 'environment')
    const { id: projectId, error: resolveErr } = await resolveProjectId(args.project, cred)
    if (resolveErr) return resolveErr
    const mode = args.mode || 'published'
    const branch = args.branch || 'main'
    const body = { mode, branch }
    if (args.version) body.version = args.version
    const result = await apiRequest('POST', `/core/projects/${pathPart(projectId, 'project id')}/environments/${envPart}/publish`, { cred, body })
    if (result.success) {
      const d = result.data || {}
      const config = d.config || {}
      return `Pushed to ${d.key || environment} successfully.\nMode: ${config.mode || mode}\nVersion: ${config.version || 'latest'}\nBranch: ${config.branch || branch}`
    }
    return `Push failed: ${result.error || 'Unknown error'}\n${result.message || ''}`
  }

  throw new Error(`Unknown tool: ${name}`)
}

// ---------------------------------------------------------------------------
// JSON-RPC server
// ---------------------------------------------------------------------------

function send(obj) {
  process.stdout.write(JSON.stringify(obj) + '\n')
}

async function handle(req) {
  if (!req.method) return
  if (req.method === 'initialize') {
    return send({
      jsonrpc: '2.0', id: req.id,
      result: {
        protocolVersion: req.params?.protocolVersion ?? '2025-03-26',
        capabilities: { tools: {} },
        serverInfo: { name: 'Symbols MCP', version: PACKAGE_VERSION }
      }
    })
  }
  if (req.method === 'notifications/initialized') return
  if (req.method === 'ping') return send({ jsonrpc: '2.0', id: req.id, result: {} })
  if (req.method === 'tools/list') return send({ jsonrpc: '2.0', id: req.id, result: { tools: TOOLS } })
  if (req.method === 'tools/call') {
    const { name, arguments: args = {} } = req.params
    // The one tool-call door (docs/F1B-STDIO-LOGIN.md): a call that still
    // sends a credential argument is refused before any tool runs, and no
    // result or error carries a credential value.
    const sent = credentialArgs(args)
    if (sent.length) {
      return send({ jsonrpc: '2.0', id: req.id, result: { content: [{ type: 'text', text: refusalText(sent) }], isError: true } })
    }
    try {
      // A value that cannot be an API path part gets its answer as a plain
      // result, the same as the Python server.
      const text = redact(await handleTool(name, args).catch(e => {
        if (e instanceof BadPathPart) return e.message
        throw e
      }))
      return send({ jsonrpc: '2.0', id: req.id, result: { content: [{ type: 'text', text }] } })
    } catch (e) {
      const text = redact(String((e && e.message) || e), { shapes: true })
      return send({ jsonrpc: '2.0', id: req.id, result: { content: [{ type: 'text', text }], isError: true } })
    }
  }
  if (req.id !== undefined) {
    send({ jsonrpc: '2.0', id: req.id, error: { code: -32601, message: 'Method not found' } })
  }
}

// Requests still being handled when stdin closes. The process exits only
// after they answered AND stdout drained: on macOS a stdout pipe is
// asynchronous, and exiting at once cut a large reply (the full rules
// bundle) at a pipe-buffer boundary.
const pending = new Set()

const rl = readline.createInterface({ input: process.stdin, terminal: false })
rl.on('line', line => {
  if (!line.trim()) return
  try {
    const p = handle(JSON.parse(line))
      .catch(e => process.stderr.write(`Handler error: ${redact(String((e && e.message) || e), { shapes: true })}\n`))
      .finally(() => pending.delete(p))
    pending.add(p)
  } catch (e) { process.stderr.write(`Parse error: ${redact(String((e && e.message) || e), { shapes: true })}\n`) }
})
rl.on('close', async () => {
  await Promise.allSettled([...pending])
  if (process.stdout.writableLength) process.stdout.once('drain', () => process.exit(0))
  else process.exit(0)
})
