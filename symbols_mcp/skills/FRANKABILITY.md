# Frankability — patterns that survive frank.toJSON

Frank (`@symbo.ls/frank`) serializes a Symbols project into a JSON payload that the deployed runtime hydrates. Code that "looks fine locally" can silently break under serialization — closures vanish, module-level mutations are dropped, sibling imports get inlined and lose identity. This document is the contract for code that frank can serialize without surprises.

> Run `smbls frank-audit` to see findings, `smbls frank-audit --fix` to apply safe auto-fixes (verify-or-rollback semantics — every applied fix is verified against `frank.toJSON`; regressions roll back). `frank-audit verify` checks what a push ships: since frank-audit `<r36 version>` it runs `frank.toJSON({ scanAndFix: true })`, as `smbls push` does, and reports the emitted project's unresolved names (`residualIssues`) and what frank's fix pass repaired (`fixedIssues`). Frank itself ships a bundle-time fixer that recovers many patterns at publish time; frank-audit is for cleaning the source so what you commit matches what frank ships. See `@symbo.ls/frank-audit` for the full rule reference.

---

## Why this matters

The deployed app runs from a JSON payload, not from your `.js` source. Frank stringifies handler bodies, walks the project tree, and assembles a portable representation. Two costs of writing non-frankable code:

1. **local ≠ prod**. Your local dev server resolves identifiers via JS module closures. The serialized payload doesn't have those closures. Code that compiles and runs locally can throw `ReferenceError` or silently render wrong values in production.
2. **Frank's bundle-time fixer only catches some cases.** Frank ships a runtime workaround (it scans bundled output and rewrites references to `__scope.X`), but the workaround can't recover every closure or module-scope binding. The cases it misses produce silent data corruption — a button shows the wrong active state, a counter shows undefined, etc.

The fix is to write source code that doesn't rely on the patterns frank's workaround has to repair.

---

## The frankability rules (mirrors `@symbo.ls/frank-audit`)

### Discovery + structure (FA0xx)

#### FA001 — Never import between sibling project files

```js
// ❌ Bad
import { fmtMoney, escapeHtml } from '../functions/utils.js'
export const Card = { text: () => fmtMoney(amount) }

// ✅ Good
export const Card = { text: (el) => el.call('fmtMoney', amount) }
```

Files where sibling imports ARE allowed: `index.js`, `context.js`, `app.js`, `dependencies.js`, `sharedLibraries.js`, and the entry module of each lazy route group (`context.js` `lazy: { admin: () => import('./admin/index.js') }`). Everything else references siblings by string key (`extends: 'Name'`) or via `el.call('fnName', ...)`.

#### FA006 — Never put loadable code in non-discovered folders

Frank only walks: `components/`, `snippets/`, `pages/`, `functions/`, `methods/`, `designSystem/`, `files/`, `assets/`, `workers/`. Anything in `utils/`, `lib/`, `helpers/`, `services/`, etc. is **silently dropped from the published JSON**. Local dev still sees it via JS imports — local works, prod is missing the code.

If a file is generic-utility-shaped, put it in `functions/` (default) or `methods/` (if it needs `this`-binding).

`workers/<name>.js` (since smbls 3.14.859 / cli 3.14.826; frank-audit after 3.14.782 knows the slot) is one module Web Worker per file, no `index.js`. frank ships each worker bundled in the project's `workers` section, and the app starts it with `new Worker(new URL('../workers/<name>.js', import.meta.url), { type: 'module' })`. A worker runs in its own global scope, so FA409 allows `self.X = …` / `globalThis.X = …` there; `window` stays banned (FRAMEWORK.md §9 → Web Worker files).

A lazy route group's folder (`context.js` `lazy: { admin: () => import('./admin/index.js') }`, or the `{ load, when }` form `lazy: { admin: { load: () => import('./admin/index.js'), when } }` — frank-audit 3.14.782; only `load` names the group entry, an `import()` inside `when` names none; a group or `load` that names a top-level const resolves through it) is discovered too: its entry module and its `components/`, `pages/`, `functions/`, `methods/` and `snippets/` ship (frank merges them into the canonical sections), and every rule applies inside them as at the root (FA008 checks `admin/components/index.js`). Any other file in the group's folder is an orphan of the group; FA006's fix moves it into the group's `functions/`.

The pre-boot module (`config.js` `fetch: { early: { script: './early.js' } }`, FRAMEWORK.md §5 → Early requests) is not an orphan either (frank-audit after 3.14.782). `smbls build` bundles it, and every file it imports, into the page's `early.<hash>.js`, which runs before the app: frank never ships it. frank-audit finds the declaration statically (a string literal, or a top-level const holding one), follows the module's relative imports, and gives those files the slot `preBoot`. There the app-only rules stay silent — DOM APIs (FA5xx), `window.fetch` (FA402), `document.head` writes (FA405), window assignments (FA409), FA006 — because the code runs before DOMQL, the router or any element exist. The rules that hold for any public file still report: FA905 (a hardcoded deploy value) and FA906 (a hardcoded secret). A canonical-folder file the module imports (`functions/x.js`) ships in the app too, so it keeps its slot and every rule. Keep the pre-boot module small and self-contained; app logic stays in the app.

