# Common Mistakes — Wrong vs Correct DOMQL Patterns

This is a zero-tolerance reference. Every pattern in the "Wrong" column is FORBIDDEN. The audit tool catches all of them. There is no concept of "known debt" — every violation must be fixed to 100%.

> DOMQL is signal-based with a flat element API. Nested access patterns (`el.props.X`, `el.on.X`, `props: {}`, `on: {}`, `({ props })` destructuring) are FORBIDDEN. Reactive prop functions are `(el, s)` only.

---

## 0. ⚠️ CRITICAL — Lowercase keys NEVER render (#1 cause of "missing content")

**Lowercase top-level child keys are FILTERED OUT of the child-creation loop entirely** by `packages/element/src/create.js → createChildren` (gates on `firstChar < 65 || firstChar > 90`). So a lowercase key never renders, regardless of whether it happens to match an HTML tag name. This is the #1 root cause of "my content isn't showing up."

```js
// ❌ Lowercase — never renders. Silently invisible.
export const Card = {
  h1:     { text: '{{ heading | polyglot }}' },     // never appears
  nav:    { children: [...] },                       // never appears
  form:   { Input: {...} },                          // never appears
  hgroup: { ... },                                   // never appears
  group:  { ... },                                   // never appears
  div:    { text: '...' }                            // never appears
}

// ✅ PascalCase — always renders. Tag auto-detected from key.
export const Card = {
  H1:     { text: '{{ heading | polyglot }}' },     // <h1>
  Nav:    { children: [...] },                       // <nav>
  Form:   { Input: {...} },                          // <form>
  Hgroup: { ... },                                   // <hgroup>
  // (etc — Article, Section, Aside, Header, Footer, Main all auto-detect)
}
```

**Audit grep:** `grep -nE '^\s+[a-z][a-zA-Z]*:\s*\{' symbols/components/*.js` — every match is a missing-content bug.

---

## 1. Colors — use design system tokens, never hex/rgb

```js
// ❌ WRONG — raw hex values
color: '#202124',  background: '#f1f3f4',  borderColor: '#dadce0'

// ✅ CORRECT — named tokens from designSystem.color
color: 'text',  background: 'headerBg',  borderColor: 'border'
```