A root file the bundle imports is not an orphan either (frank-audit after 3.14.785). frank bundles ONE entry with esbuild — `context.js`, or with no `context.js` a synthetic entry over the canonical modules that exist (`state.js`, `config.js`, `components/index.js`, …) — and loads `schema.js` on its own; esbuild inlines every module they reach. So `config.js` doing `import local from './translations.js'` and spreading it into `polyglot.translations` ships the dictionary under `config` / `polyglot`. frank-audit follows the same relative imports statically and gives such a root file the slot `bundled`: no FA006, FA001 lets it import like `config.js`, FA701 reads it as data (like `lang.js`). A root file the bundle never reaches — imported only by `index.js` (never bundled: it calls `create()`), by a `config.js` that `context.js` does not import, or by nothing — is still an orphan.

#### FA007 — `components/index.js` uses `export *`, never `export * as`

```js
// ❌ Bad — namespacing breaks the registry
export * as Card from './Card.js'

// ✅ Good
export * from './Card.js'
```

#### FA008 — Every sub-folder index.js re-exports every sibling

```js
// components/index.js — every component file in this folder MUST appear here
export * from './Header.js'
export * from './Footer.js'
export * from './Card.js'
// (missing one = invisible to frank)
```

---

### Flat-syntax (FA1xx) — always required

#### FA101 — `el.props.X` does not exist; use `el.X`

```js
// ❌ Bad
text: (el) => el.props.title

// ✅ Good
text: (el) => el.title
```

#### FA102 — `el.on.event` does not exist; use `el.onEvent`

```js
// ❌ Bad
onClick: (e, el) => el.on.init()

// ✅ Good
onClick: (e, el) => el.onInit()
```

#### FA103 — No `props: { ... }` wrapper inside component literals

```js
// ❌ Bad
Card: {
  props: { padding: 'A', color: 'blue' },
  Title: { text: 'hi' }
}

// ✅ Good
Card: {
  padding: 'A',
  color: 'blue',
  Title: { text: 'hi' }
}
```

#### FA104 — No `on: { event: fn }` wrapper; use flat `onEvent: fn` keys

```js
// ❌ Bad
Button: {
  on: {
    click: (e, el) => { ... },
    init:  (el)    => { ... }
  }
}

// ✅ Good
Button: {
  onClick: (e, el) => { ... },
  onInit:  (el)    => { ... }
}
```

#### FA105 — Don't wrap flat HTML attributes in `attr: { ... }`

Every attribute the element's tag has (the WHATWG HTML attribute index) is a flat top-level prop, in its HTML spelling or in camelCase (`fetchpriority` / `fetchPriority`; see SYNTAX → `attr` → "Which names are attributes"). frank-audit decides per tag, with the runtime's own attribute tables, whether an `attr: {}` entry would work flat, and flags it then: `srcset`, `sizes` and `fetchpriority` on an `<img>`, `inputmode`, every `aria-*` / `data-*` name, `placeholder` on an `<input>`. It leaves the entries that must stay: a CSS key (`width` / `height` on an `<img>`, `translate`), a framework key (`content` on a `<meta>`, `scope` on a `<th>`), a name the tag does not have (`href` on a `<div>`). Where source cannot tell the tag, only attributes that are flat on every tag (globals, `aria-*`, `data-*`) are flagged.

```js
// ❌ Bad
Input: {
  attr: { placeholder: 'Search…', type: 'search', value: '' }
}

// ✅ Good
Input: {
  placeholder: 'Search…',
  type: 'search',
  value: ''
}
```

`attr: { ... }` is reserved for attributes no table lists (non-standard ones, rare) and for the cases above, where the flat key means something else on that tag.

#### FA106 — Handlers receive `(el, s)` (or `(e, el, s)`); never destructure an envelope

```js
// ❌ Bad
text: ({ state }) => state.title
onClick: ({ key, state }) => state.update({ active: key })

// ✅ Good
text: (el, s) => s.title
onClick: (e, el, s) => s.update({ active: el.key })
```

#### FA107 — Never declare events as `on: 'event'` strings

```js
// ❌ Bad
Button: { on: 'click' }
Form:   { on: ['init', 'render'] }

// ✅ Good — bind the handler in one place
Button: { onClick: (e, el) => { ... } }
Form:   { onInit: (el) => { ... }, onRender: (el) => { ... } }

// ✅ Also good — a fetch config trigger is NOT this rule
Form:   { tag: 'form', fetch: { method: 'insert', from: 'contacts', on: 'submit' } }
```

`on` is a documented key of the fetch plugin (`'create'` | `'click'` |
`'submit'` | `'stateChange'`, or a list of them: `on: ['create', 'stateChange']`)
and the plugin binds the listener itself. An `onSubmit: fn` there does NOT run
the declarative mutation, so the audit skips an `on` string or list that sits
directly on a fetch config — object form, `fetch: [ ... ]` array form and
`fetch: (el, s) => ({ ... })` function form alike. Any other `on` string or list
still reports.

---

### Scope movers (FA2xx) — the headline frankability work

These are the patterns that make local pass but prod silently fail.

#### FA201 — Mutable module-scope state (`let` / `var`) goes in `globalScope.js`

```js
// ❌ Bad — components/GameCanvas.js
let containerEl = null
export const GameCanvas = {
  onRender: (el) => { containerEl = el }
}

// ✅ Good — globalScope.js
export default {
  containerEl: null
}

// ✅ Good — components/GameCanvas.js (reference stays bare; frank wires it)
export const GameCanvas = {
  onRender: (el) => { containerEl = el }
}
```

Frank moves a module-scope `let` / `var` that a published function uses into one shared `Smut` object, so writes survive serialization. Each initial value ships as code that recreates it (plain data, `Map` / `Set` / `Date` / `RegExp`, or an initializer that reads only runtime globals such as `Promise.resolve()`); a class instance or an initializer that reads project names refuses the publish (`unrecreatable-mutable-seed`). See FRAMEWORK.md → Mutable seeds and `globalThis.__SMBLS_BOOT_ERRORS__`.

#### FA202 — Helper functions used in 2+ files go in `globalScope.js`

```js
// ❌ Bad — components/GameCanvas.js
const createGameEl = (el, key, name, extra) => { ... }
const removeGameEl = (key) => { ... }
// ...used by Bird.js, Block.js, Pig.js as well via sibling imports

// ✅ Good — globalScope.js
export default {
  createGameEl: (el, key, name, extra) => { ... },
  removeGameEl: (key) => { ... }
}
```

#### FA203 — Constants used in 2+ files go in `globalScope.js`

```js
// ❌ Bad
const GROUND_Y = 520
const GRAVITY = 0.6
// referenced by GameCanvas.js + physics.js + levels.js

// ✅ Good — globalScope.js
export default { GROUND_Y: 520, GRAVITY: 0.6 }
```

#### FA204 — Constants used in only one component → inline as `scope: { X }`

```js
// ❌ Bad — components/Lightbox.js
const MAX_SLIDES = 12
export const Lightbox = {
  text: (el) => MAX_SLIDES + ' slides'
}

// ✅ Good — value travels with the element
export const Lightbox = {
  scope: { MAX_SLIDES: 12 },
  text: (el) => el.scope.MAX_SLIDES + ' slides'
}
```

(Bare references inside handlers stay bare; frank rewrites to `el.scope.X` at toJSON time.)

#### FA205 — Factory closures must export captures via `scope: { ... }`

```js
// ❌ Bad — silent corruption in prod
const navTab = (path) => ({
  color: () => path === currentPath ? 'blue' : 'gray'
})
export const Nav = { Home: navTab('/') }

// ✅ Good — `path` travels with the element
const navTab = (path) => ({
  scope: { path },
  color: () => path === currentPath ? 'blue' : 'gray'
})
export const Nav = { Home: navTab('/') }
```

The closure is lost when the factory runs while frank LOADS the module — `export const Nav = { Home: navTab('/') }`: frank evaluates the module at publish and stringifies the `color: () => ...` the call made, the closure over `path` is gone, and without `scope: { path }` `path` is undefined at runtime — wrong color, no error.