A token you use but never define is dropped with a console warning, also when its name is a CSS colour (`color: 'highlight'` with no `highlight` in the palette paints nothing, not the browser's selection blue). Define it in `designSystem/color.js`. Only a system colour in spec spelling (`Highlight`) or inside `'@media (forced-colors: active)'` passes through (DESIGN_SYSTEM.md → color).

---

## 2. CSS — flatten at root level, never use `style: {}` wrapper

```js
// ❌ WRONG — CSS inside style: {} block
FileName: {
  tag: 'input',
  style: { fontSize: '16px', border: 'none', color: '#202124' }
}

// ✅ CORRECT — CSS flat as props
FileName: {
  tag: 'input',
  fontSize: 'A',  border: 'none',  color: 'text'
}
```

---

## 3. Spacing — use design system tokens, never raw px

```js
// ❌ WRONG — raw pixel values
padding: '4px 10px',  height: '30px',  width: '1px',  gap: '4px'

// ✅ CORRECT — spacing tokens
padding: 'X Y',  height: 'B',  borderLeft: '1px solid border',  gap: 'X'
```

---

## 4. Icons — use Icon component + `designSystem/icons`, never inline HTML, never inline SVG (Rule 29 / Rule 62 — CRITICAL)

`html: '<svg ...>'` for icons is **BANNED**. It bypasses the design system, breaks `currentColor` theme resolution, breaks Brender SSR hydration (the #1 publish-time failure), kills sprite deduping, and makes `@dark` icon swaps impossible.

```js
// ❌ BANNED — inline SVG via html: (Rule 62 — critical)
Logo:    { html: '<svg viewBox="0 0 24 24"><path d="M5 5h10"/></svg>' }

// ❌ BANNED — tag: 'svg' inline component
LogoSvg: { tag: 'svg', attr: { viewBox: '0 0 24 24' }, Path: { tag: 'path' } }

// ❌ BANNED — extends: 'Svg' with html: SVG markup (Svg is for backgrounds, NOT icons)
Logo:    { extends: 'Svg', html: '<path d="..."/>' }

// ❌ BANNED — inline HTML strings for "icon-like" content
BtnBold:     { extends: 'ToolbarBtn', html: '<b>B</b>' }
BtnColorRed: { html: '<span style="color:#d93025;font-weight:bold">A</span>' }

// ✅ CORRECT — Icon component referencing designSystem/icons by name
Logo:        { extends: 'Icon', icon: 'brandLogo' }
CloseBtn:    { extends: 'Icon', icon: 'close' }
BtnBold:     { extends: 'ToolbarBtn', Icon: { extends: 'Icon', icon: 'bold', width: 'A', height: 'A' } }
BtnColorRed: { extends: 'ToolbarBtn', color: 'danger', Icon: { extends: 'Icon', icon: 'colorA', width: 'A', height: 'A' } }

// designSystem/icons.js — every SVG, no exceptions, lives here:
export default {
  brandLogo: '<svg width="24" height="24" viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg"><path fill="currentColor" d="M5.47...Z"/></svg>',
  close:     '<svg width="24" height="24" viewBox="0 0 24 24"><path d="M18 6L6 18M6 6l12 12"/></svg>',
  bold:      '<svg width="24" height="24" viewBox="0 0 24 24"><path d="..."/></svg>',
  colorA:    '<svg width="24" height="24" viewBox="0 0 24 24"><path d="..."/></svg>'
}
```

**Auto-fix when you find an inline SVG:** lift the markup into `designSystem/icons.js` under a semantic name, replace the offending body with `{ extends: 'Icon', icon: '<name>' }`, re-audit.

---

## 5. Select options — use children + childExtends, never raw HTML

```js
// ❌ WRONG — raw html string of option tags
FontSizeSelect: {
  html: '<option value="12">12</option><option value="13" selected>13</option>...'
}

// ✅ CORRECT — declarative children with state
FontSizeSelect: {
  children: [10, 11, 12, 13, 14, 16, 18, 20, 24, 28, 32].map(sz => ({
    label: String(sz), value: String(sz)
  })),
  childrenAs: 'state',
  childExtends: 'FontSizeOption',
}
```

---

## 6. Grids/tables — declarative DOMQL, never `document.createElement`

```js
// ❌ WRONG — imperative DOM building
GridWrapper: {
  onRender: (el) => {
    const table = document.createElement('table')
    const th = document.createElement('th')
    th.textContent = colLabel(c)
    headRow.appendChild(th)
    // ... hundreds of lines of imperative DOM
    document.getElementById(`cell-${r}-${c}`)?.querySelector('input')?.focus()
  }
}

// ✅ CORRECT — fully declarative DOMQL
BodyRows: {
  children: (el) => {
    const rs = el.getRootState()
    return rs.grid.map((row, r) => ({ cells: row.map((v, c) => ({ v, r, c })) }))
  },
  childrenAs: 'state',
  childExtends: 'SpreadsheetRow',
}

SpreadsheetCell: {
  CellInput: {
    value: (el, s) => s.v,
    onFocus: (e, el, s) => el.call('selectCell', { r: s.r, c: s.c }),
  }
}
```

---

## 7. Dynamic text — reactive `text:` prop, never polling with `el.node.textContent`

```js
// ❌ WRONG — setInterval polling with el.node.textContent
CellLabel: {
  onRender: (el) => {
    setInterval(() => {
      el.node.textContent = colLabel(rs.sel.c) + (rs.sel.r + 1)
    }, 50)
  }
}

// ✅ CORRECT — reactive text prop
CellLabel: {
  text: (el) => {
    const rs = el.getRootState()
    return rs ? el.call('colLabel', rs.sel.c) + (rs.sel.r + 1) : 'A1'
  }
}
```

---

## 8. Input value — reactive `value:` prop, never polling with `el.node.value`

```js
// ❌ WRONG — setInterval writing el.node.value
FormulaInput: {
  onRender: (el) => {
    setInterval(() => {
      if (document.activeElement !== el.node) return
      el.node.value = rs.formulaBarValue
    }, 60)
  }
}

// ✅ CORRECT — reactive value prop
FormulaInput: {
  value: (el) => el.getRootState()?.formulaBarValue || '',
}
```

---

## 9. State — use `s` directly with `childrenAs: 'state'`, never `el.parent.state`

```js
// ❌ WRONG — parent state traversal
value: (el) => el.parent.state.v,
onFocus: (e, el) => el.call('selectCell', { r: el.parent.state.r, c: el.parent.state.c })

// ✅ CORRECT — s inherited automatically via childrenAs: 'state'
value: (el, s) => s.v,
onFocus: (e, el, s) => el.call('selectCell', { r: s.r, c: s.c })
```

---

## 9b. Prefer `childrenAs: 'state'` over `state: 'key'` when the child should be reusable

`state: 'key'` (narrow scope by binding to a parent-state subtree) is **valid** — not a violation. But for **reusability**, `childrenAs: 'state'` is the preferred form. The child reads its own `s.field` without coupling to a specific parent-state shape, so the same component works across any list whose items match the shape it consumes.

```js
// ✅ Preferred for reusability — TeamItem is decoupled from parent state shape
export const TeamList = {
  state: { members: [] },
  childExtends: 'TeamItem',
  children:     (el, s) => s.members,
  childrenAs:   'state'
}
export const TeamItem = {
  Title: { text: (el, s) => s.name }       // works for any `{ name, ... }` list
}

// ✅ Also valid — `state: 'key'` narrows scope; pick this when the child won't be reused
//   elsewhere AND you want the parent's state subtree to BE the child's state directly.
export const TeamList = {
  state: 'members',
  children: (el, s) => s,
  childExtends: 'TeamItem'
}
export const TeamItem = {
  state: true,                              // required: opt into receiving the narrowed state
  Title: { text: (el, s) => s.name }
}
```

Rule of thumb: if `TeamItem` could be useful inside `MemberList`, `BoardMembers`, or `ContributorList` too — use `childrenAs: 'state'`. If it's a one-off bound to this exact list's exact shape — either form works; use `state: 'key'` if you prefer narrower scope.

---

## 10. Event handlers — correct signature for root vs local state

```js
// ❌ WRONG — s is local state, not root — breaks for global updates
onInput: (e, el, s) => s.update({ filename: e.target.value })

// ✅ CORRECT — el.getRootState() for global state, s for local inherited state
onInput: (e, el) => el.getRootState().update({ filename: e.target.value })
onBlur: (e, el, s) => el.call('commitEdit', { r: s.r, c: s.c, val: e.target.value })
```

---

## 11. Rich text — DOMQL children with tokens, never inline `style=`

```js
// ❌ WRONG — html string with inline style
PoweredBy: { html: 'Built with <strong style="color:#1a73e8">Symbols</strong>' }

// ✅ CORRECT — DOMQL children with token colors
PoweredBy: {
  flow: 'x',
  gap: 'X',
  Prefix: { text: 'Built with' },
  Sym: { tag: 'strong', color: 'accent', text: 'Symbols' },
  Ver: { tag: 'span', text: ' · smbls@latest' },
}
```

---

## 12. Token alignment — aligned elements must share `fontSize`

Spacing tokens are em-based. Mixed `fontSize` on siblings causes the same token to resolve to different px values.

```js
// ❌ WRONG — mixed fontSize, E resolves differently
ColHeaderCell: { fontSize: 'Z1', width: 'E', ... }
SpreadsheetCell: { fontSize: 'Z2', width: 'E', ... }  // wider than header!

// ✅ CORRECT — all grid elements share the same fontSize
ColHeaderCell:   { fontSize: 'Z1', width: 'E', ... }
SpreadsheetCell: { fontSize: 'Z1', width: 'E', ... }
RowNumberCell:   { fontSize: 'Z1', width: 'C', ... }
CornerCell:      { fontSize: 'Z1', width: 'C', ... }
```

---

## 13. Design system keys — ALWAYS lowercase, never UPPERCASE

```js
// ❌ WRONG — UPPERCASE keys are deprecated and banned
import { TYPOGRAPHY, SPACING } from '@symbo.ls/scratch'
const { COLOR, THEME } = context.designSystem
set({ COLOR: { blue: '#00f' }, TYPOGRAPHY: { base: 16 } })

// ✅ CORRECT — lowercase keys only
import { typography, spacing } from '@symbo.ls/scratch'
const { color, theme } = context.designSystem
set({ color: { blue: '#00f' }, typography: { base: 16 } })
```

---

## 14. Navigation — use `el.router()` with root element, never `window.location`

```js
// ❌ WRONG — bypasses SPA routing
onClick: () => { window.location.href = '/' }
onClick: () => { window.location.assign('/dashboard') }

// ❌ WRONG — el is a leaf/button, has no routes — throws "Cannot read properties of undefined"
onClick: (e, el) => el.router('/')
onClick: (e, el) => el.router('/', el)

// ✅ CORRECT — pass root element that holds route map
onClick: (e, el) => el.router('/', el.getRoot())
onClick: (e, el) => el.router('/dashboard', el.getRoot())
```

`el.getRoot()` returns the DOMQL root element which holds the `routes` map. Passing any other element causes a runtime error.

---

## 15. Links — use `extends: 'Link'` with `href` as prop, never `attr: { href }`

```js
// ❌ WRONG — href in attrs
AboutLink: { extends: 'Link', attr: { href: '/about' } }

// ❌ WRONG — no Link component
AboutLink: { tag: 'a', attr: { href: '/about' } }

// ✅ CORRECT — Link component with href as prop
AboutLink: { extends: 'Link', href: '/about', text: 'About' }
```

---

## 16. Animated elements — use `opacity + pointerEvents`, never `show` for transitions

`show: false` sets `display: none`, which cuts CSS transitions instantly. Elements that animate in/out must stay in the DOM.

```js
// ❌ WRONG — show removes element from layout, transitions never fire
Dropdown: {
  show: (el, s) => s.root.open,
  transition: 'opacity 0.2s ease',  // Ignored — element is display:none when closed
}

// ✅ CORRECT — element stays in DOM, transitions work
Dropdown: {
  opacity: (el, s) => s.root.open ? '1' : '0',
  pointerEvents: (el, s) => s.root.open ? 'auto' : 'none',
  transition: 'opacity 0.2s ease, transform 0.2s ease',
  transform: (el, s) => s.root.open ? 'translateY(0)' : 'translateY(-6px)',
}
```

Use `show` only for elements that should be fully removed from layout with no animation. For modals, dropdowns, tooltips, drawers — always use the opacity pattern.

### 16b. `animation:` + your own `transform`/`opacity` — know when the last keyframe HOLDS

A finished keyframe that holds an end state (fill mode `forwards`/`both`) sits in the animation origin of the cascade — above every class AND every inline style. `fadeInUp` ends at `translate3d(0,0,0)`; held for life, it erases an element's own `transform: translate(-50%, -50%)` centring (measured: modal panel anchored at the viewport centre, extending right+down).

The framework default (smbls ≥ 3.14.786): an animation whose last keyframe sets only natural values (identity transform, `opacity: 1`) gets `animation-fill-mode: backwards` and RELEASES; one that holds a real end state (`fadeOut`, `scaleInOut`) keeps `both`. Declare `animationFillMode` explicitly whenever the element also owns `transform`/`opacity` — never rely on the default when the two meet.

```js
// ❌ WRONG — entry animation + own transform, fill left to the animation
ModalPanel: {
  position: 'fixed', top: '50%', left: '50%',
  transform: 'translate(-50%, -50%)',
  animation: 'fadeInUp',
}

// ✅ CORRECT — say which state wins after the animation ends
ModalPanel: {
  position: 'fixed', top: '50%', left: '50%',
  transform: 'translate(-50%, -50%)',
  animation: 'fadeInUp',
  animationFillMode: 'backwards',  // release: the element's own transform returns
}
```

---

## 17. CSS selectors — nest media and pseudo, never chain into one string

```js
// ❌ WRONG — chained selector string
'@dark :hover': { background: 'blue' }
'@mobileL :focus': { outline: 'none' }

// ✅ CORRECT — nested objects
'@dark': { ':hover': { background: 'blue' } }
'@mobileL': { ':focus': { outline: 'none' } }
```

---

## 17b. Never nest a child-component key inside a pseudo/media/theme block

A PascalCase key inside `:hover` / `@dark` / `@mobileL` / etc. is not a selector fragment — it's a child-component reference, and it belongs at the element's own top level, not inside a CSS block. The engine detects and drops it (dev-only console warning) rather than emitting a dead rule that can never match:

```js
// ❌ WRONG — Add is a child key, not a valid selector; dropped with a warning
Toolbar: { ':hover': { Add: { opacity: 1 } } }

// ✅ CORRECT — style the child directly, on its own element
Toolbar: { Add: { opacity: 0, ':hover &': { opacity: 1 } } }
```

See SYNTAX.md → "Pseudo-Classes and Pseudo-Elements" for the full rule + the `-webkit-` vendor-twin behavior for `backdropFilter` / `userSelect`.

---

## 18. Colors — define once, shade with modifiers, not Tailwind-style palettes

```js
// ❌ WRONG — multiple shade definitions
color: {
  blue50: '#eff6ff', blue100: '#dbeafe', blue200: '#bfdbfe',
  blue300: '#93c5fd', blue400: '#60a5fa', blue500: '#3b82f6',
}

// ✅ CORRECT — single base, use modifiers in components
color: { blue: '#0474f2' }
// Then: 'blue.7' (opacity), 'blue+20' (lighten), 'blue-30' (darken)
```

---

## 19. Flat access — `el.props.X` and `el.on.X` are FORBIDDEN

```js
// ❌ WRONG — nested access (FORBIDDEN)
text: (el, s) => el.props.label
isActive: (el, s) => el.props.src === s.src
onClick: (e, el) => el.on.click(e)

// ❌ WRONG — destructured signature (FORBIDDEN)
text: ({ props }) => props.label
text: ({ state }) => state.label
isActive: ({ key, state }) => state.active === key

// ✅ CORRECT — flat element API
text: (el, s) => el.label                  // (or directly s.label / via state)
isActive: (el, s) => el.src === s.src
onClick: (e, el, s) => s.update({ open: true })

// ✅ CORRECT — reactive prop signature is (el, s) or (el, s, ctx)
text: (el, s) => s.label
isActive: (el, s) => s.active === el.key   // el.key, not destructured key
```

---

## 20. Event handlers — flat top-level only, NEVER `on: {}`

```js
// ❌ WRONG — on: {} wrapper (FORBIDDEN)
{
  on: {
    click: (e, el, s) => s.update({ x: 1 }),
    init:  (el, s) => {},
    render: (el, s) => {}
  }
}

// ✅ CORRECT — flat top-level
{
  onClick: (e, el, s) => s.update({ x: 1 }),
  onInit:  (el, s) => {},
  onRender: (el, s) => {}
}
```

---

## 21. Props — flat on the element, NEVER `props: {}` wrapper

```js
// ❌ WRONG — props wrapper (FORBIDDEN)
export const Button = {
  extends: 'Link',
  props: { color: 'mediumBlue', text: 'Submit' }
}

// ✅ CORRECT — flat
export const Button = {
  extends: 'Link',
  color: 'mediumBlue',
  text: 'Submit'
}
```

---

## 22. Data fetching — declarative `fetch:` prop, NEVER `window.fetch` in components

```js
// ❌ WRONG — raw fetch in component
ArticlesList: {
  state: { articles: [] },
  onRender: async (el, s) => {
    const r = await fetch('/api/articles')
    s.update({ articles: await r.json() })
  }
}

// ❌ WRONG — useEffect-style imperative loading
ArticlesList: {
  onInit: async (el, s) => {
    s.update({ articles: await axios.get('/api/articles').then(r => r.data) })
  }
}

// ✅ CORRECT — declarative fetch (caching, dedup, retry, refetch-on-focus all built in)
ArticlesList: {
  state: 'articles',
  fetch: { from: 'articles', cache: '5m', limit: 20, order: { by: 'created_at', asc: false } },
  children: (el, s) => s,
  childExtends: 'ArticleCard',
  childrenAs: 'state'
}

// ✅ CORRECT — RPC + transform
ContentPage: {
  state: { featured: null, items: [] },
  fetch: {
    method: 'rpc', from: 'get_content_rows', params: { p_table: 'videos' },
    transform: (data) => ({ featured: data.find(v => v.is_featured), items: data.filter(v => !v.is_featured) })
  }
}
```

Configure the adapter once in `config.js`: `fetch: { adapter: 'rest' | 'local' | <a registered name>, ... }` (`db` is not a config key).

---

## 23. Translations — polyglot only, NEVER hardcoded user-facing strings

```js
// ❌ WRONG — hardcoded English
SearchInput: { placeholder: 'Search destinations' }
WelcomeBanner: { text: 'Welcome to our app' }
Submit: { text: 'Submit' }

// ❌ WRONG — manual ternary on lang (this is what polyglot does for you)
SearchInput: { placeholder: (el, s) => s.root.lang === 'ka' ? 'ძიება' : 'Search' }

// ✅ CORRECT — polyglot template (resolved by replaceLiteralsWithObjectFields, reactive)
SearchInput: { placeholder: '{{ searchDestinations | polyglot }}' }
WelcomeBanner: { text: '{{ welcome | polyglot }}' }
Submit: { text: '{{ submit | polyglot }}' }

// ✅ CORRECT — el.call('polyglot', key) — imperative lookup (NOT reactive)
{ text: (el) => el.call('polyglot', 'hello') }

// ✅ CORRECT — per-language state field (CMS title_en / title_ka)
{ text: '{{ title_ | getLocalStateLang }}' }

// ✅ CORRECT — composed string
{ text: (el, s) => `${el.call('polyglot', 'welcome')}, ${s.user.name}` }

// ⚠️ NOTE: There is no `t` or `tr` function — use `polyglot`. Reactivity comes from
// the `{{ key | polyglot }}` template-literal mechanism, not a separate function.

// ✅ CORRECT — language switcher
{ extends: 'Button', text: 'KA', onClick: (e, el) => el.call('setLang', 'ka') }
```

Configure once in context: `context.polyglot = { defaultLang, languages, translations }` and `context.functions = { ...context.functions, ...polyglotFunctions }`.

---

## 24. SEO metadata — @symbo.ls/helmet only, NEVER `document.title` writes

```js
// ❌ WRONG — direct document.title manipulation
ProductPage: {
  onRender: (el, s) => { document.title = s.product.name }
}

// ❌ WRONG — manual <head> tag injection
SearchPage: {
  onInit: (el) => {
    const meta = document.createElement('meta')
    meta.setAttribute('name', 'description')
    meta.setAttribute('content', 'Search results')
    document.head.appendChild(meta)
  }
}

// ✅ CORRECT — page-level metadata (also works in brender SSR)
export const product = {
  metadata: (el, s) => ({
    title: s.product.name,
    description: s.product.description,
    'og:image': s.product.image
  })
}

// ✅ CORRECT — per-property functions
export const profile = {
  metadata: {
    title: (el, s) => `${s.user.name} — My App`,
    description: (el, s) => s.user.bio,
    'og:image': '/default-avatar.png'
  }
}
```

---

## 25. Theme — `changeGlobalTheme()`, NEVER `data-theme` writes from project code

```js
// ❌ WRONG — bypasses framework theme machinery
ThemeToggle: {
  onClick: () => {
    document.documentElement.setAttribute('data-theme',
      document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark')
  }
}

// ❌ WRONG — reading prefers-color-scheme manually
onInit: (el) => {
  if (matchMedia('(prefers-color-scheme: dark)').matches) {
    document.documentElement.setAttribute('data-theme', 'dark')
  }
}

// ❌ WRONG — storing globalTheme in root state
state: { globalTheme: 'dark' }

// ✅ CORRECT — changeGlobalTheme handles attribute + CSS vars (NOT persistence — that's the project's job)
// Wrap in a registered project function so it's import-safe across frank serialization.

// functions/switchTheme.js
import { changeGlobalTheme } from 'smbls'
export function switchTheme () {
  const next = this.context.globalTheme === 'dark' ? 'light' : 'dark'
  changeGlobalTheme(next, this.context.designSystem)              // 2nd arg = optional targetConfig
  try { (this.context.window || window).localStorage.setItem('my-app-theme', next) } catch (e) {}
}

// components/ThemeToggle.js
ThemeToggle: {
  extends: 'Button',
  onClick: (e, el) => el.call('switchTheme')
}

// ✅ CORRECT — theme-dependent UI via pure CSS
LightLogo: { extends: 'Icon', icon: 'logoLight', '@dark': { display: 'none' } }
DarkLogo: { extends: 'Icon', icon: 'logoDark', display: 'none', '@dark': { display: 'inline-flex' } }
```

---

## 26. Module-level helpers — banned, use `functions/` + `el.call()` or `el.scope`

```js
// ❌ WRONG — variable / helper outside the export: frank hoists both into the project's ONE shared
//    globalScope as TAX_RATE / formatPrice (Rule 33) — a same-name declaration in another file, or an
//    element `scope` key of that name, collides with them
const TAX_RATE = 0.08
const formatPrice = (n) => `$${n.toLocaleString()}`

export const PriceCard = {
  text: (el, s) => formatPrice(s.price * (1 + TAX_RATE))
}

// ✅ CORRECT — register in functions/, call via el.call; its constant lives inside it
// functions/formatPrice.js
export const formatPrice = function formatPrice(amount) {
  const TAX_RATE = 0.08
  return `$${(amount * (1 + TAX_RATE)).toLocaleString()}`
}

// components/PriceCard.js
export const PriceCard = {
  text: (el, s) => el.call('formatPrice', s.price)
}

// ✅ CORRECT — el.scope for shared local instance values
export const FilterPanel = {
  onInit: (el) => { el.scope.debounceTimer = null },
  Input: {
    onInput: (e, el, s) => {
      clearTimeout(el.scope.debounceTimer)
      el.scope.debounceTimer = setTimeout(() => s.update({ q: e.target.value }), 200)
    }
  }
}
```

---

## 27. `extends: 'Flex'` removed — replace with `flow:` (catastrophic if forgotten)

```js
// ❌❌ CATASTROPHIC — extends: 'Flex' removed but flow: not added → element collapses to block div
Container: { padding: 'C', maxWidth: 'K' }   // BROKEN! children stack as block

// ✅ CORRECT — always replace with flow:
Container: { flow: 'y', padding: 'C', maxWidth: 'K' }
Row: { flow: 'x', gap: 'A', align: 'center center' }

// ❌ WRONG — extends Flex/Box/Text are redundant and slower (extra merge step)
Card: { extends: 'Box', padding: 'B' }       // Every element is already a Box
Tag:  { extends: 'Text', text: 'NEW' }        // Any element with text: is already Text

// ✅ CORRECT
Card: { padding: 'B', background: 'white' }
Tag:  { tag: 'span', text: 'NEW', padding: 'X A' }
```

---

## 28. Repeating the same condition across many CSS props — collapse into `isX` + `'.isX'`

When two or more properties depend on the same condition, use the conditional-cases pattern (`isX: (el, s) => …` + `'.isX': {…}`). It's fully reactive — the framework wraps `isX` in `createEffect`, so the block re-applies whenever the state read by the condition changes. Repeating the same ternary across many prop functions is redundant and harder to read.

```js
// ❌ Redundant — same condition repeated across multiple props
export const TabBtn = {
  text:       (el, s) => s.label,
  background: (el, s) => s.root.activeTab === el.key ? 'primary' : 'transparent',
  color:      (el, s) => s.root.activeTab === el.key ? 'white' : 'currentColor',
  fontWeight: (el, s) => s.root.activeTab === el.key ? '600' : '400'
}

// ✅ One condition drives a whole reactive CSS block
export const TabBtn = {
  text: (el, s) => s.label,
  background: 'transparent',
  color: 'currentColor',
  fontWeight: '400',

  isActive: (el, s) => s.root.activeTab === el.key,
  '.isActive': { background: 'primary', color: 'white', fontWeight: '600' }
}

// ✅ '!isX' for the inverse branch
export const Item = {
  isSelected: (el, s) => s.selectedId === el.key,
  '.isSelected': { background: 'primary', color: 'white' },
  '!isSelected': { opacity: 0.6 }
}

// ❌ AVOID — $isX (global cases) does not apply at all in the current runtime, not even once
$isSafari: { paddingTop: 'env(safe-area-inset-top)' }
// ✅ write the condition as a plain reactive prop instead
paddingTop: (el, s) => isSafari(s) ? 'env(safe-area-inset-top)' : undefined
```

**Same gotcha shape for `if:` and animation:** `if:` IS reactive, but it takes the DOM node out of the document and puts the same node back (RULES.md Rule 18), and a CSS transition does not run across that. `hide:` / `show:` (CSS_PROPS_REGISTRY entries) keep the node in the document but set `display: none`, which cuts a transition too. For animated show/hide, use `opacity + pointerEvents` (#16 above).

---

## 29. Imports between project files — banned, reference by string + `el.call`

```js
// ❌ WRONG — direct imports between project files
import { Navbar } from './Navbar.js'
import { findUser } from '../functions/findUser.js'
import { brandColor } from '../designSystem/color.js'

export const Header = {
  Nav: { extends: Navbar },
  text: (el, s) => findUser(s).name,
  color: brandColor
}

// ✅ CORRECT — string-based extends + el.call + token name
export const Header = {
  SiteNav: { extends: 'Navbar' },
  text: (el, s) => el.call('findUser', s).name,
  color: 'brand'
}
```

Only `pages/index.js` is allowed to import siblings — it's the route registry.

---

## 30. `@dark` / `@light` are theme-selector keys, NOT media-query keys

If your `designSystem.media` happens to define `dark` or `light` entries, those entries are **ignored** for `@dark` / `@light` blocks on elements. They always compile to `[data-theme="dark"] &` rules with `!important`, NEVER `@media (prefers-color-scheme: dark)`. (Otherwise the framework would emit invalid `@media [data-theme="…"]` rules.)

To target an actual `prefers-color-scheme` media query, use a different name in `media`:

```js
// designSystem/media.js
export default {
  osDark:  '@media (prefers-color-scheme: dark)',
  osLight: '@media (prefers-color-scheme: light)'
}

// component
Card: {
  background: 'surface',
  '@osDark':  { background: 'surfaceDark' }    // emits a real @media rule
}
```

For runtime theme switching (forced themes / OS-follow), use `@dark` / `@light` — those compile to `[data-theme="dark"] &` and update atomically when `changeGlobalTheme` flips the attribute.

---

## 31. Frank module discovery — files outside the standard slots are INVISIBLE

Frank's bundler discovers code only through these paths (FRAMEWORK.md §9 module-discovery table). Anything else is stripped from the published JSON.

```
state.js, dependencies.js, sharedLibraries.js, config.js,
designSystem/index.js, components/index.js, pages/index.js,
functions/index.js, methods/index.js, snippets/index.js, files/index.js,
workers/<name>.js (module Web Workers; since smbls 3.14.859 / cli 3.14.826)
```

```js
// ❌ Invisible to frank — stripped on publish, ReferenceError at runtime
symbols/lib/format.js
symbols/helpers/api.js
symbols/services/auth.js
symbols/utils/date.js

// ✅ Inside standard slots OR re-exported through them
symbols/functions/format.js
symbols/functions/index.js → export * from './format.js'

// ✅ Files inside subfolders work IF re-exported from the slot index
symbols/functions/helpers/normalize.js
symbols/functions/index.js → export * from './helpers/normalize.js'
```

---

## 32b. A key with `extends` is a role name — never one that misleads

DOMQL extends a child by its key only when the child has no `extends`. So a key that repeats its base is dead weight, and a key WITH `extends` is a role name: right, unless the name misleads.

```js
// ❌ redundant — the key already names the base     // ✅
Navbar: { extends: 'Navbar', padding: 'A' }           Navbar: { padding: 'A' }
Hgroup: { extends: 'Hgroup', gap: '0' }               Hgroup: { gap: '0' }
Card:   { extends: 'Card', padding: 'B' }             Card:   { padding: 'B' }

// ❌ misleading — the key names a DIFFERENT registered component, a tag name,
//    a generic word or a placeholder                 // ✅ a name for the role
Title:  { extends: 'PageHeaderTitle' }                ReportTitle: { extends: 'PageHeaderTitle' }
Header: { extends: 'Navbar' }                         SiteNav: { extends: 'Navbar', tag: 'header' }
Foo:    { extends: 'PriceCard', text: 'Pro' }         ProTier: { extends: 'PriceCard', text: 'Pro' }
```

Rename a misleading key for its role, never to its base: a `data-key` selector or a test may read the key. A tag-name key gives the element its tag when the base sets none — keep it with `tag:` (above). frank-audit FA806 reports each case; `// frank-allow FA806: <why>` keeps a meant one.

**Multiple instances of the same component → suffix with `_N`** (the part before `_` is what auto-extends):

```js
PriceCard_1: { tier: 'starter' }      // both auto-extend PriceCard
PriceCard_2: { tier: 'pro' }
PriceCard_3: { tier: 'enterprise' }
```

**Other `extends` forms:** multi-base composition (`extends: ['Hgroup', 'Form']`) and a nested-child reference (`extends: 'AppShell > Sidebar'`).

A numbered instance (`PriceCard1: { extends: 'PriceCard' }`) is reported too: write `PriceCard_1: {}` — it extends PriceCard by its key.

---

## 33. Duplicated shapes — extract to `components/` or use `extends` / `childExtends` / `childProps`

If a shape, style cluster, or behavior repeats — extract it. Inlining a duplicate is a violation. (Rule 61.)

```js
// ❌ Three identical Link clusters
export const Nav = {
  Home:  { extends: 'Link', color: 'primary', padding: 'X A', fontWeight: '600', href: '/' },
  About: { extends: 'Link', color: 'primary', padding: 'X A', fontWeight: '600', href: '/about' },
  Docs:  { extends: 'Link', color: 'primary', padding: 'X A', fontWeight: '600', href: '/docs' }
}

// ✅ Extract NavLink, use childExtends to inject the shared base into every child
// components/NavLink.js
export const NavLink = { extends: 'Link', color: 'primary', padding: 'X A', fontWeight: '600' }

// components/Nav.js
export const Nav = {
  childExtends: 'NavLink',
  Home:  { href: '/',      text: '{{ home | polyglot }}' },
  About: { href: '/about', text: '{{ about | polyglot }}' },
  Docs:  { href: '/docs',  text: '{{ docs | polyglot }}' }
}
```

```js
// ❌ Two identical card shapes
StarterCard: {
  flow: 'y', padding: 'C', borderRadius: 'B', background: 'surface',
  Title: { fontSize: 'B', text: '{{ starter | polyglot }}' },
  Price: { fontSize: 'C', text: '$0' }
},
ProCard: {
  flow: 'y', padding: 'C', borderRadius: 'B', background: 'surface',
  Title: { fontSize: 'B', text: '{{ pro | polyglot }}' },
  Price: { fontSize: 'C', text: '$29' }
}

// ✅ Extract PricingCard, drive children from state
// components/PricingCard.js
export const PricingCard = {
  flow: 'y', padding: 'C', borderRadius: 'B', background: 'surface',
  Title: { fontSize: 'B', text: (el, s) => s.title },
  Price: { fontSize: 'C', text: (el, s) => s.price }
}

// components/Pricing.js
export const Pricing = {
  flow: 'x', gap: 'B',
  childExtends: 'PricingCard',
  childrenAs:   'state',
  children: (el, s) => s.tiers
}
```

**Reuse mechanisms:** extract to `components/` + key auto-extend, `extends: 'Name'`, `extends: ['A', 'B']`, `extends: 'Parent > Child'`, `childExtends: 'Name'`, `childProps: { ... }`. Pick the right one — see Rule 61 decision tree.

---

## 34. Never `window.*` for inter-component or cross-cutting context sharing

**`window.*` writes are BANNED in DOMQL components.** smbls is signal-based. Anything written to `window` is not reactive, not scoped, not garbage-collected on unmount, and leaks across every app running in the same tab (canvas, workspace, preview all share one `window` during dev).

### Anti-pattern examples (never write this)

```js
// ❌ WRONG — writing context onto window
onInit: (el, s) => { window.smblsApp = el.getRoot() }
onClick: (e, el, s) => { window.activeProject = s.project }

// ❌ WRONG — reading context from window in another component
onInit: (el) => {
  const p = window.activeProject    // not reactive, leaks across iframes
  el.getRootState().update({ project: p })
}

// ❌ WRONG — raw DOM API instead of DOMQL element traversal
onRender: (el) => {
  const btn = document.querySelector('.submit-btn')    // bypasses DOMQL
  btn.disabled = true
}

// ❌ WRONG — direct document.title write (use metadata: prop)
onRender: (el, s) => { document.title = s.project.name }

// ❌ WRONG — document.createElement (use declarative DOMQL children)
onRender: (el) => {
  const div = document.createElement('div')
  div.textContent = 'hello'
  el.node.appendChild(div)
}
```

### Why `window.*` is wrong

- Not reactive — smbls is signal-based; `window.foo = x` does not trigger re-renders
- Pollutes global namespace — collides with browser extensions, third-party scripts, sibling iframe apps
- Holds GC references forever — prevents teardown cleanup on app unmount
- Implicit/undocumented API — anyone who reads it creates a hidden contract that breaks silently
- Cross-app contamination — canvas, workspace, and preview load in the same Chrome tab during dev; `window.foo` from one leaks into the others

### The 4 canonical channels — pick the right one

| Channel | Scope | Reactive | Use when |
|---|---|---|---|
| **`state`** | Single element + reactive children | Yes (signal-backed store) | Component-local mutable data (`state: { open: false, count: 0 }`) — primary mechanism for component state |
| **`scope`** | Component subtree (parent to descendants) | No (instance storage) | Non-reactive per-instance data: debounce timers, chart instances, refs. `el.scope.timer = null` in `onInit`, clean up in `onRemove` |
| **`globalScope`** / root state | Entire app (every component reads same value) | Yes (signal) | App-wide UI state that is NOT business data (active theme, sidebar open/closed, current modal id) — update via `s.rootUpdate({...})` or `el.getRootState().update({...})` |
| **`context`** | Passed at `create(app, context)` boot | No (config-like) | Project-level config + registered functions (`context.functions`, `context.designSystem`, `context.fetch`) |

**Where an `el.scope` write lands.** A key some scope already declares is written to that owner — the nearest ancestor whose `scope: {}` declares it, else `globalScope.js` (smbls ≥ 3.14.834) — so every part that reads it sees the new value. A key nobody declares lands on the nearest element that declares its own `scope`, so two scoped parts of one page get SEPARATE bags (a navbar cannot read what the scene wrote). Page-wide data: declare the key on the root (`scope: { memo: null }` in the app/root definition, or in `globalScope.js`) and write it through any `el.scope`; or write `el.getRoot().scope.memo` directly. Never a module `let`, never `globalThis`.

### Correct patterns for each channel

```js
// ✅ state — component-local reactive data
export const Counter = {
  state: { count: 0 },
  text: (el, s) => s.count,
  onClick: (e, el, s) => s.update({ count: s.count + 1 })
}

// ✅ scope — non-reactive per-instance storage (debounce, timers, library refs)
export const SearchInput = {
  onInit: (el) => { el.scope.debounceTimer = null },
  Input: {
    onInput: (e, el, s) => {
      clearTimeout(el.scope.debounceTimer)
      el.scope.debounceTimer = setTimeout(() => {
        el.getRootState().update({ query: e.target.value })
      }, 200)
    }
  },
  onRemove: (el) => { clearTimeout(el.scope.debounceTimer) }
}

// ✅ root state (replaces window.activeProject)
// In context.js / state.js:
state: { activeProject: null }

// In one component — set it:
onClick: (e, el, s) => { el.getRootState().update({ activeProject: s.project }) }

// In another component anywhere in the tree — read it:
text: (el, s) => s.root.activeProject?.name || 'No project'

// ✅ context — boot-time config, accessed read-only at runtime
onInit: (el, s, ctx) => {
  const { currency } = ctx.checkout  // config.js → checkout: { currency }; read-only, never write back to ctx
  el.call('initCheckout', currency)
}
```

### Allowed exceptions (very narrow)

- `window.location` reads (read-only) — but prefer `el.router(path, el.getRoot())` for navigation
- Genuine browser events (`resize`, `beforeunload`, `hashchange`) and events that never reach an element you own (foreign portals, outside-click) — the flat `onWindowXxx:` / `onDocumentXxx:` props on the owning component (DOMQL registers once and tears down on dispose). Raw `window.addEventListener` / `document.addEventListener` is FA503 even here
- Formal devtools hooks following the React pattern (`__REDUX_DEVTOOLS_EXTENSION__`, `__SMBLS_DEVTOOLS_GLOBAL_HOOK__`) — opt-in only, gated by `if (window.__HOOK__)`, never an unconditional write

---

## 32. The `fetch` config is plain data — no client, no function, no `db:` key, no Supabase adapter

`config.js` `fetch` is published with the project, so only plain options survive: the served runtime deletes a `createClient`, and a function loses its closure (only a self-contained function that reads its arguments alone works: `seed.isStale`, `seed.onRefresh`, `early` request lists). `db` is not a config key — a config under `db:` is never read, so every declarative `fetch:` silently does nothing and `getDB()` returns `null`. `@symbo.ls/fetch` has no Supabase adapter (`adapter: 'supabase'` fails after about 5 s with `Unknown db adapter: "supabase"`). See RULES.md Rule 59.

```js
// ❌ Wrong — `db` is never read; a client factory is stripped on publish; there is no 'supabase' adapter
import { createClient } from '@supabase/supabase-js'
db: { adapter: 'supabase', createClient, url: '…', key: '…' }

// ✅ Correct — the REST adapter on Supabase's PostgREST endpoint, plain options only
fetch: { adapter: 'rest', url: 'https://xxx.supabase.co/rest/v1', headers: { apikey: 'sb_publishable_…' } }
```

---

## 34. Shared library `destDir:` clobbers a real source folder — use `link:` instead

`destDir: "../brand"` in `symbols.json.sharedLibraries` does NOT mean "use this folder as source." It means **"scaffold the cloud payload INTO this folder"** — and `scaffoldSharedLibraries` calls `toFS(lib, libDir, { overwrite: true })` on every fetch. If `../brand` is a real source-of-truth folder, fetch will overwrite it.

```json
// ❌ Wrong — pointing destDir at a real source clobbers it on next fetch
{ "sharedLibraries": { "acme/brand": { "destDir": "../brand" } } }

// ✅ Right — `link` means "use this source, never write to it"
{ "sharedLibraries": { "acme/brand": { "link": "../brand" } } }
```

Or use the CLI: `smbls libs link ../brand` (auto-derives the key from the target's `symbols.json` and writes both `symbols.json` and `sharedLibraries.js`).

`destDir` is still legitimate when relocating a CLOUD scaffold target to a custom local path. It's only dangerous when pointed at a real source folder.

See `SHARED_LIBRARIES.md` for the full mode model + drift detector.

---

## 35. `el.warn()` / `el.error()`, lifecycle and event handler throws flow through the analyze plugin

If `analyze: true` is set on `create()`:

- `el.warn(...)` and `el.error(...)` emit through `context.analyze` BEFORE falling through to env-gated `console.warn` / throw.
- A lifecycle hook (`onRender`, `onUpdate`, …) that throws or rejects reaches the plugin `error` hook, `error(el, { hook, error })`, instead of a bare `console.error`. An event handler (`onClick`, `onDocumentKeydown`, the router's `onRouteChanged`, …) does too since element 3.14.834 / utils 3.14.867; before, its throw was only logged and analyze never saw it. The framework still prints the console line when no plugin took the error — and analyze does not take it when it is off or paused (its hook returns `false`; MODERN_STACK.md → analyze → Element-core integration).

This means the `try/catch + console.error` cargo cult that some legacy code used to "make sure errors show up" is actively counterproductive — it bypasses the analyze pipeline. Just let exceptions bubble; analyze captures them.

```js
// ❌ Wrong — bypasses analyze, ends up double-logged when analyze is on
onClick: (e, el, s) => {
  try { doRiskyThing() } catch (err) { console.error('Click failed:', err) }
}

// ✅ Right — let it throw; analyze captures with element context
onClick: (e, el, s) => {
  doRiskyThing()
}

// ✅ Also right — explicit warn through el.warn, which routes through analyze
onClick: (e, el, s) => {
  if (!s.user) return el.warn('No user — bailing')
  doRiskyThing()
}
```

---

## 36. White / `currentColor` border after a `null` prop — recognizable failure shape (fixed in e1ada1387)

If a border (or any CSS declaration) resets to `currentColor` or its browser default right after a project — or a platform merge — writes `null` to remove an inherited declaration, with no wrong-looking value anywhere in the component: that is the symptom of a `null`-prop defect fixed in smbls `e1ada1387`.

Pre-fix, a `null` CSS prop reached its resolver as if it were authored input: `border: null` stringified to the literal `'null'`, and the spacing cascade minted `var(--spacing-NULL)` for it — an undeclared custom property, i.e. an invalid-but-present shorthand. Wherever it ordered after the `borderColor` longhand, it reset `border-color` to `currentColor`.

```js
// ✅ CORRECT (current contract) — `null` is a tombstone: it emits NOTHING, never a stringified 'null'
Decision: {
  extends: 'ThemedCard',
  border: null    // removes the inherited border declaration entirely — no CSS is emitted for it
}
```

The rule covers every registered CSS prop (including `show` — `show: null` no longer forces `display: none`) and a prop written as a function that RETURNS `null`. `undefined` is NOT a tombstone. See SYNTAX.md → "CSS Props (Top-Level)" → "`null` Is a Tombstone" for the full contract and the `undefined`-fallback exception.

If you still see the `var(--spacing-NULL)` shape, you are on a pre-fix smbls version — upgrade the framework; do not hand-patch a border color to work around it.

---

## 37. A row keyed by DATA must declare its tag — a key that equals an HTML tag name BECOMES that tag

With no explicit `tag:`, DOMQL takes the tag from the element's key (`detectTag`, `packages/element/src/cache.js`): lowercase the key, strip a `_suffix` / `.suffix`, and use it when it names an HTML tag. That is how `Nav: {}` becomes `<nav>` — and a collection row keyed by a DATA id gets the same treatment. Three rows measured on dev.my.symbols.app (smbls 3.14.805):

- a service row keyed `canvas` rendered as `<canvas>` — invisible, a canvas never paints its child nodes;
- a row keyed `search` rendered as `<search>`;
- a row keyed `data` rendered as `<data>` (an inline element).

Any tag name does it: `input` (a void element — the row's children never render), `dialog` (hidden until opened), `button`, `a`, `form`, `select`, `option`, `img`, `menu`, `main`, `time`, `code`, … Only document-structure and table-internal names (`html`, `body`, `script`, `style`, `title`, `template`, `th`, `tr`, `td`, …) are never inferred.

```js
// ❌ The row's tag comes from its data id
ServiceList: {
  childrenAs: 'state',
  childExtends: 'ServiceRow',          // declares no tag
  children: (el, s) => s.services       // keys: 'canvas', 'search', 'data', 'billing'
}
// → <canvas> <search> <data> <div>

// ✅ The row declares its tag
ServiceList: {
  childrenAs: 'state',
  childExtends: 'ServiceRow',
  childProps: { tag: 'div' },          // or `tag: 'div'` inside ServiceRow itself
  children: (el, s) => s.services
}
// → <div> <div> <div> <div>

// ✅ Or prefix the key so it never names a tag
children: (el, s) => s.services.map(it => ({ ...it, key: 'svc-' + it.key }))
```

An explicit `tag:` always wins over the key. Full rule: SYNTAX.md → Children → "A key that equals an HTML tag name BECOMES that tag".

The same happens to a DECLARED key: `Mark: {}` is a yellow `<mark>`, `Sub`/`Sup` shift and shrink their text, `Dialog` brings a border and a white sheet, `Menu` list padding. frank-audit **FA809** warns on every child key that names a browser-styled tag (mark, sub, sup, small, s, u, ins, del, b, i, q, cite, dfn, var, abbr, kbd, samp, dialog, menu, details, summary, legend, fieldset) with no `tag:` and no `extends:`: "this key renders a `<x>`; add `tag: 'x'` if you mean it, else `tag: 'div'`". The first 19 are planned to leave key detection in smbls, so pin the tag you mean now. Since frank-audit `<r36 version>` FA809 also flags a bare key whose tag changes the box or the role, with the reason: `Search` (a search landmark), `Track` (inline, width and height do not apply), `Slot` (`display: contents`, no box of its own), `Progress` (its child elements never render), `Output` (a live region); FRANKABILITY_CATALOG.md → FA809 has the whole set. A key that names a registered component that sets its tag (`Video`, `Img`, `Select`, `Iframe`, …) is that component and is not flagged.

Related: row keys are strings. A NUMBER key (`key: it.id` with a numeric id) is normalized by the framework (smbls `e3a9bcc3e`); up to smbls 3.14.805 a number-keyed row with nested children and no `childExtends` threw `g.indexOf is not a function` and was dropped — on those runtimes write `key: String(it.id)`.

---

## 38. A function-valued base fill plus a `:hover` / `:active` fill forces `!important` — keep the base static

A reactive CSS prop (`background: (el, s) => …`) is written as an INLINE style on the node. An inline declaration beats every stylesheet rule whatever its selector specificity — including the `:hover` / `:active` / `:focus-visible` rule for the same property. So when an element declares BOTH a function-valued base and a pseudo-state (or `@media`, theme, `&` selector) declaration for the same property, the framework marks that pseudo declaration `!important` — the only way it can show at all (`resolveCssBlock`, the reactive-collision guard in `packages/element/src/create.js`). Three admin lanes measured this on 81 elements across 5 pages (IntegrationScopePicker and others).

Measured (smbls source, jsdom):

```
background: (el, s) => s.active ? 'blue' : 'red', ':hover': { background: 'green' }
  inline:  background: var(--color-red)
  rule:    .C.C:hover { background: var(--color-green) !important }   (under @media (hover: hover))

background: 'red', ':hover': { background: 'green' }
  rule:    .C { background: var(--color-red) }
  rule:    .C.C:hover { background: var(--color-green) }               (no !important)
```

That `!important` is a trap: it outranks the element's own state fills (a `.isSelected` block is an INLINE write without `!important`, so hovering a selected row paints the hover fill over the selected fill), and no later override can beat it without another `!important`.

```js
// ❌ Function-valued base + pseudo fill → the :hover rule is emitted with !important
Row: {
  background: (el, s) => (s.selected ? 'selected' : 'transparent'),
  ':hover': { background: 'hover' }
}

// ✅ Static base; the state variant rides a .isX block; the pseudo fill needs no !important
Row: {
  background: 'transparent',
  isSelected: (el, s) => s.selected,
  '.isSelected': { background: 'selected' },
  ':hover': { background: 'hover' }
}
```

With the static base, the hover rule (`.C.C:hover`) outranks the base class by specificity alone, and the `.isSelected` inline fill keeps the selected row selected under the pointer. Keep every property that has a pseudo-state, `@media` or theme variant STATIC at the base; put the state logic in `.isX` / `!isX` blocks.

This is a framework contract, not a bug to patch per page: a pseudo rule cannot outrank an inline style by selector specificity, and moving reactive values off inline styles would change the cascade position of every reactive CSS prop (against `@media`, theme and `.isX` blocks). Do not add your own `!important` to "fix" a dead hover — make the base static.

---

## A longhand default in a base component hides the consumer's shorthand

From the release that carries this change, a static longhand class always beats a static shorthand class of its family (see SYNTAX.md "Static CSS Props Follow the Same Rule"). So a component that DEFAULTS a longhand silently overrides every consumer that sets the shorthand:

```js
// WRONG
export const Card = { borderWidth: '1px', borderStyle: 'solid', transitionProperty: 'opacity' }
{ extends: 'Card', border: 'none' }            // border stays 1px solid
{ extends: 'Card', transition: 'all B' }       // still animates only opacity

// RIGHT
export const Card = { border: '1px solid line', transition: 'opacity B defaultBezier' }
```

Default the shorthand in anything meant to be extended; put a property list inside `transition` (`'opacity B defaultBezier, transform B defaultBezier'`). The consumer's shorthand then replaces the default by key, and a consumer longhand (`borderColor`) still adjusts one part.

---

## 39. Any other mention of `@symbo.ls/sdk` makes the page inline the SDK

Since smbls 3.14.859 / cli 3.14.826 a page whose code reads the SDK only through `await import('@symbo.ls/sdk')` inside a function loads it on the first call (FRAMEWORK.md §10 → Host packages on demand). The page decides from the published text: when EVERY mention of the specifier is frank's on-demand marker, the first document carries no SDK bytes. Any other mention ships the whole SDK inline again. The page still works, but every visitor downloads the SDK before the first view:

```js
// ❌ each of these makes the page inline the SDK
import { SDK } from '@symbo.ls/sdk'                                // a static import, in any part of the page (app, shared library, kit)
export const track = function () { return '@symbo.ls/sdk' }        // the specifier in a string inside a function body
export const save = function () { /* reads @symbo.ls/sdk */ }      // a comment inside a function body: frank publishes it as written
// symbols/dependencies.js: { '@symbo.ls/sdk': '…' }              // a dependencies.js entry

// ✅ the only form that keeps the page lazy
export const openAccount = async function (form) {
  const { SDK } = await import('@symbo.ls/sdk')
  // …
}
```

- The function that imports on demand is published as bundle text, so the comments inside THAT function are not served (measured). Comments in every other function are.
- Push with cli 3.14.826 or later. An older frank publishes the `import()` as written, and a browser cannot resolve that bare private specifier.
- Check a built page: a lazy one carries `<script data-smbls-host-packages="lazy">` (the `window.__SMBLS_HOST_SOURCES__` declaration) and no inline SDK code.