FA205 reports a factory only when such a call exists: at module scope of a shipped file (a `functions/` file's module scope too — frank hoists it), or inside an IIFE, a callback (`TABS.map((p) => navTab(p))`) or a helper run from there, reached through the same file, an import or a barrel. A factory called in a handler, in `onRender`, in a `children` function, in a `functions/` export the browser runs (`el.call('rteBindings', Quill)`, from a bridge hook or anywhere) or in anything only such code calls runs in the browser: its closures are real, and it is not flagged.

#### FA206 — NPM packages used inside handlers should be dynamic-imported

```js
// ❌ Risky — frank rewrites this silently at bundle time
import { Chart } from 'chart.js'
export const ChartView = {
  onRender: async (el) => { new Chart(el.node, ...) }
}

// ✅ Explicit — local-dev and prod execute the same path
export const ChartView = {
  onRender: async (el) => {
    const { Chart } = await import('chart.js')
    new Chart(el.node, ...)
  }
}
```

Defensive destructure for ESM/CJS-shaped packages (some packages expose the
named export under `default`; both forms occur in the wild):

```js
const mod = await import('motion')
const animate = mod.animate || mod.default?.animate
```

Never use `require('pkg')` synchronously inside a handler — sync require
emits a bundle-internal `require_X()` call that frank's rewriter handles
case-by-case but cannot recover universally. Always async `import()`.

#### FA207 — Nested `function name () {}` declarations get hoisted out of handlers (not audited)

No frank-audit rule implements FA207 (`--rule FA207` runs nothing); review
it by hand.

esbuild hoists nested function declarations to module scope, then frank's
classifyFreeVars promotes them to `globalScope.X`. The promotion strips the
closure — captured locals become undefined at runtime.

```js
// ❌ Bad — nested function decl, captured `topBar` lost at runtime
onRender: (el) => {
  const topBar = el.TopBar.node
  function readBaseHeight () {
    return topBar.offsetHeight
  }
  function onScroll () { /* ... */ }
}

// ✅ Good — const arrow form (cannot be hoisted)
onRender: (el) => {
  const topBar = el.TopBar.node
  const readBaseHeight = () => topBar.offsetHeight
  const onScroll = () => { /* ... */ }
}
```

Rule of thumb: inside any `onRender` / `onClick` / `onInit` handler, every
nested helper MUST be `const X = () => { ... }`. Never `function X () {}`.

#### FA208 — `globalScope.js` helpers MUST NOT cross-import from peer modules

When `globalScope.js` imports from `./config.js` AND a sibling like
`functions/fetch.js` ALSO imports the same name from `./config.js`, esbuild
de-duplicates with a rename (`getApiUrl` → `getApiUrl2`), which then can't be
resolved by frank's classifyFreeVars and surfaces as
`__scope.getApiUrl2 is not a function` at runtime.

```js
// ❌ Bad — globalScope.js shares config imports with peer modules
import { getApiUrl, GOOGLE_CLIENT_ID } from './config.js'
export const initGoogleOneTap = async () => { /* uses getApiUrl */ }

// ✅ Good — globalScope.js inlines its own private copies
const _GOOGLE_CLIENT_ID = '...'
const _resolveApiUrl = () => { /* inlined logic */ }
export const initGoogleOneTap = async () => { /* uses _resolveApiUrl */ }
```

When a page imports a globalScope export AND uses it as a bare reference,
prefer the import form so esbuild keeps the canonical name:

```js
// pages/main.js
import { initGoogleOneTap } from '../globalScope.js'
export const main = {
  onRender: async (el, s) => { initGoogleOneTap() }
}
```

#### FA209 — `dependencies.js` is the runtime importmap, NOT a build-time manifest

Mermaid generates a `<script type="importmap">` from `dependencies.js` (and,
since mermaid 3.14.853, from the linked shared libraries'
`dependencies.js` — below). Only
declare packages you `await import('X')` at runtime. Build-time-only tools
(`@symbo.ls/freestyler`, build plugins, etc.) listed here will 404 from
esm.sh and surface as runtime CDN errors.

```js
// ❌ Bad — build-time tool in deps
export default {
  '@symbo.ls/freestyler': '4.0.0',
  'motion': 'latest'
}

// ✅ Good — only runtime dynamic-import targets
export default {
  'motion': 'latest',
  'ninja-keys': '1.2.2'
}
```

A package declared here does not have to be installed for `smbls push`: frank stubs it while it builds and publishes the handler's `import('<pkg>')` for the browser to load through this importmap.

**A linked shared library's `dependencies.js` reaches the importmap too** (since mermaid 3.14.853 / utils 3.14.862). The browser merges `sharedLibraries` before it reads `dependencies`, and the served page's importmap maps the same merged map: the project's own entries win, then each linked library's in the order the page merges them, then system/default's. A consumer's `ignoreList` and a library's own `sharedLibIgnore` leave out `dependencies` or one `dependencies/<name>`, as in the merge. The libraries' own package names (`@symbo-ls/<key>`, `@symbo.ls/<key>` and their npm aliases) are left out: the page holds those libraries already. So a library handler's `await import('lottie-web')`, with `lottie-web` in the library's `dependencies.js`, resolves on the consumer's page, and the consumer need not declare it again. Before, the importmap mapped the project's own `dependencies.js` alone, and such an import failed with `Failed to resolve module specifier`. frank's push stub (above) still reads only the project's own `dependencies.js`: a package the consumer's own code imports stays declared there (or installed). `dependenciesOnDemand` stays out of the importmap: the runtime loads an on-demand name by its full CDN URL, never by a bare import. A host that writes a page's importmap itself gets the same map from `sharedLibraryDependencies(dependencies, sharedLibraries)` (`@symbo.ls/utils`) and hands it to `getImportMapScript` as `{ dependencies }`, as mermaid does.

#### FA210 — Bypass-mode / mock-auth handlers must guard `el.node` and `s.parent` / `s.root`

If the project has any local-dev auth bypass (`?bypass=true`, mock auth,
etc.), any handler that touches `el.node` or reads `s.parent` / `s.root`
must guard. Mock data paths frequently render before the real shadow DOM
attaches.

```js
// ❌ Bad — assumes el.node + shadowRoot + s.parent are populated
onRender: async (el, s) => {
  const fleet = window.fleet || s.parent.fleet || s.root.fleet || []
  el.node.shadowRoot.innerHTML = ''
}

// ✅ Good — defensive at every step
onRender: async (el, s) => {
  const fleet = window.fleet || s.parent?.fleet || s.root?.fleet || []
  if (!el.node) return
  if (!el.node.shadowRoot) return
  el.node.shadowRoot.innerHTML = ''
}
```

#### FA211 — Keep module scope empty: a binding only its own file reads (opt-in)

frank-audit FA211 reports a non-exported top-level `const` / `let` / `var` / function in `components/`, `pages/`, `snippets/`, `functions/` or `methods/` that something in the same file reads (RULES.md Rule 33) — the cases FA201–FA205 leave out: a helper one file calls, a style object or helper spread into a component, a constant in a `functions/` file. Each finding names where the binding goes (the Rule 33 table). Detect-only.

FA211 is OPT-IN: a default run, its prescriptions and eslint-plugin-frank's recommended configs leave it out. Run it by name:

```
frank-audit audit <dir> --rule FA211        # or: smbls frank-audit --rule FA211
audit(dir, { ruleIds: new Set(['FA211']) })  # API; over HTTP: { ruleIds: ['FA211'] }
rules: { 'frank/FA211': 'warn' }              # eslint-plugin-frank
```

Not FA207: that id stays the nested-helper guidance above (not audited), as FA208–FA210 stay documented ids. frank-audit has no rule FA207 — `--rule FA207` runs nothing and frank-audit reports the id as ignored.

#### FA810 / FA811 / FA812 / FA813 — component shape (opt-in)

Four opt-in rules check the shape of a component object, the same way `audit_component` does:

- FA810 condition-case-block — 3+ CSS props of one element gated by the same `(el, s) => cond ? a : b` → one `isX` + `'.isX'` / `'!isX'` block (RULES.md Rule 19).
- FA811 interactive-states — an interactive element (Link / Button family, tag `a` / `button`, or `href` / `onClick` on a definition) with `:hover` and no `:active` (Rule 65).
- FA812 button-call-site-override — a built-in Button call site that sets `padding*`, `height` or `minHeight`; use a variant or a token (Rule 68).
- FA813 if-in-flow — a nested element beside siblings, gated by an `if:` that reads state and not positioned out of the flow: keep it mounted and toggle `visibility`, `pointerEvents`, `tabindex` and `aria.hidden` (Rule 66). Two swaps in place are skipped: a run of adjacent gated siblings of which exactly one shows in every case (a loading view and its content), and an empty note beside the list it stands for. Low confidence: one file cannot tell other chrome from content.

Run them by name, like FA211: `--rule FA810,FA811,FA812,FA813`, `ruleIds`, or `'frank/FA810': 'warn'` in eslint-plugin-frank.

Allow comments (frank-audit and `audit_component` read the same ones):

```js
// frank-allow FA813: the badge is meant to come and go     ← the line below it
// frank-allow-block FA813: the toolbar's tools come and go ← an element's direct children
```

`frank-allow FA810` / `FA811` / `FA812` work the same way for one line. The block form is FA813's and needs a reason. An FA813 allow that covers no finding is reported (frank-audit: info; `audit_component`: a warning): remove it.

#### FA806 — a key with `extends` that misleads (Rule 6)

A key with an explicit `extends` is a role name (`SidebarNav: { extends: 'Navbar' }`) and passes. FA806 reports the names that mislead: a key that names a DIFFERENT registered component (`Title: { extends: 'PageHeaderTitle' }`), a numbered instance (`Icon1` → `Icon_1`, the only automatic fix, aggressive mode), an HTML tag name, a Rule 35 generic word (`Header`, `Body`, `Row`, `Cells`, `List`) or a placeholder (`Foo`, `Wrapper`, `Inner`, …). The fix is a name for the role, never a rename to the base — a `data-key` selector or a test may read the key.

Registered names come from every tier — the framework's built-ins and plugin components, the linked shared libraries (npm, `.symbols_local/libs/`, a symbols.json `link` / `destDir`) and the project. A workspace app module installed into a host shell names the host in symbols.json (read only by the audit): `"hostLibraries": ["../../packages/workspace"]`. Keep a meant one with `// frank-allow FA806: <why>`.

#### FA814 — a `childrenAs` value the runtime does not know (Rule 36)

Since frank-audit 3.14.787. The runtime reads one `childrenAs` value, `'state'` (each child row becomes the child's state). Every other value acts as the default, `'props'` (each row becomes the child's props), with no message: `childrenAs: 'element'` (an old form, removed) does nothing, and a misspelt `'states'` renders the rows as props. FA814 (structural, on by default, no auto-fix) names a plain string other than the two; a value known only when the code runs is not checked. `audit_component` reports the same.

```js
List: { childExtends: 'Item', childrenAs: 'element', children: (el, s) => s.items }  // FA814: acts as 'props'
List: { childExtends: 'Item', childrenAs: 'state', children: (el, s) => s.items }    // each row is the Item's state
```

#### FA815 — the project calls polyglot and declares none (Rule 48)

Since frank-audit 3.14.788. The runtime starts polyglot only from a `polyglot` declaration (PROJECT_STRUCTURE, "Translations"); without one, every `{{ key | polyglot }}` renders an empty string and `el.call('polyglot', key)` returns `undefined`. A project that calls polyglot (a `{{ … | polyglot }}` text or `el.call('polyglot', …)`; `setLang`, `getLang` and the plugin's other functions when it defines none of that name) and declares no `polyglot` in context.js, config.js, index.js or app.js gets one FA815 finding, at context.js (else config.js, index.js or app.js). It names the files that call polyglot (the first five, then a count of the rest) and the fix, `polyglot: { defaultLang, languages, translations }`, with the translations file it found. FA815 is a warning (systemic, on by default, no auto-fix): `--strict` never blocks on it. A workspace module (a config with `manifest`) gets polyglot from the workspace shell, so only its standalone page renders empty; the finding says so. A project with its own `polyglot` function is not checked, and an audit of one component (no root file in view, as `audit_component` sends it) reports nothing.

```js
// components/Title.js
Title: { text: '{{ welcome | polyglot }}' }   // FA815 when the project declares no polyglot
// context.js — the fix
import lang from './lang.js'
export default { /* … */ polyglot: { defaultLang: 'en', languages: ['en', 'ka'], translations: lang } }
```

---

### Banned runtime APIs (FA5xx — extends DOM-traversal family)

The DOM bans (FA503–FA510, FA512) have two sanctioned exceptions: code that sits in a bridge (here), and nodes DOMQL never owns (Owned nodes, below). The first: a `Bridge` host (default-config `Bridge`, or any element that declares `onBridgeMount`). The library owns the DOM inside it, so DOM work in the three bridge hooks and the host's own `onXxx` handlers is not flagged; document-wide lookups (FA501 / FA502) and writes to the host node itself (FA511) still are, and the same code anywhere else is. See COMPONENTS.md → Bridge.

The sanction follows the bridge's helpers into `functions/` (one job per file, as the rules ask): a function whose EVERY reference in the project sits in bridge code — `el.call('rteSetup', Quill)` in `onBridgeMount` — or in another function sanctioned this way (transitively) is not flagged either. One reference anywhere else — a component, a page, a non-bridge handler (the host's PARENT included), `onRender`, the module scope of a function file, a `{{ key | name }}` pipe, `context.functions.name`, the name passed on as a string — and it is flagged as before. A name built at runtime (`'rte' + kind`) is the one reference the audit cannot see.

**Owned nodes — anywhere in the code.** FA504–FA510 and FA512 also accept DOM work on nodes DOMQL never owns, wherever the code sits (a non-bridge handler, a function called from a plain field):

- a bridged library's nodes, reached from its instance — `el.bridge`, or a `scope` key that bridge code sets to the instance it constructs (`el.scope.quill = new Quill(node, …)`) and that nothing else ever sets to anything but a literal. `this.scope.quill.getModule('toolbar').container.querySelectorAll('button')` → `b.setAttribute('tabindex', …)` passes;
- a parsed document and every node reached from it — `new DOMParser().parseFromString(...)`, `document.implementation.createHTMLDocument(...)` / `createDocument(...)`, a detached `createElement('template')`. A recursive walker over pasted HTML passes, through local functions that are only ever called with such nodes.

The audit follows each value through the file's own bindings (`const` / `let` and their assignments, `for … of`, array-callback items, the parameters of local functions). Still flagged:

- a live page node: a global lookup (`document.querySelector`, also FA501), `this.node` / `el.node`, the event's `e.target`, the parameter of an exported function (its caller is elsewhere);
- a step up or sideways out of the library's tree — `parentNode`, `closest()`, `ownerDocument`, the siblings of its nodes, `getRootNode()` (a parsed document's nodes may go in any direction);
- a `scope` key that other code also sets to a live node — it is no handle;
- a local walker that is ALSO called with a live node;
- every node of an origin once one of them is inserted into the live page (`appendChild`, `append`, `replaceWith`, `adoptNode`, …) — the sanction ends for that whole origin in the file — and a live node moved INTO a parsed document;
- FA508–FA510 with a live node as an argument (each node argument must be owned too);
- FA503 (`addEventListener`) on an owned node outside bridge code: such a listener has no destroy hook. FA501, FA502 and FA511 never accept an owned receiver.

Not seen: an owned node handed to a function in another file and inserted there, and a library method that returns a live-page node. Keep such code in the bridge.

#### FA513 — Never call `window.update(...)` / `document.update(...)`

`update()` is a DOMQL element method, not a `window`/`document` method.
Calling it on the global object throws at runtime.

```js
// ❌ Never
window.update({ onScroll })

// ✅ Declarative (preferred) — declare on the page/root
export const main = {
  onScroll: (e, el, s) => { /* ... */ }
}

// ✅ Window-level listener owned by DOMQL — when the
//    event never reaches the element itself; raw addEventListener stays FA503
export const Toolbar = {
  onWindowScroll: { passive: true, handler: (e, el, s) => { /* ... */ } }
}
```

#### FA514 — Never use module-side-effect bridges

```js
// ❌ Never — frank strips top-level side effects
window.__myProjectInit = initFunction
// later in handler:
window.__myProjectInit?.()

// ✅ Use a bare reference; frank will rewrite to __scope.initFunction
//   and resolve via globalScope
initFunction()
```

### Secrets (FA906) — never in any project file

#### FA906 — Never hardcode a secret

Everything in a project is public sooner or later: `smbls push` publishes it, `smbls build` bundles it into files every visitor downloads (the pre-boot `fetch.early.script` module included), and the repository keeps every version. frank-audit (after 3.14.782) reports a likely secret in **every** project file — JS and the other text files (JSON, HTML, Markdown, YAML, …), pre-boot code, orphans, `files/` manifests and comments; not dotfiles such as `.env`, where a local secret belongs:

- known key formats — AWS access key ids (`AKIA…`), GitHub tokens (`ghp_…`, `gho_…`, `github_pat_…`), live Stripe / Symbols secret keys (`sk_live_…`, `rk_live_…`), Slack (`xox…`), Google API keys (`AIza…`), npm (`npm_…`), Supabase secret keys (`sb_secret_…`) and `service_role` JWTs, SendGrid, Anthropic and OpenAI keys, PEM private key blocks — confidence high;
- a password in a URL (`scheme://user:password@host`; a local host or a placeholder does not hit) — high;
- a string of at least 20 characters with at least 3.5 bits of entropy per character, assigned to a secret-shaped name (`secret`, `token`, `password`, `apiKey`, `privateKey`, `clientSecret`, `Authorization: 'Bearer …'`) — medium. A name about the secret (`tokenLabel`, `passwordField`, `tokenStorageKey`) does not hit; in test code only the known formats report.

Public by design, never a hit: a Supabase anon key (JWT role `anon`) and publishable key (`sb_publishable_…`), a Stripe publishable key (`pk_live_…` / `pk_test_…`), a Firebase web config `apiKey` (beside `authDomain` / `projectId` / `appId`), a Symbols project key (`pr_…`), a Mapbox public token (`pk.eyJ…`), a Cloudflare Web Analytics beacon token. A finding never prints the value: the first 4 characters and the length (`AKIA…, 20 chars`).

```js
// ❌ Never — published with the project, bundled for every visitor
export default { fetch: { adapter: 'rest', url, headers: { apikey: '<a service_role key>' } } }

// ✅ The browser carries only a public key; the secret stays on the server
export default { fetch: { adapter: 'rest', url, headers: { apikey: '<the publishable / anon key>' } } }
```

What to do: rotate the key at its provider (it is compromised once pushed, even if the line goes), then keep it server-side — a server secret or a deploy-time variable the server reads. `config.js` is published: never a place for a secret. A value that is public by design and still hits: `// frank-allow FA906` on the line. Never auto-fixed.

---

## Frank's automatic rewrites (informational — you can rely on these)

Phase 2 framework patches recover several patterns AT JSON-GENERATION time.
You don't need to anticipate them, but understanding them helps explain
audit warnings and bundle output:

- `Promise.resolve().then(() => __toESM(require_X(), [n]))` → `import('<pkg>')`
- `Promise.resolve().then(() => (init_X(), Y_exports))` → `import('<pkg>')`
  (init/exports identifiers vary — multi-entry ESM packages)
- Bundle-comment / inline-tag scan maps esbuild identifiers to package
  names from `// node_modules/<pkg>/...` comments AND inline tags
  `__esm({"node_modules/<pkg>/..."() {...}})` and
  `__esm({"stub-external:<pkg>"() {...}})`.
- `scopeRewriter` rewrites bare references to `__scope.X` and chains
  `el.scope` → `context.globalScope` via prototype.
- No-param arrow → `el` injection at rewrite time (so `el.scope` is
  reachable even when source declares `() => ...`).
- `async` modifier preserved when arrow→function conversion happens for
  globalScope helpers calling peer keys.
- A helper promoted into `globalScope` reads its peers through a scope
  derived from its receiver (`const __peers = …` at the top of the emitted
  body): called on a scope (`el.scope.fn()`, `__scope.fn()`) it reads that
  scope; handed the ELEMENT (`sibling.call(this)` from a `functions/*`
  export) it reads `el.scope`, then `context.globalScope`. So a
  `functions/*` export may pass its element on to a sibling export that
  reads `this.state` and module helpers — the promoted copy no longer reads
  those helpers off the element (`this._helper is not a function`).
- A top-level ARROW export in `functions/` or `methods/` whose emitted body
  reads `this` (frank's own `__scope` preamble for a free variable or a
  module-state write does) is emitted as a `function` expression, so the
  element `el.call` passes as `this` reaches it. An arrow cannot take a
  receiver: before this, such an entry read `{}` as its scope in every
  published consumer (`Cannot set properties of undefined`). Write
  `functions/*` exports as `function` declarations anyway (Rule 8) — a
  module-level arrow's own `this` is `undefined`, and esbuild compiles a
  source `this` there to `void 0`.
- `new URL('<relative path>', import.meta.url)` naming a project file, in
  code that runs while the project loads (a font `url`, a `scope` image):
  `smbls push` uploads the file (or reuses the same file already on the
  platform) and publishes its URL; `smbls frank to-json` inlines a `data:`
  URL. `"frank": { "importMetaUrls": "all" }` in `symbols.json` also
  resolves calls inside functions and `app.js`.
- A package `dependencies.js` declares but `node_modules` lacks is stubbed
  while frank builds; its `import('<pkg>')` is published for the browser
  to load. It need not be installed for push.
- A literal `import('@symbo-ls/<lib>/<bag>/<file>.js')` in a function body
  becomes a facade that hands back exactly that module's exports, read from
  the library's registered bag — only when frank can prove the bag carries
  them; otherwise the publish is refused
  (`unprovable-library-subpath-import`, see FRAMEWORK.md → Publish refusals
  and emission findings).
- `setTimeout` / `queueMicrotask` stubs in the serialization scanner now
  swallow async user-code rejections (won't crash frank).
- The free-variable scanner no longer false-positives on object-literal
  *keys* (`{ add: fn }` — the key `add` used to get misclassified as a free
  variable), on regex-literal flag characters (`/foo/gi` — the flags used to
  read as bare identifiers), or on free variables referenced from inside a
  nested arrow/function expression (those are now detected AND correctly
  rewritten, not just detected). It also never synthesizes an `el` parameter
  for a zero-arg `functions/*` export — those are invoked via
  `el.call('fn')` → `fn.call(element)`, so `this` already IS the element at
  any arity; injecting an `el` param there used to produce `undefined` at
  runtime and could collide with a pre-existing `const el = this` in the
  source.

These cover *many* of the historical FA206-class violations automatically,
but generating dynamic imports up front (FA206) avoids the round-trip and
keeps local-dev parity with prod.

---

## Quick reference — placement decision

| Pattern | Where it goes |
|---|---|
| Mutable state (`let`/`var`) referenced by handlers | `globalScope.js` |
| Function helper used by 2+ files | `globalScope.js` (or `functions/` if invoked via `el.call`) |
| Constant used by 2+ files | `globalScope.js` |
| Constant used by 1 component | `scope: { X }` on that component |
| Factory closure variable | `scope: { X }` on the returned object |
| Single-use helper inside one component | inline as a method on the component, or `scope: { fn }` |
| Nested helper inside `onRender`/`onClick`/etc. | `const X = () => {}` — never `function X () {}` (FA207 — not audited) |
| NPM package used inside a handler | dynamic `await import('pkg')` inside the handler (FA206) |
| Helpers in `globalScope.js` that need shared config | inline private copies with `_` prefix (FA208) |
| Runtime importmap entry | `dependencies.js` — runtime-only (FA209) |
| Build-time tool (e.g. freestyler) | NEVER `dependencies.js` (FA209) |

---

## Generation checklist — verify before emitting code

When `generate_component` / `generate_page` produces code, OR when
hand-writing a Symbols project file, verify ALL of:

1. ✅ **No top-level `import { X } from 'npmpkg'`** for runtime-only deps —
   must be dynamic `await import('npmpkg')` inside the handler. (FA206)
2. ✅ **No sync `require('X')`** anywhere — always async `import()`. (FA206)
3. ✅ **No module-scope `const`/`let`/helpers** read by exported handlers.
   frank hoists an environment-independent one (`const SCALE = 1.25`) into the
   project's ONE shared `globalScope` under its own name, so it publishes —
   but a same-name declaration in another file or an element `scope` key
   collides with it. Use `scope: { X }` (one component), `globalScope.js`
   (several files) or a local inside the `functions/` export. (Rule 33,
   FA201–205; `--rule FA211` checks the rest)
4. ✅ **Nested helper functions inside lifecycle methods use `const X = () => {}`** —
   never `function X () {}`. (FA207 — not audited: esbuild hoists the declaration)
5. ✅ **HTML attributes are flat props** (`placeholder`, `type`, etc.), NOT
   in `attr: {}`. (FA105)
6. ✅ **Reactive prop functions take `(el, s)`** — never destructured
   `({state})`. (FA106)
7. ✅ **Function access via `el.call('fn')` / `this.call('fn')`** — no
   inter-file imports outside the allow-list. (FA001)
8. ✅ **`extends:` only when key name differs** from the extended component
   (use key-name match + `_N` suffix for multi-instance).
9. ✅ **All values use DS tokens** — no raw px/hex/rgba. (FA301–304) For fixed UI dimensions (avatars, icons, hairlines) prefer `sizes` tokens (`'avatarMd'`, `'iconLg'`, `'hairline'`) over raw px. If the project has `designSystem/sizes.js`, FA304 suggests the matching sizes token automatically.
10. ✅ **No `window.update(...)`, no `document.update(...)`, no
    `window.__projectInit = ...`** module-side-effect bridges. (FA513, FA514)
11. ✅ **`dependencies.js` lists only runtime dynamic-import targets** —
    never build-time tools. (FA209)
12. ✅ **`globalScope.js` helpers do NOT cross-import from peer module
    files** — inline private helpers with `_` prefix. (FA208)
13. ✅ **Bypass-mode / mock-auth handlers guard `el.node` and
    `s.parent`/`s.root`**. (FA210)
14. ✅ **No secret in any file** — no API key, token, private key or
    password; only public keys (anon / publishable) reach the browser.
    (FA906)

---

## Checklist before committing

1. **No imports between sibling project files** outside the allow-list (`index.js`, `context.js`, `app.js`, `dependencies.js`, `sharedLibraries.js`).
2. **No `let` / `var` at module scope** in component / page / snippet files. (Mutable state lives in `globalScope.js`.)
3. **No module-scope `const` or helper referenced by handlers** — `scope: { X }`, `globalScope.js` or a local inside the function (Rule 33; `--rule FA211` lists them).
4. **No `el.props.X`, `el.on.event`, `props: {}`, `on: {}`, `attr: { placeholder }`, or `({ props, state })` signatures.** All flattened.
5. **Every sub-folder `index.js` re-exports every sibling file.**
6. **`components/index.js` uses `export *`, never `export * as`.**
7. **No nested `function name () {}` inside handlers** — use `const x = () => {}` (FA207, not audited).
8. **No `window.update(...)`, `document.update(...)`, or `window.__projectInit = ...` bridges** (FA513, FA514).
9. **`dependencies.js` contains only runtime dynamic-import targets** (FA209).
10. **`globalScope.js` does not cross-import from peer modules** (FA208).
11. **No secret in any project file** — keys and tokens live server-side; rotate one that was pushed (FA906).
12. **Run `smbls frank-audit`** to see findings. Run `smbls frank-audit --fix` to apply safe auto-fixes; the fixer verifies against `frank.toJSON` after every risky change and rolls back regressions. Run with `--strict` if you want CI to fail on high-confidence critical findings.

If your project ships and a handler renders the wrong value in prod but the right value locally, the cause is almost always a frankability rule violation in this list. Frank's bundle-time fixer recovers many of these automatically — frank-audit is the source-level pass that prevents the bug from being committed in the first place.
