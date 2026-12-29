# Design System — Contract + Token Reference

The complete design-system reference: the runtime contract (pipeline, multi-app isolation, `changeGlobalTheme`), the token catalog (color, theme, typography, spacing, timing, animation, media, icons), CSS-in-props shorthands, and configuration. This is the **single canonical doc** — no other file overlaps with it.

> For component-level rules (PascalCase children, flat element API, syntax) → [`FRAMEWORK.md`](./FRAMEWORK.md).
> For strict rule numbers → [`RULES.md`](./RULES.md) Rules 27/28/45/50.

---

# Part 1 — The Contract

## Pipeline

```
create(app, options)
  │
  ├─ resolveAndApplyTheme(options)      ← @symbo.ls/smbls/src/index.js
  │     URL ?globalTheme   >   localStorage[themeStorageKey]   >   options.globalTheme
  │     → early-paint: scopeRoot.setAttribute('data-theme', <concrete>)
  │           – `'auto'` is resolved to `'dark'`/`'light'` from
  │             `prefers-color-scheme` so the attribute is never empty
  │             and per-element `[data-theme="…"] &` rules always resolve
  │     → options.themeRoot = scopeRoot   (default: document.documentElement)
  │     → options.globalTheme stays `'auto'` if no user override (lets
  │       scratch.set install the live OS-preference listener)
  │
  ├─ prepareDesignSystem(...)           ← @symbo.ls/smbls/src/prepare.js
  │     → detects primary vs secondary app (_designSystemInitialized)
  │     → PRIMARY: init(designSystem, { scopeSelector: ':root', globalTheme,
  │                                     themeRoot, … })
  │     → SECONDARY:
  │           const isolated = createConfig(key, designSystem, { cleanBase: true })
  │           pushConfig(isolated) → init(isolated, …) → popConfig()
  │           – scopeSelector: `[data-smbls-app="<key>"]`
  │           – cssPrefix = key.replace(/[^a-zA-Z0-9]/g,'').substring(0,6)
  │             stored on context.cssPrefix AND isolated.varPrefix
  │             (one identifier, used for atomic class names AND CSS vars)
  │           – cleanBase: true ensures the isolated config does NOT inherit
  │             the primary's processed tokens (no editor-brand leakage into
  │             project iframes)
  │
  └─ createElement(...)                 ← @symbo.ls/element/src/create.js
        – per-element @dark / @light / custom @name blocks compile to a
          single `[data-theme="<scheme>"] &` rule with `!important`.
          No `@media (prefers-color-scheme: …)` duplicate is emitted —
          the OS-preference listener in scratch.set flips `data-theme` live.
        – CSS injection routes through `getActiveDocument()`, which reads
          the document off the active scratch config (config stack), so a
          secondary app's CSS lands in its own document (e.g. an iframe).
        – All design-system token resolution uses `getActiveConfig()` /
          `pushConfig`/`popConfig` so multi-app pages stay isolated.
```

### Prepared at build time

`smbls build` prepares the design system once, in its server render, and every built page preloads the result (`smbls-ds.<sha>.json`). The page's first app ADOPTS it instead of running `set()` and emitting the global CSS again; `context.designSystemSource` is `'prepared'` or `'processed'`. The result is the same config, the same rules and the same theme switching (FRAMEWORK.md §8 → The design system prepared at build time). Two design-system facts decide it:

- **The `font` family stays live.** It is never prepared: its file URLs are the build machine's, so the page resolves the `font` family and its `@font-face` rules itself, on every load. A change to `font` alone does not stop the adoption.
- **A design system that holds a function is never prepared.** A prepared design system is data. When the processed config keeps a value JSON cannot carry exactly — a function (a `class` factory such as `class: { pad: () => ({ padding: 4 }) }`, a function in a `theme` or in a family of your own), a class instance, a host object — the build prepares nothing, and every page processes its design system as before. A function is allowed; it only gives up this start-up gain, so keep tokens as data where you can.

A page also processes as before when its input differs from the build's (a shared library fetched over the network that changed since, a theme the visitor stored, `?globalTheme=`).

---

## Multi-app isolation

When multiple apps share a page (or live in nested iframes), each gets full design-system isolation:

### Config isolation

`prepareDesignSystem` detects secondary apps (`_designSystemInitialized` is already true) and creates an isolated scratch config via `createConfig(key, designSystem, { cleanBase: true })`. This config has its own:

- `cssVars` / `cssMediaVars` (separate from the primary app's)
- `themeRoot` (scoped to the app's own root element)
- `varPrefix` for CSS variable namespacing
- `scopeSelector` = `[data-smbls-app="<key>"]`
- `document` (the iframe's document, when applicable)

`cleanBase: true` is what prevents the primary's already-processed tokens from bleeding into the secondary — without it, an editor's brand theme would override the embedded project's design system.

The framework's `pushConfig`/`popConfig` mechanism ensures `getActiveConfig()` returns the right config at every code path:

| Code path | Scoping mechanism |
|-----------|-------------------|
| Element creation (`applyCssInProps`) | `pushConfig(context.designSystem)` at function entry |
| Reactive effects (function-valued CSS props) | `pushConfig(context.designSystem)` inside each `createEffect` |
| Reactive conditionals (`.X` / `!X` blocks) | `pushConfig(context.designSystem)` inside the conditional effect |
| Event handlers (delegated + non-delegated) | `pushConfig(context.designSystem)` in `delegate.js → wrappedHandler` |
| Async event handlers | Config stays pushed until the returned Promise settles via `.finally()` |
| Lifecycle hooks (onCreate, onRender, onMount, …) | `pushConfig(context.designSystem)` in `triggerLifecycle` |
| `onFrame` loop | `pushConfig(context.designSystem)` in each `requestAnimationFrame` tick |

### CSS injection isolation

`getActiveDocument()` resolves the target document from the active scratch config (`config.document`), set per-app in `prepareDesignSystem`. A per-document `WeakMap` cache in `@symbo.ls/css` ensures each document gets its own `<style data-smbls>` element.

`setActiveDocument(doc)` still exists as a backward-compat shim — it writes `doc` onto the currently active config. New code should use `pushConfig` with a config that already carries `document`.

### CSS prefix isolation

Secondary apps auto-derive a single `cssPrefix` (used for both atomic class names and CSS custom properties) from the app key:

```
cssPrefix = key.replace(/[^a-zA-Z0-9]/g, '').substring(0, 6)
```

| Key | cssPrefix | Atomic class | CSS var |
|-----|-----------|--------------|---------|
| `<no key>` (primary) | `''` | `._w-100` | `--theme-X-color` |
| `myapp` | `myapp` | `._myapp_w-100` | `--myapp-theme-X-color` |
| `dashboard` | `dashbo` | `._dashbo_w-100` | `--dashbo-theme-X-color` |
| `client-portal` | `client` | `._client_w-100` | `--client-theme-X-color` |

Primary apps use no prefix → identical output to single-app pages, fully backward compatible.

### themeRoot scoping

Each app's `themeRoot` points to its own root element:

```
Primary:    CONFIG.themeRoot = document.documentElement
Secondary:  CONFIG.themeRoot = doc.querySelector(`[data-smbls-app="<key>"]`)
            (caller passes `themeRoot` in options; framework respects it)
```

`changeGlobalTheme(theme)` writes `data-theme` to `CONFIG.themeRoot`, so each app's active theme is independent.

```js
create(appA, { ...ctxA, themeRoot: document.getElementById('app-a') })
create(appB, { ...ctxB, themeRoot: document.getElementById('app-b') })
```

For iframe-embedded apps, point `themeRoot` at the `[data-smbls-app="…"]` element inside the iframe so `data-theme` CSS vars override the base vars at the same specificity level.

---

## Full theme CSS table (emitted unconditionally)

`@symbo.ls/scratch/src/system/theme.js → generateAutoVars` emits the complete switching surface for every `@scheme` variant. The table below shows what lands in the document for one CSS var `--theme-X`:

```css
/* Primary app — :root scope, unprefixed vars */
:root                                 { --theme-X: <fallback>; }
[data-theme="light"]                  { --theme-X: <light-value>; }
[data-theme="dark"]                   { --theme-X: <dark-value>; }
[data-theme="ocean"]                  { --theme-X: <ocean-value>; }   /* custom schemes too */

/* OS-preference fallback for `light`/`dark` only — applies until
   `data-theme` is forced. After resolveAndApplyTheme runs, `data-theme`
   is always set, so this is mainly an SSR/no-JS safety net. */
@media (prefers-color-scheme: dark)  { :root:not([data-theme]) { --theme-X: <dark-value>; } }
@media (prefers-color-scheme: light) { :root:not([data-theme]) { --theme-X: <light-value>; } }

/* Secondary app (key `<key>`) — scoped to app element, prefixed vars */
[data-smbls-app="<key>"]              { --<prefix>-theme-X: <fallback>; }
[data-theme="light"]                  { --<prefix>-theme-X: <light-value>; }
[data-theme="dark"]                   { --<prefix>-theme-X: <dark-value>; }
```

The `:root` fallback picks the user's forced `globalTheme` value if any, else `light`, else the first resolvable scheme. A forced initial theme only decides which value lands in the fallback — runtime switching via `changeGlobalTheme` still works because every scheme's `[data-theme="X"]` rule is always emitted.

Custom schemes (`@ocean`, `@sunset`, …) activate via `data-theme` only; `prefers-color-scheme` only has `dark` / `light` semantics.

---

## Skins (`designSystem.skins`) — a dimension orthogonal to light / dark

A **skin** rewrites THEME variables (`--theme-<theme>-<param>`) under `[data-skin="<name>"]`. Components never branch on the skin: `theme: 'card'` reads `var(--theme-card-background)`, and the skin changes what that variable holds. Light / dark keep working inside every skin, because a skin value that names a colour token becomes that colour's variable — and the colour pair flips with `data-theme` on its own.

```js
// designSystem/skins.js
export default {
  solid: {
    card: { background: 'cardSolid', backdropFilter: 'none' },
    pill: { background: 'pillSolid', backdropFilter: 'blur(35px)' }
  },
  ambient: {
    fallback: 'solid',   // under prefers-reduced-transparency: reduce → solid's values
    card: { background: 'cardGlass', backdropFilter: 'blur(18px)' },
    pill: { background: 'cardGlass', backdropFilter: 'blur(18px)' }
  }
}
```

Rules:
- The keys under a skin are **theme names**; their keys are that theme's **params**. A skin can only rewrite a param the theme itself declares (the theme's value is the no-skin value) — a param the theme lacks is never read by any element, and scratch warns in a dev runtime.
- A value naming a **colour token** → `var(--color-<token>)` (flips with the scheme). Anything else is CSS as written (`blur(18px)`, `none`).
- `fallback: '<other skin>'` is the one reserved key.
- **No `data-skin` attribute = the themes' own values.** Nothing is emitted for that state, and a design system without `skins` emits nothing at all.
- Skins rewrite variables, so they need variable mode (`useVariable: true`, the default).

What lands in the document (primary app; emitted AFTER the scheme table, so on an equal specificity the skin wins):

```css
:root[data-skin="solid"], [data-skin="solid"]     { --theme-card-background: var(--color-cardSolid); --theme-card-backdropFilter: none; … }
:root[data-skin="ambient"], [data-skin="ambient"] { --theme-card-background: var(--color-cardGlass); --theme-card-backdropFilter: blur(18px); … }
@media (prefers-reduced-transparency: reduce) {
  :root[data-skin="ambient"], [data-skin="ambient"] { /* solid's values */ }
}

/* Secondary / scoped app (scope = its app selector) — never document-wide */
<scope>[data-skin="S"], [data-skin="S"] <scope>, <scope> [data-skin="S"] { … }
```

Choosing a skin: `data-skin` on the theme root skins the whole document; `data-skin` on any element skins that subtree only (e.g. `attr: { 'data-skin': 'solid' }` on a frame that must stay solid inside an ambient page). The same rules ship in brender's SSR global CSS, so a server-rendered page paints the skin before the client boots.

Emission path: scratch `applySkins()` (runs in `set()` after colours and themes) fills `CONFIG.cssSkinVars` / `CONFIG.cssSkinFallback`; `buildSkinVarStyles(skinVars, skinFallback, scope)` (exported from `@symbo.ls/scratch` / `smbls`) builds the rules; smbls `init` / `reinit` / `updateVars` / `prepareDesignSystem` inject them next to the scheme table. Never emit skin variables by hand from a project `reset`.

---

## Per-element `@dark` / `@light` / custom variants

`@dark`, `@light`, or any `@name` inside a DOMQL element compiles to a single `[data-theme="<scheme>"] &` rule with `!important`:

```js
ThemeToggle: {
  SunIcon: { display: 'none', '@dark': { display: 'inline-block' } },
  MoonIcon: { display: 'inline-block', '@dark': { display: 'none' } }
}
```

Compiles to:

```css
.<cls> { display: none; }                             /* SunIcon default */
[data-theme="dark"] .<cls> { display: inline-block !important; }
```

CSS updates atomically when `data-theme` flips — no JS reactivity required. This is the preferred pattern for theme-conditional UI (icon swaps, alt copy, etc.).

If `designSystem.media.dark` / `.light` happens to be defined, that definition is ignored for `@dark` / `@light` — those keys always take the theme-selector path, never the media-query path (otherwise we'd emit invalid `@media [data-theme="…"]` rules).

---

## `changeGlobalTheme(newTheme, targetConfig?)`

Exported from `smbls`. Operates on `targetConfig` if provided, otherwise the active CONFIG (from the push stack or singleton). On every call:

1. `CONFIG.globalTheme = newTheme`.
2. Resolves the target document (`CONFIG.document` || global `document`).
3. Writes `data-theme` to `CONFIG.themeRoot` (or the document's `documentElement` if `themeRoot` isn't set):
   - **Forced** (any value other than `'auto'`): writes `newTheme` directly and mirrors it to `root.style.colorScheme` (`'dark'`/`'light'`/`'light dark'` for custom schemes) so Chrome stops re-rendering form controls in the opposite UA scheme.
   - **`'auto'`**: reads current `prefers-color-scheme`, writes the resolved `'dark'`/`'light'` to `data-theme`, sets `colorScheme = 'light dark'`, and registers a one-time `change` listener on the media query so future OS toggles flip the attribute live (`CONFIG.__prefersListener` guards against double-registration).
4. Clears every theme-prefixed entry from `CONFIG.cssVars` (matching `--theme-` or `--<varPrefix>-theme-`) and clears all `CONFIG.cssMediaVars`.
5. Re-applies the updated `CONFIG.cssVars` to the scoped stylesheet rule (`:root` for primary, `[data-smbls-app="<key>"]` for secondary).

`changeGlobalTheme` does **not** persist `newTheme` to `localStorage`. If your project wants persistence, either wrap the call or add a `storeChosenTheme` step alongside it — `themeStorageKey` is read at init time only.

The optional `targetConfig` parameter enables cross-app theme control — e.g., an editor toolbar switching the embedded project's theme:

```js
import { changeGlobalTheme } from 'smbls'

// Switch the current app's theme (uses active config from the stack)
changeGlobalTheme('dark')

// Switch a specific app's theme (explicit config)
changeGlobalTheme('light', projectApp.context.designSystem)

// Re-enter OS-follow mode
changeGlobalTheme('auto')
```

Always prefer this over mutating state or writing `data-theme` by hand.

---

## Async boundaries

The config stack (`pushConfig`/`popConfig`) is synchronous. The framework already pushes around the async-prone surfaces:

- **Event handlers** (`delegate.js → wrappedHandler`) push the config on entry and pop on exit. If the handler returns a Promise, the pop is deferred to `.finally()` so continuations see the right config.
- **Lifecycle hooks** (`triggerLifecycle`) push the config around each `onCreate`/`onRender`/`onMount`/etc. invocation.
- **`onFrame`** loop pushes the config at the start of each `requestAnimationFrame` tick.

What the framework cannot wrap is project code that schedules work via `setTimeout`, `setInterval`, or `queueMicrotask` — those create new call stacks with no active config.

```js
// ❌ Timer callback loses config scope
onClick: (ev, el) => {
  setTimeout(() => {
    el.call('someFunction')  // getActiveConfig() returns the global singleton
  }, 100)
}

// ✅ Capture context up-front; access the document/window/designSystem
//    through it. Stable across async boundaries.
onClick: (ev, el) => {
  const ctx = el.context
  setTimeout(() => {
    // ctx.designSystem, ctx.document, ctx.window are stable references
  }, 100)
}
```

---

## Project rules (theme contract)

- **Never** write `setAttribute('data-theme', …)` from project code. The framework owns the attribute; touching it from userland creates race-conditions with scratch's OS-preference listener and breaks the CSS-var clear/re-apply cycle in `changeGlobalTheme`.
- **Never** write `dataset.theme = …`, `style.colorScheme = …`, or `style.setProperty('--theme-…', …)` from project code.
- **Never** store the active theme in root state or page state. Read from `el.context.globalTheme`, write via `changeGlobalTheme`.
- **Never** import `changeGlobalTheme` directly in project functions that are serialized (e.g. by `frank`). Use `el.call('switchTheme')` with a registered function that imports `changeGlobalTheme` itself, or that resolves the active config off `this.context` and calls into the framework's API directly.
- For UI that depends on the active theme (icon swap, alt copy, etc.), prefer pure-CSS via `@dark` / `@light` blocks. `data-theme` flips atomically — no signal plumbing needed.
- For persistence (remembering the user's last choice across reloads), pass `themeStorageKey: '<your-key>'` in options so `resolveAndApplyTheme` reads it back on init, AND write the new value to the same key whenever you call `changeGlobalTheme`. The framework only reads `themeStorageKey` at init; writes are the project's responsibility.
- **Keep `useDocumentTheme: true` in `config.js` (default).** When set to `false`, the design system's `theme.document` `@light`/`@dark` blocks DO NOT apply background/color to `<body>` — pages render against the browser's default white. Symptom: dark-mode flashes white-then-dark on first paint, or never goes dark at all.
- Resolution-influencing options:
  - `globalTheme: 'auto' | 'dark' | 'light' | '<custom>'`
  - `themeStorageKey: string | false` (set `false` to opt out of any localStorage read on init)
  - `themeRoot: HTMLElement` (scope for multi-DS pages and iframes)

---

# Part 2 — The Token Catalog

## Module structure

The set of `designSystem/*.js` files a project ships varies by complexity. Common module set (pick what you need):

| File | Purpose |
|------|---------|
| `color.js` | Named color palette (incl. opacity / theme-dependent variants) |
| `gradient.js` | Named gradient tokens |
| `theme.js` | Per-scheme blocks (`@light` / `@dark` / custom); semantic surface themes |
| `skins.js` | Skins — per-skin rewrites of theme params under `[data-skin="<name>"]`, orthogonal to light / dark (see the Skins section) |
| `font.js` | Font definitions (size, weight, family) and `fontFace` strings |
| `font_family.js` | Family name → stack mapping (use `font_family` not `fontFamily` in config) |
| `typography.js` | Named typography presets + ratio config |
| `spacing.js` | Spacing scale (`A`, `B`, `C`, …) + ratio config |
| `sizes.js` | Named fixed-px tokens (`hairline`, `avatarMd`, `iconLg`, …) outside the ratio scale |
| `timing.js` | Animation durations + easing curves |
| `animation.js` | `@keyframes` definitions |
| `media.js` | Custom media query breakpoints |
| `icons.js` | Inline SVG sprite (icon registry — required for Icon component) |
| `semantic_icons.js` | Logo/branding SVGs (NOT converted to sprite) |
| `svg.js` / `svg_data.js` | General SVG assets (decorative, not icons) |
| `shape.js` | Radius token table (`radiusControl`, `radiusCard`, …) — resolved FIRST for `round:` / `borderRadius:` / corner longhands; `sizes.js` is the back-compat fallback (see the `shape` section) |
| `shadow.js` | Named shadow presets (used via `shadow:` prop) |
| `grid.js` | Grid presets |
| `class.js` | Named CSS class shortcuts |
| `reset.js` | Project-specific CSS reset overrides |
| `vars.js` | CSS custom properties (custom vars) |
| `cases.js` | Conditional predicates for `$X` / `.X` / `!X` blocks (lives at root of `symbols/`, NOT inside `designSystem/`) |

Export pattern: lowercase keys are preferred (matches scratch's normalizer):

```js
// designSystem/index.js
import color from './color.js'
import theme from './theme.js'
import font from './font.js'
import font_family from './font_family.js'
import typography from './typography.js'
import spacing from './spacing.js'
import reset from './reset.js'

export default { color, theme, font, font_family, typography, spacing, reset }
```

UPPERCASE keys (`COLOR`, `THEME`, `FONT`, …) also work historically — scratch lowercases them internally before merging — but UPPERCASE is **deprecated and banned in new code** (Rule 0). Always lowercase.

The key order does not matter (since scratch 3.14.796 / smbls 3.14.860): `set()` runs `color` before `gradient`, `theme` and `shadow`, and `gradient` before `theme`, whatever order the keys come in; every other family keeps its authored position. With an older scratch, a config with `theme` before `color` resolved every theme param against an empty palette (`--theme-*` held raw words): there, put `color` first.

---

## Token sequences — same letter, different value per family ⚠️

Symbols ratio-based families (typography, spacing, timing) all share the **same letter alphabet**: `... W < X < Y < Z < A < B < C < D < E < F ...` plus sub-tokens (`A1, A2, A3, B1, B2 …`).

But each family configures its own `{ base, ratio }`, so the **same letter resolves to a different absolute value in each family**. There are **NO custom-named spacing tokens** — every spacing value is generated from the sequence, not hand-named.

| Family | Default base | Default ratio | What "B" resolves to | Used by |
|---|---|---|---|---|
| `typography` | `16` (px) | `1.25` (major-third) | `~25 px` | `fontSize`, `lineHeight`, `letterSpacing` |
| `spacing` | `16` (px) | `1.618` (phi / golden) | `~26 px` | `padding`, `margin`, `gap`, `width`, `height`, `boxSize`, `top/right/bottom/left`, `borderRadius` / `round` (after `shape`/`sizes` named tokens — see the `shape` section), `borderWidth`, `outlineWidth`, etc. |
| `timing` | `150` (ms) | `1.333` (perfect-fourth) | `~200 ms` | `transition` duration, `animationDuration` |

**Why this matters:**

```js
// Same letter, three different absolute values:
{
  fontSize:    'B',   // ≈ 25 px   (typography sequence)
  padding:     'B',   // ≈ 26 px   (spacing sequence)
  transition:  'B'    // ≈ 200 ms  (timing sequence)
}
```

Don't reason about "the value of B" in the abstract — always ask **B in which family?** A common bug is assuming `padding: 'B'` matches `fontSize: 'B'` because the letters look paired; they don't.

**Sub-tokens (`A1`, `A2`, `B1`, …) follow the same rule** — they're minor increments within their own family's sequence. `padding: 'A1'` and `fontSize: 'A1'` are different values.

**Custom tokens are NOT a thing for spacing/typography/timing.** Don't write `spacing: { gutterSm: 12, gutterMd: 24 }` and reference `padding: 'gutterSm'` — the design system doesn't honor custom names in these families. Pick the right letter from the sequence (or tweak `base` / `ratio` to shift the whole scale). For named values you'd reach for `colors`, `themes`, `shadows`, `gradients` — those families ARE name-based.

---

## color

### Define each color ONCE; use modifiers for shades

**Define each color as a named token** in `designSystem/color.js`. Never use raw `#hex`, `rgb()`, `rgba()` in component CSS. Generate all shades dynamically using modifiers — never define multiple shade variants of the same color (no `blue100`, `blue200`, `blue300` Tailwind-style palettes).

**A name the palette does not define paints nothing.** A colour name that is not in the project's palette but is also a CSS named colour or system colour (`red`, `highlight`, `canvas`) is dropped with a console warning; it is never emitted as the browser's own colour (theme-blind, and for a system colour the user's desktop value). Exceptions: a system colour in its spec spelling (`Highlight`, `CanvasText`), any spelling inside a forced-colours block (`'@media (forced-colors: active)'`), and a hyphenated unknown word (`highlight-reversed`) pass through (SYNTAX.md → CSS system colours). Define every colour token you use in `designSystem/color.js`. A test that mounts components with a design system must pass the project's colours too, or the palette-absent name renders nothing.

### Token grammar

```
<colorName>(.<alphaDigits>)?(<+N|-N|=N>)?
```

`colorName` starts with a letter. A hyphenated name is allowed when every segment starts with a letter (`line-highlight`, `gradient-dark-active`), so a `-` followed by digits is always the darken modifier (`gray-68`). Verified against `COLOR_TOKEN_REGEX` in `packages/scratch/src/utils/color.js`: `/^([a-zA-Z]\w*(?:-[a-zA-Z]\w*)*)(?:\.(\d+))?(?:([+-]\d+|=\d+))?$/`.

| Modifier | Syntax | Example | Effect |
|----------|--------|---------|--------|
| Opacity | `.XX` | `'blue.7'` | 70% opacity (`0.XX` → `'.1'` = 0.1, `'.35'` = 0.35, `'.97'` = 0.97). `parseColorToken`: `alpha = '0.' + alphaDigits`. |
| Lighten | `+N` | `'gray+50'` | Adds N to each of the R, G and B channels (0–255), clamped at 255. **Not** HSL lightness. |
| Darken | `-N` | `'gray-68'` | Subtracts N from each of the R, G and B channels (0–255), clamped at 0. **Not** HSL lightness. |
| Absolute | `=N` | `'gray=90'` | Sets HSL lightness to N% (0–100). Hue and saturation stay. |
| Combined | `.XX+N` | `'gray.85+8'` | 85% opacity, each channel +8 |

`+N` / `-N` move every channel by the same amount, so N is in RGB channel units, not a lightness percentage. With `gray: '#4e4e50'` (78, 78, 80), `'gray+100'` is `rgb(178, 178, 180)` — HSL lightness +100 would be white. `'black+51'` is `rgb(51, 51, 51)`. `'#3366cc'` (51, 102, 204) `+40` is `rgb(91, 142, 244)`. A channel stops at 0 or 255, so a large N flattens a colour toward black or white. Write `=N` when you want a lightness target. Both runtime paths shift channels: `getRgbTone` → `getColorShade` (`packages/scratch/src/utils/color.js`) for a palette colour, and `rgb(from <colour> calc(r + N) calc(g + N) calc(b + N) / <alpha>)` (`packages/scratch/src/system/color.js`) for a scheme-adaptive token. `=N` maps to `hsl(from <colour> h s N%)` there.

```js
// ✅ CORRECT — one base color, shades via modifiers
color: {
  blue: '#0474f2',
  gray: '#4e4e50',
}

// Use in components:
background: 'blue'       // base
background: 'blue.8'     // 80% opacity
background: 'blue+20'    // each RGB channel +20 (lighter)
background: 'blue-30'    // each RGB channel −30 (darker)
color: 'gray.5+15'       // 50% opacity, each channel +15
borderColor: 'gray+100'  // rgb(178, 178, 180): a light gray border

// ❌ WRONG — Tailwind-style shade palette
color: {
  blue50: '#eff6ff', blue100: '#dbeafe', blue200: '#bfdbfe',
  blue300: '#93c5fd', blue400: '#60a5fa', blue500: '#3b82f6',
}
```

**Border-color resolution:** `borderTopColor`, `borderBottomColor`, `borderLeftColor`, `borderRightColor` resolve theme tokens just like `color` / `background`.

### Static colors (default starter set)

| Token | Value | Use |
|---|---|---|
| `blue` | `#213eb0` | Primary interactive |
| `green` | `#389d34` | Success states |
| `red` | `#e15c55` | Warning/error states |
| `yellow` | `#EDCB38` | Attention states |
| `orange` | `#e97c16` | Accent states |
| `black` | `black` | Pure black |
| `white` | `white` | Pure white |
| `gray` | `#4e4e50` | Neutral mid-tone |
| `transparent` | `rgba(0, 0, 0, 0)` | Fully transparent |

### Adaptive semantic colors (array syntax)

Array syntax `[lightValue, darkValue]` defines a token that resolves differently per active theme: the FIRST entry is the `@light` value, the second the `@dark` value (`{ '@light': val[0], '@dark': val[1] }` in `packages/scratch/src/system/color.js`; a one-entry array uses its value for both). Each entry is a color token (`'gray-168'`) or, in the legacy form, a **color reference** `'--colorName opacity tone'` (NOT a CSS variable — the `--` is a parser hint; a bare tone `N` there is absolute lightness, like `=N`).

```js
title: ['gray-168', 'gray+168'],
//       ↑light     ↑dark
// Light: gray with each RGB channel −168 → rgb(0, 0, 0)       (dark ink on a light page)
// Dark:  gray with each RGB channel +168 → rgb(246, 246, 248) (light ink on a dark page)
// Legacy spelling of the same pair: ['--gray 1 -168', '--gray 1 +168']
```

| Token | Light (first) | Dark (second) | Use |
|---|---|---|---|
| `title` | `'gray-168'` | `'gray+168'` | Primary text |
| `caption` | `'gray-68'` | `'gray+146'` | Secondary/meta |
| `paragraph` | `'gray-42'` | `'gray+120'` | Body copy |
| `inactive` | `'gray-48'` | `'gray+120'` | Quiet secondary text — the windows kit's Confirm / Alert / Prompt message |
| `disabled` | `'gray-26'` | `'gray+26'` | Disabled state |
| `line` | `'gray-16'` | `'gray+16'` | Borders/dividers |
| `scrim` | `'black.45'` | `'black.55'` | Blocking veil fill (the `backdrop` theme) |
| `scrimSoft` | `'black.2'` | `'black.3'` | Non-blocking veil fill (the `backdropSoft` theme) |

- `title`, `caption`, `paragraph` and `inactive` clear 4.5:1 on every neutral surface the default config paints, in both schemes: the document, the bare `backdrop` veil, the `dialog` sheet, and the `field` / `card` / `label` / `tertiary` plates. Tightest pairs: light `paragraph` 4.62:1 on the bare veil; dark `paragraph` / `inactive` 4.78:1 on `label` / `tertiary`, 5.37:1 on the dark `dialog` sheet; dark `caption` 6.95:1 on that sheet.
- `inactive` ships since `@symbo.ls/default-config` 3.14.792 (smbls 3.14.866); `scrim` / `scrimSoft` since default-config 3.14.784.
- The `caption` / `paragraph` dark halves `gray+146` / `gray+120` ship since default-config 3.14.793 (smbls 3.14.867). default-config 3.14.792 and earlier ship `gray+68` / `gray+42`: 2.95:1 / 2.08:1 on the dark `dialog` sheet.
- A design system replaces any of these by name; the framework value only fills a name it lacks. The Symbols brand ships `inactive: ['gray6', 'gray10']`.

### Theme-dependent named tokens

When a value depends on the active scheme, define it once in `color.js` (or as `@dark`/`@light` blocks in `theme.js`) and reference the named token in components — don't hand-write rgba per-component:

```js
// designSystem/color.js
whiteLight:  'rgba(255,255,255,0.1)',
whiteBorder: 'rgba(255,255,255,0.35)',
blackMuted:  'rgba(0,0,0,0.35)',
bgWarm:      '#f6f4f3',
```

### Branded core tokens — always pair with explicit `theme.document` overrides

If a brand customizes the core color tokens (`color.black`, `color.white`, `color.neutral`, …) to tinted values, every `theme.X` block that defaults to `'black'` / `'white'` / bare `'neutral'` will resolve to the tinted variant. For surfaces this is usually wrong — a green-brand tinted "black" `#10241A` for `theme.document.@dark.background` makes the whole page take that tint instead of a true neutral.

Always pair branded core tokens with explicit `theme.document` (and any other surface theme) blocks that step away from the tinted base via the modifier system (`+N` lighter / `-N` darker — each RGB channel ±N; `=N` sets an absolute HSL lightness):

```js
// designSystem/color.js — brand-tinted base, intentionally
black:   '#10241A'
white:   '#F4FBF6'

// designSystem/theme.js — surfaces step the base via modifiers,
// NOT inheriting the bare tint
document: {
  '@light': { background: 'neutral+45',  color: 'neutral-45' },
  '@dark':  { background: 'neutral-45',  color: 'neutral+45' }
}
```

Use modifier expressions (`neutral+20`, `neutral-30`, `neutral=50`) for page / panel / card surfaces. Reserve bare `color.black` / `color.white` for places where the brand tint is intentional (logo, accent strokes, etc.). Letting a brand tint propagate everywhere through default theme inheritance is one of the most common "why is the dark mode greenish-tinted on prod?" classes of bug.

### Opacity rules

- `.XX` = `0.XX` — `.1` = 0.1, `.35` = 0.35, `.0` = 0.0
- Full opacity (1.0) = no modifier needed
- Raw CSS values (`rgba()`, `hsl()`, `#hex`) pass through unchanged
- CSS variables (`--myVar`) convert to `var(--myVar)`

---

## gradient

| Token | Description |
|---|---|
| `gradient-blue-light` | Linear blue-to-dark-blue |
| `gradient-blue-dark` | Linear blue gradient (hex) |
| `gradient-dark` | Subtle dark overlay |
| `gradient-dark-active` | Stronger dark overlay (active state) |
| `gradient-light` | Subtle light overlay |
| `gradient-light-active` | Stronger light overlay (active state) |
| `gradient-colorful` | Multi-color gradient (blue-purple-pink) |

```js
Hero: { background: 'gradient-colorful' }
Button: { background: 'gradient-blue-dark' }
```

Gradients with color tokens inside are auto-resolved via `resolveColorsInGradient()`.

---

## theme

Apply with `theme: 'name'`. Themes define `background` + `color` pairs per dark/light mode (and any custom scheme).

`designSystem/theme.js` keys carry `@light` / `@dark` (and any custom scheme) blocks per token. Each scheme's value compiles to one CSS var; the value used at runtime is selected by the `data-theme` attribute (see Part 1 → Pipeline).

```js
// designSystem/theme.js — values can be base tokens or modifier expressions
export default {
  document: {
    '@light': { background: 'neutral+45',  color: 'neutral-45' },
    '@dark':  { background: 'neutral-45',  color: 'neutral+45' }
  },
  panel: {
    '@light': { background: 'white',       color: 'neutral-40' },
    '@dark':  { background: 'neutral-40',  color: 'white'      }
  }
}
```

### Surface themes (default set)

| Theme | Use |
|---|---|
| `document` | Page root surface (black/white) |
| `dialog` | Overlay sheet with its own ink — `Dialog`, the windows kit's window, tooltip panels. Light: opaque `gray+159` + `black` (17.96:1); dark: `gray.92` + `white` (9.16:1 over black) |
| `backdrop` | Blocking veil behind a modal, side panel or phone sheet: `scrim` + `blur(8px)` |
| `backdropSoft` | Non-blocking veil: `scrimSoft` + `blur(4px)` |
| `card` | Card surface with `.child` and `.secondary` variants |
| `field` | Input control surface with `::placeholder` |
| `label` | Label surface with `.light` and `.dark` variants |
| `transparent` | No background, inherits text color |
| `none` | Resets both color and background to `none` |

The opaque light `dialog` sheet ships since default-config 3.14.793 (smbls 3.14.867). default-config 3.14.792 and earlier ship `gray.1` + `currentColor`: a 10%-opaque tint that inherits its ink, rgb(134, 134, 134) over the `backdrop` veil. `backdrop` / `backdropSoft` ship since default-config 3.14.784.

### Priority themes

| Theme | Use |
|---|---|
| `primary` | CTA: blue/gradient background, white text; `.color-only`, `.inactive`, `.gradient` variants |
| `secondary` | Green background, white text; `.color-only` variant |
| `tertiary` | Subtle gray background |
| `quaternary` | Gradient overlay background |
| `quinary` | Interactive with `:hover`, `:focus`, `:active`, `.active` states |

### State themes

| Theme | Use |
|---|---|
| `alert` | Red background (destructive) |
| `warning` | Yellow background (caution) |
| `success` | Green background (positive) |

```js
Page:   { flow: 'y', theme: 'document', minHeight: '100dvh' }
Card:   { flow: 'y', theme: 'dialog', round: 'A', padding: 'A' }
Input:  { theme: 'field' }
Button: { theme: 'primary', text: 'Save' }
Badge:  { theme: 'alert', text: 'Error' }
```

### Variant modifiers (dot-notation)

```js
Button: { theme: 'primary', '.gradient': true }  // gradient variant
Card:   { theme: 'card', '.secondary': true }    // secondary variant
Label:  { theme: 'label', '.dark': true }        // dark variant
```

### `themeModifier`

Force a color scheme regardless of global theme:

```js
DarkSection: { themeModifier: 'dark', theme: 'document' }
LightCard:   { themeModifier: 'light', theme: 'card' }
```

### Custom theme definition

```js
theme: {
  button: {
    color: 'text',
    background: 'primary',
    ':hover':  { background: 'primary.85' },
    ':active': { background: 'primary.75' },
    '@dark':   { background: 'primary.6' },
    '@light':  { background: 'blue' },
    '.active': { background: 'primary' }
  }
}
```

---

## typography

Scale generated from ratio (Major Third = 1.25 default).

| Token range | Approx size | Use |
|---|---|---|
| `W`-`W2` | ~8-10 px | Micro text |
| `Z`-`Z2` | ~10-12 px | Caption, footnote |
| `Y`-`A` | ~12-16 px | Body text, small headings |
| `A1`-`B` | ~18-24 px | Headings, large body |
| `B1`-`C` | ~28-40 px | Display headings |
| `C1`-`C2` | ~48-64 px | Hero headlines |

```js
Heading: { fontSize: 'C' }
Caption: { fontSize: 'Z2' }
Body:    { fontSize: 'A' }
```

Config:

```js
typography: { base: 16, ratio: 1.25, subSequence: true }
```

A media override in this config or in `spacing` (`'@<name>': { … }`) must name a token of the media table. An override for a name the table lacks (`'@default'`) is skipped, with one dev warning per family and name (since scratch 3.14.796 / smbls 3.14.860). Before, it emitted `@media undefined` / `@media screen and undefined`, which no browser matches, so it never applied.

### Sequence ratios

| Name | Value |
|---|---|
| `minor-second` | 1.067 |
| `major-second` | 1.125 |
| `minor-third` | 1.2 |
| `major-third` | 1.25 |
| `perfect-fourth` | 1.333 |
| `augmented-fourth` | 1.414 |
| `perfect-fifth` | 1.5 |
| `minor-sixth` | 1.6 |
| `phi` | 1.618 |
| `major-sixth` | 1.667 |
| `minor-seventh` | 1.778 |
| `major-seventh` | 1.875 |
| `octave` | 2 |

### `fontWeight`

Auto-sets `fontVariationSettings` for variable fonts:

```js
Title: { fontWeight: 700 }
// outputs: fontWeight: 700, fontVariationSettings: '"wght" 700'
```

---

## shape

The **canonical radius token table**. `designSystem/shape.js` exports named CSS radius values (`radiusCard: '17px'`) or aliases of a spacing letter (`radiusControl: 'Z1'`, see below) that the runtime resolves for the radius family only: `round:`, `borderRadius:`, and the corner-specific longhands (`borderTopLeftRadius`, `borderTopRightRadius`, `borderBottomLeftRadius`, `borderBottomRightRadius`).

### Resolution precedence (per space-separated token)

1. **`shape` named token** — `CONFIG.shape` (this table). Radius-family props only; a shape token never resolves for `padding`/`gap`/`width`.
2. **`sizes` named token** — back-compat: projects that registered radius names in `designSystem/sizes.js` keep resolving unchanged.
3. **Spacing sequence letters** — `A`, `B`, … resolve through the em-relative spacing scale (`var(--spacing-B)`). Em-relative means a letter radius follows the element's font size — this is the radius law (always use token letters A, B, C): the brand's own shape tokens are letter aliases (`radiusControl` = `Z1`, `radiusCard` = `A`, `radiusSheet` = `A2`), and a shape value may itself be a bare letter. Only capsules keep a fixed value (`radiusPill: '999px'`). Never write a raw px radius where a token exists.
4. **Passthrough** — `'100%'` (circles/capsules), `'0'`, raw units, `var()`/`calc()` pass through untouched.

### A shape value may be a spacing letter

A shape token may alias a bare spacing letter: `radiusControl: 'Z1'`. The letter resolves exactly as `round: 'Z1'` does — the same sequence var, the same em base (so the alias is em-relative too), and an isolated app's own var prefix (`var(--<prefix>-spacing-Z1)`). Every other token in a shape value (`'999px'`, `'50%'`, `var()`/`calc()`, an unknown name) passes through verbatim. A multi-token value resolves per token: `'A2 A2 0 0'` → `var(--spacing-A2) var(--spacing-A2) 0 0`. Do not alias with a hand-written `var(--spacing-Z1)`: an isolated app names its vars `--<prefix>-spacing-*`, so that var does not resolve there. (smbls `3ff22a587`)

### Token catalog (brand defaults)

| Token | Value | Use |
|-------|-------|-----|
| `radiusControl` | `Z1` — `0.763942em` (12.987px at the 17px base) | Buttons, inputs, menu items |
| `radiusCard` | `A` — `1em` (17px) | Cards, tiles, popover bodies |
| `radiusSheet` | `A2` — `1.381953em` (23.493px) | Modals, sheets, docked panels |
| `radiusPill` | `999px` | Capsules: pills, toggles, tabs |

Since the radius law (letters everywhere) the first three follow the em spacing scale — each is its letter's own em value, so it scales with the element's font size.

### Usage

```js
Card: { round: 'radiusCard' }                       // border-radius: 17px
Sheet: { round: 'radiusSheet radiusSheet 0 0' }     // mixed with passthrough '0'
Tab: { round: 'radiusPill' }                        // 999px capsule
Row: { borderTopLeftRadius: 'radiusSheet' }         // corner longhands resolve too
Avatar: { round: '100%' }                           // passthrough idiom, unchanged
```

Control HEIGHTS (`controlH`, `controlHCompact`) are not radii — they stay in `sizes.js`.

### Defining `shape` in your project

```js
// designSystem/shape.js
export default {
  radiusControl: '12px',
  radiusCard: '17px',
  radiusSheet: '24px',
  radiusPill: '999px',
}

// designSystem/index.js
import shape from './shape.js'
export default { ..., shape }
```

Radius names already living in a project's `sizes.js` continue to work via the fallback — migrate them to `shape.js` when you touch the project, don't extend the sizes pattern.

---

## sizes

A fixed-pixel reservoir for named dimension tokens that fall outside the ratio-based spacing scale. Where `spacing` generates values from `base × ratio^n`, `sizes` holds intentional constants (hairline borders, avatar circles, thumbnail slots, icon containers) whose values must not drift with scale changes. **Radius tokens have their own canonical namespace — `shape` (see above); `sizes` still resolves radius names only as the back-compat fallback.**

**When to use `sizes` vs `spacing`:**

| Namespace | Generation | Use |
|-----------|-----------|-----|
| `spacing` | `base × ratio^n` (phi = 1.618) | Layout rhythm — padding, margin, gap, generic width/height |
| `sizes` | Literal fixed px | Named UI primitives — avatars, thumbnails, icon containers, hairlines |

### Token catalog (brand defaults)

| Token | Value | Category |
|-------|-------|----------|
| `hairline` | `1px` | Dividers, thin borders |
| `hairline2` | `2px` | Slightly heavier dividers |
| `avatarXs` | `24px` | Micro avatar / user circle |
| `avatarSm` | `36px` | Small avatar |
| `avatarMd` | `48px` | Default avatar |
| `avatarLg` | `54px` | Large avatar |
| `avatarXl` | `72px` | Hero avatar |
| `thumbnailXs` | `56px` | Smallest media slot |
| `thumbnailSm` | `64px` | Small media slot |
| `thumbnailMd` | `80px` | Default thumbnail |
| `thumbnailLg` | `120px` | Large media slot |
| `iconXs` | `12px` | Micro icon container |
| `iconSm` | `16px` | Small icon container |
| `iconMd` | `20px` | Default icon container |
| `iconLg` | `24px` | Large icon container |
| `iconXl` | `32px` | Extra-large icon container |

The framework default config (`@symbo.ls/default-config`) also ships `grabberW` (`36px`) and `grabberH` (`5px`): the grabber pill of the phone sheet (`@symbo.ls/windows` `ModalPhoneSheet`). A brand replaces either by name. Both ship since default-config 3.14.793 (smbls 3.14.867).

### Runtime resolution

The scratch runtime (`getSequenceValue`) checks `CONFIG.sizes[value]` BEFORE the spacing-scale var path. Matching tokens return the **literal pixel string**, not a CSS variable:

```js
// ✅ width: 'avatarMd' → CSS output: width: 48px
// ✅ borderWidth: 'hairline' → CSS output: border-width: 1px
// NOT var(--spacing-AVATARMD) — that variable doesn't exist
```

- A leading dash negates a size like a spacing token: `outlineOffset: '-hairline2'` → `calc(2px * -1)`. A name registered with its own dash still matches first.
- Every string or number size is also published as a CSS variable, `--size-<name>` (`--<varPrefix>-size-<name>` with a var prefix), name case kept: `var(--size-hairline2)`, `var(--size-avatarMd)`. Props still resolve sizes to the literal value; the variables are for `calc()`, `style: {}` and third-party CSS.

### Usage

```js
// Component props — tokens resolve exactly like spacing tokens
Avatar: { boxSize: 'avatarMd' }                // 48px × 48px
SmallAvatar: { boxSize: 'avatarSm' }            // 36px × 36px
Divider: { borderWidth: 'hairline' }            // 1px
Thumbnail: { width: 'thumbnailMd', height: 'thumbnailMd' }  // 80px
Icon_1: { boxSize: 'iconLg' }                   // 24px
```

### Defining `sizes` in your project

Add `designSystem/sizes.js` to your project and export it from `designSystem/index.js`:

```js
// designSystem/sizes.js
export default {
  hairline: '1px',
  avatarSm: '32px',
  avatarMd: '44px',
  cardThumb: '96px',
}

// designSystem/index.js
import sizes from './sizes.js'
export default { ..., sizes }
```

A project with a hand-written `context.js` imports `designSystem/index.js` there (or `sizes.js` itself), never a copy of the table: a push carries only what the entry exports, so a token missing from the copy never reaches the platform (PROJECT_STRUCTURE.md → Design System).

The brand's `sizes.js` ships via the shared library and is available to all projects that include it. Override individual tokens by adding your own `sizes.js` — project tokens take precedence.

---

## spacing

Golden Ratio scale (1.618 default). Applies to `padding`, `margin`, `gap`, `width`, `height`, `boxSize`, `borderRadius`/`round`, `inset`, `top`, `left`, `right`, `bottom`, etc.

### Token stepping system

Each letter is a major step. Sub-numbers are minor increments between letters. The sequence flows continuously — each sub-step is one tone increase:

```
... X < X1 < X2 < Z < Z1 < Z2 < A < A1 < A2 < A3 < B < B1 < B2 < B3 < C ...
```

How many sub-steps exist between letters depends on the range — smaller ranges (W, X) have only 1-2 sub-steps, larger ranges (A, B, C) have up to 3.

**To increase slightly:** go up one sub-step (e.g. `A` → `A1`, or `B2` → `B3`)
**To increase moderately:** go up one letter (e.g. `A` → `B`)
**To decrease:** reverse direction (e.g. `B` → `A3`, or `A` → `Z2`)

| Token range | Approx px | Use |
|---|---|---|
| `W`-`W2` | 2-4 | Micro gaps, offsets |
| `X`-`X2` | 4-6 | Icon padding, tight gaps |
| `Z`-`Z2` | 10-16 | Compact padding |
| `A`-`A3` | 16-26 | Default padding, gutters |
| `B`-`B3` | 26-42 | Section padding |
| `C`-`C3` | 42-68 | Container padding, avatar sizes |
| `D`-`D3` | 68-110 | Large sections |
| `E`-`F` | 110-178 | Hero padding, max-widths |

Typography tokens use the same letter system for `fontSize`.

**The letters stop at the ends of the scale's `range`.** The default spacing range is `[-5, 15]`: `V` … `P` (`U` is -6, `Q` is 16). The default typography range is `[-3, 12]`: `X` … `M`. A design system can set its own `range` in `spacing.js` / `typography.js`. A letter outside it is no token (`gap: 'U'`, `maxWidth: 'Q'`): the declaration is dropped and the console names the token once, in every runtime. frank-audit FA305 reports it before a push. Use a letter inside the range, a `sizes` token, or a wider `range`.

### Shorthand spacing

```js
padding: 'A'           // all sides
padding: 'A B'         // vertical | horizontal
padding: 'A B C'       // top | horizontal | bottom
padding: 'A B C D'     // top | right | bottom | left
margin: '- - - auto'   // use '-' to skip a side
```

### Math in spacing

```js
Box: { padding: 'A+Z', margin: '-B', width: 'C+Z2' }
```

### Compound spacing

```js
padding: 'F+X2 - - -'    // top = F + 2*X, skip others
margin: 'D2+Y2 - B2+W -' // complex with multipliers
```

Config:

```js
spacing: { ratio: 1.618, subSequence: true }
```

### `flow:` and `align:` shorthands

Both are valid (resolved by the shorthand plugin / scratch transforms):

- `flow: 'y'` ≡ `flexFlow: 'column'`
- `flow: 'x'` ≡ `flexFlow: 'row'`
- `align: 'center center'` ≡ `alignItems: center; justifyContent: center` (space-separated)

Either form works — pick one and stay consistent.

---

## borders

The framework supports the `border:` shorthand — `packages/scratch/src/transforms/index.js:37` (`transformBorder`) parses space-separated tokens, resolves color tokens via `getColor`, accepts spacing keys, CSS vars, and CSS keywords. Use the shorthand freely for static, hand-written borders:

```js
// ✅ Shorthand — works, color token resolves
border: '1px solid border'
border: 'A solid neutral-30'
```

Use the split form when you need to make a single field reactive without recomputing the whole shorthand string, or when the color depends on theme/state and you want the css-in-props color resolver to apply per field:

```js
// ✅ Split — granular reactivity
borderWidth: '1px',
borderStyle: 'solid',
borderColor: (el, s) => s.active ? 'primary' : 'border'
```

Both forms are valid.

---

## shadows

`packages/scratch/src/transforms/index.js:88` (`transformBoxShadow`) follows the CSS shadow grammar exactly:

- **Within a single shadow:** space-separated tokens (`<offsetX> <offsetY> <blur>? <spread>? <color>? inset?`).
- **Between multiple shadows:** comma-separated.

Each token is resolved through the framework's value resolver: spacing keys (`A`, `B`, `C`, …), CSS vars, color tokens (`black.35`, `primary+10`), CSS units, and the `inset`/`none` keywords.

```js
// ✅ Single shadow — space-separated tokens
boxShadow: '0 0 C3 black.35'
boxShadow: '0 A B primary.2'

// ✅ Multiple shadows — comma-separated, each space-internal
boxShadow: '0 1px 2px black.1, 0 4px 8px black.05'

// ❌ Forbidden — comma WITHIN a single shadow is invalid CSS
boxShadow: '0, 0, C3, black .35'
```

Color tokens inside shadows resolve via `getColor`, so opacity dot-notation (`black.35`) and tone modifiers (`primary+10`) both work without defining a separate named token in `color.js`.

Use named shadow tokens via the `shadow:` prop — they live in `designSystem/shadow.js`:

```js
shadow: {
  soft: 'black.15 0px 10px 30px 0px',
  hard: ['black.25 0px 8px 16px 0px', 'black.35 0px 10px 24px 0px']  // [light, dark]
}
// component:
Card: { shadow: 'soft' }
```

---

## timing

| Token | Value | Use |
|---|---|---|
| `defaultBezier` | `cubic-bezier(.29, .67, .51, .97)` | Smooth ease-out |

Scale: `base: 150, ratio: 1.333` (perfect-fourth). Duration tokens use the same letter sequence (A, B, C...) in milliseconds.

```js
Box: { transition: 'B defaultBezier', transitionProperty: 'opacity, transform' }
```

`transition` supports comma-separated multi-transition values via smart splitting.

---

## animation

The scratch default animation config is empty — define your own in `designSystem/animation.js`. The default template includes `fadeInUp`, `fadeOutDown`, and `marquee`.

The framework default config (`@symbo.ls/default-config`) ships the keyframes of the `@symbo.ls/windows` modal: `modalIn` / `modalOut` for the centred sheet (since default-config 3.14.784), and `modalInUp` / `modalOutDown` for the phone sheet below `mobileL` (6.5% up from the bottom edge). `modalOut` and `modalOutDown` declare only a `to` frame, so an exit starts from where the element is. `modalInUp` / `modalOutDown` ship since default-config 3.14.793 (smbls 3.14.867).

### CSS shorthand syntax

```js
Modal:    { animation: 'fadeIn 2s ease-in-out' }
Ticker:   { animation: 'marquee 8s linear infinite' }
Spinner:  { animation: 'spin 1s linear infinite alternate' }
Skeleton: { animation: 'skeletonPulse I defaultBezier infinite' }     // design-system words work here too
Stack:    { animation: 'fadeIn B, slideUp C defaultBezier A' }        // a comma list is several animations
```

Parser token identification — every word resolves the way its longhand (`animationDuration`, `animationTimingFunction`, …) resolves it:
- **Name**: a key of the `animation` registry (keyframes); else the first word no other slot takes. A repeated keyword is the name, as CSS reads it (`ease ease 1s`).
- **Duration / delay**: a timing token of the active `timing` sequence (`A`, `B`, `I`, `-A`) or a CSS time (`2s`, `150ms`, a negative delay too). The first time is the duration, the second the delay.
- **Timing function**: `ease`, `linear`, `ease-in-out`, … , `cubic-bezier(...)`, `steps(...)`, or a named curve of the design system's `timing` (`defaultBezier`).
- **Iteration**: `infinite` or a number (fractional too: `2.5`).
- **Direction**: `normal`, `reverse`, `alternate`, `alternate-reverse`
- **Fill mode**: `none`, `forwards`, `backwards`, `both`. Unset: the element's own `animationFillMode`, else `backwards` when the last keyframe sets only `transform` / `translate` / `rotate` / `scale` / `opacity` at their natural values (identity, `opacity: 1`) and the direction does not reverse, else `both`. So an entry animation that ends at the natural state does not hold its last frame over the element's own `transform` / `opacity`.
- **Play state**: `running`, `paused`
- **`var()`, `env()`, `calc()`, a bare `--x`**: CSS types these only after substitution, so each takes the first open slot in the order duration, timing function, delay, iteration, direction, fill mode, play state (`fadeIn 900ms var(--ease-out)` → the easing). When no other word can be the name, the first one is the name (`var(--name) 1s`).
- A comma list is several animations, emitted as aligned longhand lists. The prop always emits longhands. A shorthand that names no animation (`'B ease-in'`) leaves the element's own `animationName` alone.

### Individual animation properties

```js
Box: {
  animationName: 'fadeIn',
  animationDuration: 'B',
  animationDelay: 'A',
  animationTimingFunction: 'ease-in-out',
  animationIterationCount: 'infinite',
  animationFillMode: 'both',
  animationDirection: 'alternate',
  animationPlayState: 'running'
}
```

### Inline keyframes

```js
Box: {
  animation: {
    from: { opacity: 0, transform: 'translateY(20px)' },
    to:   { opacity: 1, transform: 'translateY(0)' }
  }
}
```

### Custom animation in designSystem

```js
animation: {
  fadeInUp: {
    from: { opacity: 0, transform: 'translateY(12.5%)' },
    to:   { opacity: 1, transform: 'translateY(0)' }
  },
  marquee: {
    from: { transform: 'translateX(0)' },
    to:   { transform: 'translateX(-50%)' }
  }
}
```

---

## media

The scratch default config includes only 4 media tokens. The responsive breakpoints are added by the framework automatically.

### Default media tokens (from scratch)

| Token | Query |
|---|---|
| `tv` | `min-width: 2780px` |
| `light` | `prefers-color-scheme: light` |
| `dark` | `prefers-color-scheme: dark` |
| `print` | `print` |

### Responsive breakpoints (auto-generated)

| Token | Query | Direction |
|---|---|---|
| `screenL` | `max-width: 1920px` | down |
| `screenM` | `max-width: 1680px` | down |
| `screenS` | `max-width: 1440px` | down |
| `tabletL` | `max-width: 1366px` | down |
| `tabletM` | `max-width: 1280px` | down |
| `tabletS` | `max-width: 1024px` | down |
| `mobileL` | `max-width: 768px` | down |
| `mobileM` | `max-width: 560px` | down |
| `mobileS` | `max-width: 480px` | down |
| `mobileXS` | `max-width: 375px` | down |

`<` suffix = min-width (upward), starting just above the pair's width: `tabletL<` = `min-width: 1366.02px`, while `tabletL` (`max-width: 1366px`) keeps 1366px itself. So at every width exactly one of `@tabletL` / `'@tabletL<'` applies, fractional widths (page zoom, a non-integer device scale) included. All breakpoints have both variants (`'mobileL<'` = `min-width: 768.02px`, …). A project's own pairs in `designSystem/media.js` should follow the same rule: `X` = `max-width: Npx`, `'X<'` = `min-width: N.02px`.

Custom media tokens can be added in `designSystem/media.js`.

```js
Grid: {
  columns: 'repeat(4, 1fr)',
  '@tabletS': { columns: 'repeat(2, 1fr)' },
  '@mobileL': { columns: '1fr' }
}
Box: {
  '@dark':  { background: 'codGray' },
  '@light': { background: 'concrete' }
}
```

---

## icons & SVG

```js
icons: {
  search: '<svg>...</svg>'    // converted to sprite
},
semantic_icons: {
  logo: true                   // NOT converted to sprite (used as-is)
},
svg: {
  logo: '<svg>...</svg>'       // general SVG assets (decorative)
}
```

**viewBox.** The `Icon` component's outer `viewBox` follows the registered icon's W × H (`0 0 W H`), not a fixed `0 0 24 24` (visual change shipped in 3.14.844, noted in default-config 3.14.790). A wide icon (a wordmark, a logo) fills its element box; a square 24-grid icon draws as before. The icon's own origin (min-x, min-y) stays on the sprite `<symbol>` / inline nested `<svg>` that draws it. To get the old 24 × 24 fit on one Icon: `Icon: { name: 'logo', viewBox: '0 0 24 24' }` (a function value works too).

**Fit: contain, never stretch.** The fit is SVG's default `xMidYMid meet` (CSS `contain`) at both levels — the outer viewport and the sprite `<use>` / nested `<svg>`. An icon keeps its OWN proportions in a box of any aspect: it fills the box along one axis and is centred along the other, never distorted; nothing sets `preserveAspectRatio`. A wide mark (a 1.72 : 1 wordmark) paints at its own aspect in a 120 × 40, 40 × 120 or 60 × 60 box alike, with or without a `viewBox` pin. What changed in 3.14.844 is only its SIZE in a box wider than the icon (contain fit instead of a square as tall as the box). **To draw a wide mark smaller, size the box, not the viewBox:** `Icon: { name: 'wordmark', height: 'B', width: 'auto' }`. Pinning `viewBox: '0 0 24 24'` on a non-square icon does not fix a distortion (there is none); it only shrinks the drawing.

Default icon set: `symbols`, `logo`, arrow variants, `check`, `checkCircle`, chevron variants, `copy`, `eye`, `eyeOff`, `info`, `lock`, `minus`, `plus`, `search`, `send`, `smile`, `star`, `sun`, `moon`, `upload`, `video`, `x`, `moreHorizontal`, `moreVertical`.

### Sprite symbol ids — `smbls-icon-<key>`

Since smbls `<r35 version>` (with `@symbo.ls/scratch` and `@symbo.ls/default-config` of the same release). The icon / svg sprite writes each symbol under `smbls-icon-<key>` (`SPRITE_ID_PREFIX`, `spriteSymbolId(key)`), and the ids inside a symbol under `smbls-icon-<key>-<id>`. The sprite shares the page's id namespace: with a bare key, a page section `#close` lost its anchor and `getElementById('close')` to the `close` icon. The Icon and Svg atoms reference the new ids. **Breaking for hand-built references:** a `<use href="#<key>">` or a `getElementById('<key>')` built by hand names no sprite symbol now, and the icon paints nothing (a loud dev runtime warns once per key). Render the icon with the `Icon` component, or build the reference with the runtime's namer: `el.context.utils.spriteSymbolId(key)` in project code, `spriteSymbolId(key)` from `smbls` in module code. Bump `smbls` and `@symbo.ls/scratch` together: code that builds a sprite with `@symbo.ls/scratch` (`convertSvgToSymbol`) while the `smbls` bundle paints the icons must take both from one release, else the sprite has one id and the icons another, and every such icon paints nothing. `PREPARED_FORMAT` is 2: a page processes a format-1 prepared config again.

### Icon usage in components — STRICT (Rule 29 / Rule 62)

**ALWAYS use the `Icon` component referencing `designSystem.icons` by name.** Inline SVG via `html: '<svg ...>'` for icons is FORBIDDEN — bypasses the design system, breaks theme color resolution, breaks SSR, breaks brender hydration, duplicates SVG strings across components.

```js
// ✅ Correct
SearchBtn: { Icon: { name: 'search' } }
LogoMark:  { extends: 'Icon', icon: 'logo' }

// ❌ FORBIDDEN — html: SVG markup for an icon
HiddenIcon: { html: '<svg viewBox="0 0 24 24"><path d="..." /></svg>' }

// ❌ FORBIDDEN — tag: 'svg' inline component
InlineIcon: { tag: 'svg', viewBox: '0 0 24 24', children: [{ tag: 'path', attr: { d: '...' } }] }
```

If the icon doesn't exist in `designSystem/icons` yet, **add it there first**, then reference by name. Never inline. The `Icon` component handles size, color (resolves theme tokens), accessibility, and sprite rendering.

`Svg` component is for **decorative SVG backgrounds** (illustrations, hero patterns) — NOT for icons. Decorative SVG data lives in `designSystem/svg.js` / `svg_data.js`.

### `iconsLoader` — optional lazy-on-miss icon resolution

A design system MAY register icons after boot. Set an OPTIONAL
`designSystem.iconsLoader` and the `Icon` component asks it for any name that
misses `designSystem.icons`:

```js
// designSystem/index.js
iconsLoader: async (name) => {
  const chunk = await import('./icons.extra.js')   // your own split, your own map
  return chunk.default[name] || null               // string | { [name]: svg } | null
}
```

- The loader is called ONCE per name per design system; every element asking
  for that name shares the one in-flight promise.
- While it is pending the element keeps the `noIcon` placeholder and NO
  warning is printed.
- On resolve the entries go through the normal icon pipeline (sprite
  conversion + document sprite append) and every waiting element repaints.
- On `null`, an empty result, or a throw, the usual
  `[Icon] Unknown icon name …` warning is printed and the name is not retried.
- Without `iconsLoader` the behaviour is unchanged. It is opt-in, and no
  built-in design system defines it.

---

## cases

Cases are defined in `symbols/cases.js` (NOT in `designSystem/`) and added to `context.cases`. They are functions that evaluate conditions globally or per-element.

### Defining cases

```js
// symbols/cases.js
export default {
  isSafari: () => /Safari/.test(navigator.userAgent) && !/Chrome/.test(navigator.userAgent),
  isGeorgian () { return this?.state?.root?.language === 'ka' },
  isMobile: () => window.innerWidth < 768
}

// symbols/context.js
import cases from './cases.js'
export default { cases, /* ...other context */ }
```

Case functions receive `element` as `this` (and first arg), but must work without it (for global detection like `isSafari`).

### Using cases in components

```js
// $ prefix — global case from context.cases
Element: { $isSafari: { top: 'Z2', right: 'Z2' } }

// . prefix — props/state first, then context.cases
Button: { '.isActive': { background: 'blue', aria: { expanded: true } } }

// ! prefix — inverted
Card: { '!isMobile': { maxWidth: '1200px' } }
```

Cases work in both CSS props (css-in-props) and HTML attributes (attrs-in-props).

---

## CSS Custom Properties (vars)

Define initial CSS custom properties in designSystem:

```js
vars: {
  '--header-height': '60px',
  'sidebar-width': '280px',   // auto-prefixed to --sidebar-width
  gap: '1rem'                  // becomes --gap
}
```

Reference in props: `padding: '--gap'` → resolves to `var(--gap)`. A bare `--x` value is wrapped in `var()` — except on a property whose value IS a name (`scrollTimelineName`, `anchorName`, `containerName`, `viewTransitionName`, …), which keeps `--x` as written (since smbls `<r36 version>`; the list: SYNTAX.md → CSS Custom Properties).

Per element, set custom properties with the `vars` prop or a top-level `'--x'` key (static → the element's class, a function → inline and reactive; see SYNTAX.md → CSS Custom Properties). A custom property's name keeps its case in the emitted CSS (`--iconShift` is not `--icon-shift`).

---

## fonts

### Variable font (Google Fonts)

```js
font: {
  Inter: {
    url: 'https://fonts.googleapis.com/css2?family=Inter:wght@100..900&display=swap',
    isVariable: true,
    fontWeight: '100 900'
  }
}
```

### Variable font (self-hosted)

```js
font: {
  Inter: { url: '/fonts/Inter-Variable.woff2', isVariable: true, fontWeight: '100 900' }
}

// a font file kept in the project tree (designSystem/font.js):
font: {
  Inter: { url: new URL('../assets/fonts/Inter-Variable.woff2', import.meta.url).href, isVariable: true, fontWeight: '100 900' }
}
```

`new URL('<relative path>', import.meta.url)` works in every path: parcel (`smbls start` / `smbls build`) emits a hashed file, and `smbls push` uploads the file to the project (or reuses the same file already there) and publishes its platform URL (CLI.md → Sync data with platform).

### Traditional per-weight files

```js
font: {
  inter: [
    { url: '/fonts/Inter-Regular.woff2', fontWeight: 400 },
    { url: '/fonts/Inter-Bold.woff2', fontWeight: 700 }
  ]
}
```

### Multiple format fallbacks (array URL)

```js
font: {
  Exo2: [
    {
      url: ['Exo2-Medium.woff2', 'Exo2-Medium.woff'],
      fontWeight: '500',
      fontStyle: 'normal',
      fontDisplay: 'swap'
    }
  ]
}
```

Generates comma-separated `src` with auto-detected formats per URL.

### A same-width fallback face — `local` + `sizeAdjust` (since smbls 3.14.891)

While a web face loads (`fontDisplay: 'swap'`), its text paints in the next family of the stack. When that face has other widths, lines break in other places, and everything under them moves when the web face swaps in. A second family whose face is a system font scaled to the web face's width removes most of that move. Name it in the stack right after the web face:

```js
// designSystem/font.js
const range = 'U+10A0-10FF, U+1C90-1CBF, U+2D00-2D2F' // the script that the web face draws
export default {
  Brand: [
    { url: new URL('../fonts/Brand-Regular.woff2', import.meta.url).href, fontWeight: 400, fontDisplay: 'swap', unicodeRange: range }
  ],
  BrandFallback: [
    { local: ['Helvetica Neue', 'HelveticaNeue'], fontWeight: 400, sizeAdjust: '107%', unicodeRange: range }
  ]
}

// designSystem/font_family.js
export default {
  Default: { isDefault: true, value: ['"Brand"', '"BrandFallback"', '"Helvetica Neue"'], type: 'sans-serif' }
}
```

| Key | Writes | Value |
|---|---|---|
| `local` | `local('…')` sources, ahead of the `url()` ones (the browser takes the first source it can use) | a name or a list of names; a string with commas is ONE name |
| `sizeAdjust` | `size-adjust` | a percentage (`'107%'`) or a number (`107` = 107 %, never `1.07`) |
| `ascentOverride`, `descentOverride`, `lineGapOverride` | `ascent-override`, `descent-override`, `line-gap-override` | a percentage, a number, or `'normal'` |

- **`url` is optional when `local` is given.** A face with no url asks for no file: the CLI writes no preload link for it, and `faceWait` never holds a text for it.
- **Give the fallback face the `unicodeRange` of its web face.** With a wider range or none, the readers that follow the browser's face matching give it every later character of the stack, and the web family behind it gets no preload and no wait.
- **local() matches a font's full name or its PostScript name**, so each weight is its own name (`'Helvetica Neue Bold'`, `'HelveticaNeue-Bold'`). One face for every weight gives a bold text a synthesized bold that keeps the regular widths; one face per weight follows each weight's own widths.
- **Measure the scale.** Compare the widths of the same strings in both faces, per weight, then check the page at the widths where its text wraps. One scale seldom fits every weight and every text: the move gets smaller, not always zero.
- **A device without the local font** skips the face and keeps its own fallback, as before.
- **One fallback family per platform font.** A device takes the first family of the stack whose local font it has, so give each platform its own family, each with its own names and its own measured scale, right after the web face:

  ```js
  BrandFallbackNoto: [
    // a variable system font: one face for its whole weight range
    { local: ['Noto Sans Georgian Regular', 'NotoSansGeorgian-Regular'], fontWeight: '100 900', sizeAdjust: '98%', unicodeRange: range }
  ]
  // font_family.js: ['"Brand"', '"BrandFallback"', '"BrandFallbackNoto"', '"Helvetica Neue"']
  ```

  Read the names from the font file's name table (its full name and its PostScript name): a family name alone matches only on some browsers.
- **An older framework** writes such a face with `src: ;`, a rule the browser drops: no request, no error, the family is skipped.

### Text that waits for its own face — `faceWait` (since smbls 3.14.865)

A text drawn first in a fallback face and then again in its own face jumps: its width, line breaks and height change, and code that measured it measured the fallback. `faceWait` holds such text back until its own face is in.

| Where | Value | Effect |
|---|---|---|
| element prop | `faceWait: true` | the element and every text inside it stay unseen until the faces that draw that text are loaded |
| element prop | `faceWait: false` | this element does not wait, also under the design-system flag |
| element prop | `faceWait: (el, s, ctx) => …` | called each time the element renders (it is created, or its `if` opens), not on a state change: `true` and `false` act as above; any other answer, or a throw, counts as not set (the design-system flag decides) |
| design system | `faceWait: true` | every element with a text of its own waits for its own faces |
| design system | `faceWait: 'firstView'` | a fresh render's first view waits as one: the page stays unseen until the faces its layout asked for are in; no text waits on its own (below; since smbls 3.14.882) |
| every element | `el.facesReady()` | `Promise<FontFace[]>` of the faces that draw the element's text (below); no prop needed |

```js
// designSystem/index.js — every element with its own text waits
export default { color, theme, font, font_family, typography, spacing, faceWait: true }

// one part only
Headline: { faceWait: true, text: 'Le grand titre' }
```

- **How it hides.** A waiting element keeps its room: `visibility: hidden` (never `opacity` or `display`), through the attribute `data-smbls-face-wait="wait"`. Nothing around it moves when it shows.
- **The cap.** It waits 3 s at most per face, counted from the first element that asks for that face. Then it shows in whatever face is there. A face that fails to load counts as loaded. An element made after the cap shows at once.
- **Which face counts.** Each character is matched as the browser matches it: the family list, the style, the weight, then the face whose `unicode-range` holds the character. So a Georgian label waits for the Georgian subset only, a Latin label for the Latin subset only. A system font family is passed over; a generic family (`serif`, `system-ui`, …) ends the list. Of two equal faces, an inline one (a `data:` URL `src`, as on a pre-rendered page) counts first. A Google Fonts stylesheet that is still loading is waited for under the same cap.
- **Not drawn, no load.** An element with `display: none` (or inside a closed part) asks for no face. It stays unseen while it has no box, and it is checked again when it gets one, so the frame that opens it never paints the fallback face (since smbls 3.14.867). A `display: contents` element counts as drawn when its text is.
- **A text write checks again.** A new text (a language switch to a script whose subset is not in yet) waits like the first view.
- **A font change checks again** (since smbls 3.14.867). A `class`, `style` or `lang` write that gives a waiting element another font (its own node, a node it is in, or, for `faceWait: true`, a node inside it) checks it again in the next frame, before that frame paints. A write that keeps the font checks nothing. For a change no such attribute shows (a stylesheet rule added, another attribute a selector reads, a face added to `document.fonts`), call `el.checkFaces()`: it checks the element and every waiting element inside it again.
- **Print.** Under `@media print` a waiting element shows at once.
- **A pre-rendered page.** An element adopted from the built page (`el.getAdoption() === 'adopted'`, FRAMEWORK.md → In app code) never hides for its first view: the page already shows it in its own faces. A later text write waits as usual.
- **Server render.** A document without `document.fonts` (brender) does nothing: no wait is in the server markup.

**`el.facesReady()`** resolves with the list of faces when they are in, at the cap with the faces that are in so far, and at once with `[]` when no face applies. It never rejects. Every list it resolves with has `late` (since smbls 3.14.867, not enumerable): a promise of the faces that were still loading and came after all, or `null` when none was. Since smbls 3.14.870 it also watches a face the browser gave up as failed and then loaded after all: WebKit fails a face that is slower than its own font timeout (~3 s; `status` reads `'error'`) and loads it later. Such a face is watched for up to 10 s more and joins `late` once it reads `'loaded'`; a face that really failed stays out. Code that fits or measures text awaits it, measures once, and measures again only if a face came late:

```js
FitTitle: {
  text: (el, s) => s.title,
  onRender: async (el) => {
    const faces = await el.facesReady()
    if (!el.node) return
    el.call('fitText', el.node)          // one measurement, in the real face
    if (faces.late) faces.late.then(() => el.node && el.call('fitText', el.node))
  }
}
```

On an adopted element of a built page, `facesReady()` waits on the page's own `window.__smblsFacesReady` (FRAMEWORK.md → The page and the client boot) and asks for no face again.

#### The first view as one wait — `faceWait: 'firstView'` (since smbls 3.14.882)

With `true`, each held text keeps the fallback face's room. When its face comes, its width changes and what is already shown beside it (an icon after a label, a tab's rule, a right-aligned count) moves — a real app measured CLS 0.0021 on a filtered list (Chromium, face 1.5 s late) — and its checks cost a style read and a face match per text. `'firstView'` holds the first view as a whole instead, with no work per element:

```js
// designSystem/index.js
export default { color, theme, font, font_family, typography, spacing, faceWait: 'firstView' }
```

- **The gate.** When a fresh render's app root (create()'s root) goes into the document, `data-smbls-face-gate` on it hides the app's content (`opacity: 0` on the root's children, laid out, its room kept); the page's own markup and canvas outside the app stay as they are. After the layout that asks for its faces (before that frame paints) it goes if `document.fonts` is not `'loading'` and no Google Fonts stylesheet is on its way, else when they settle and a layout after it asks for nothing more — 3 s at most. While the first render is still building, each layout asks again. A face (or a font stylesheet) that fails counts as in. Faces already in (cached): the app shows in the frame that first lays it out, or a frame or two later while the browser reads them from its cache.
- **No element waits on its own.** Text written after the first view shows at once; put `faceWait: true` on the elements whose late text must wait (a headline in a face the first view does not use).
- **An app that hides itself until its data is in** (`opacity: 0` on its root or a node it is in, `visibility: hidden`, or no box; the root's own opacity is the app's) keeps the gate until a layout finds it seen, so the faces its labels ask for count.
- **Never over what was seen:** only the app's root, which no frame has painted when it goes in, is gated — not one built in place after a frame painted (`firstRender: { progressive: true }`); not a built page (`context.prerendered`, an adopted node, or brender's `<html data-smbls-paint-wait>` — brender's `faces.wait` covers its first view: no double wait).
- **Print** shows the page. The first view comes later and whole: first contentful paint and LCP move to the gate's end (at most the cap); while unseen the page is in the accessibility tree and takes focus, as under a built page's hold.

**Build size.** `faceWait` is an optional feature of `build.treeShakeFeatures` (CLI.md). The build leaves it out when no source names `faceWait` or `facesReady`. Since smbls 3.14.869 / cli 3.14.832, one part of it is a feature of its own, `faceWaitLinks`: the wait for a family stylesheet still on its way (the `<link data-smbls-font>` smbls writes for a font served by Google Fonts). A build that keeps `faceWait` leaves that part out when the design system's `font` table names no Google Fonts address — self-hosted faces only (676 B less minified, 255 B Brotli). `keep: ["faceWaitLinks"]` keeps it for a design system the build cannot read. Since smbls 3.14.882, the first-view gate is a feature of its own too, `faceWaitFirstView` (614 B Brotli of `smbls/core`, 2,851 B minified; left out, about 150 B Brotli stays, most of it the one report): kept only when the loaded configuration sets `designSystem.faceWait: 'firstView'`, which then refuses `drop`. A build that left it out and meets `'firstView'` at run time logs one `console.error` naming the option; the first view does not wait.

---

# Part 3 — CSS-in-Props Shorthands

Quick reference for the shorthand props the design system exposes.

## Layout

| Prop | Effect |
|---|---|
| `flow` | `display: flex` + `flexFlow` (`'x'`=row, `'y'`=column) |
| `wrap` | `display: flex` + `flexWrap` |
| `align` | `display: flex` + `alignItems justifyContent` (space-separated) |
| `round` | Alias for `borderRadius` — resolves `shape` tokens first, then `sizes`, then spacing letters, then passthrough (`'100%'`, `'0'`) |
| `boxSize` | `height width` (space-separated) |
| `size` | `inlineSize blockSize` (space-separated) |
| `widthRange` | `minWidth maxWidth` (space-separated) |
| `heightRange` | `minHeight maxHeight` (space-separated) |
| `minSize` | `minInlineSize minBlockSize` (space-separated) |
| `maxSize` | `maxInlineSize maxBlockSize` (space-separated) |
| `show` | If returns `false`, sets `display: none !important` |
| `hide` | If truthy, sets `display: none !important` |
| `shadow` | Resolves named shadow token from designSystem, outputs `boxShadow` |
| `verticalInset` | `top bottom` (space-separated) |
| `horizontalInset` | `left right` (space-separated) |
| `paddingBlock` | `paddingBlockStart paddingBlockEnd` |
| `paddingInline` | `paddingInlineStart paddingInlineEnd` |
| `marginBlock` | `marginBlockStart marginBlockEnd` |
| `marginInline` | `marginInlineStart marginInlineEnd` |

## Grid

| Prop | CSS Output |
|---|---|
| `area` | `gridArea` |
| `template` | `gridTemplate` |
| `templateAreas` | `gridTemplateAreas` |
| `column` | `gridColumn` |
| `columns` | `gridTemplateColumns` |
| `templateColumns` | `gridTemplateColumns` |
| `autoColumns` | `gridAutoColumns` |
| `columnStart` | `gridColumnStart` |
| `row` | `gridRow` |
| `rows` | `gridTemplateRows` |
| `templateRows` | `gridTemplateRows` |
| `autoRows` | `gridAutoRows` |
| `rowStart` | `gridRowStart` |
| `autoFlow` | `gridAutoFlow` |

## Color/Border/Shadow

| Prop | Behavior |
|---|---|
| `color` | Resolves color token (theme-aware) |
| `background` | Resolves color or gradient token (theme-aware) |
| `backgroundColor` | Resolves color token (theme-aware) |
| `backgroundImage` | Resolves gradient with color tokens; supports file lookup |
| `borderColor` | Resolves color token (theme-aware) |
| `borderTopColor` | Resolves color token (theme-aware) |
| `borderBottomColor` | Resolves color token (theme-aware) |
| `borderLeftColor` | Resolves color token (theme-aware) |
| `borderRightColor` | Resolves color token (theme-aware) |
| `border` | Parses `width style color` with token resolution |
| `borderTop`/`Bottom`/`Left`/`Right` | Same parsing as `border` |
| `outline` | Same parsing as `border` |
| `textStroke` | Sets `WebkitTextStroke` with color resolution |
| `shadow` | Resolves named shadow from designSystem |
| `boxShadow` | Parses shadow with color token resolution |
| `textShadow` | Parses shadow with color token resolution |
| `columnRule` | Same parsing as `border` |

## Misc

| Prop | Behavior |
|---|---|
| `overflow` | Also sets `scrollBehavior: 'smooth'` |
| `cursor` | Supports file lookup for custom cursor images |
| `transitionProperty` | Also sets `willChange` to same value |
| `scale` | A CSS prop beside `rotate` and `translate` (since smbls `<r36 version>`): the value is written as given — `scale: 1.5` → `scale: 1.5` (no unit), `'1.2 0.8'`, `'none'`; `'--x'` → `var(--x)`. Before, a flat `scale` was dropped (only the dev dropped-CSS warning said so) |

---

## Pseudo-selectors & states in props

```js
Button: {
  theme: 'primary',
  ':hover':       { opacity: '0.85' },
  ':active':      { opacity: '0.75' },
  ':focus':       { outline: 'solid X primary' },
  '::placeholder':{ color: 'gray+68' },
  '.isActive':    { theme: 'primary', background: 'blue' },
  '.disabled':    { opacity: '0.5', pointerEvents: 'none' },
  '@dark':        { background: 'darkBlue' },
  '@mobileL':     { fontSize: 'Z' }
}
```

### CSS combinator selectors in props

```js
Container: {
  '> *:not(:first-child)': { marginTop: 'A' },
  '+ div': { paddingTop: 'B' }
}
```

A key that starts with `>`, `+`, `~` or `*` is a selector block, as a key that starts with `:`, `@`, `&` or `[` is: `'> *'` → `.cls > *`, `'+ div'` → `.cls + div`, `'~ .note'`, `'* span'`. It works in a `.isX` block and with function values, and an `extends` base and the instance that both declare `'> *'` merge their blocks. Since smbls `<r36 version>` (`@symbo.ls/element`): on older runtimes such a key produced no rule and no warning — write `'& > *'` / `'& + div'` there, which every runtime compiles.

---

## Transition properties

```js
Box: {
  transition: 'B defaultBezier',
  transitionProperty: 'opacity, transform',  // also sets willChange
  transitionDuration: 'A',
  transitionDelay: 'Z',
  transitionTimingFunction: 'ease-in-out'
}
```

`transition` supports comma-separated multi-transition values via smart splitting.

---

# Part 4 — Configuration

## Full config example

```js
const designSystemConfig = {
  color: {
    primary: '#1f6feb',
    text:    ['#0b0b0b', '#f5f5f5'],   // [light, dark] adaptive — dark ink first (light scheme), light ink second (dark scheme)
    accent:  { '@light': '#ff7a18', '@dark': '#ffb347' }
  },
  gradient: {
    'my-gradient': 'linear-gradient(to right, #ff7a18, #ffb347)'
  },
  theme: {
    document: { color: 'text', background: 'primary.02' },
    button: {
      color: 'text',
      background: 'primary',
      ':hover':  { background: 'primary.85' },
      '@dark':   { background: 'primary.6' },
      '.active': { background: 'primary' }
    }
  },
  typography: { base: 16, ratio: 1.25, subSequence: true },
  spacing:    { ratio: 1.618, subSequence: true },
  sizes: {
    hairline:   '1px',
    avatarMd:   '48px',
    thumbnailMd:'80px',
    iconLg:     '24px'
  },
  timing:     { base: 150, ratio: 1.333, unit: 'ms', subSequence: true },
  font: {
    Inter: { url: '/fonts/Inter-Variable.woff2', isVariable: true, fontWeight: '100 900' }
  },
  font_family: {
    primary: { value: ['Inter'], type: 'sans', isDefault: true },
    system:  { value: ['"Helvetica Neue"', 'Helvetica', 'Arial'], type: 'sans-serif' }
  },
  icons: { search: '<svg>...</svg>' },
  svg:   { logo: '<svg>...</svg>' },
  shadow: {
    soft: 'black.15 0px 10px 30px 0px',
    hard: ['black.25 0px 8px 16px 0px', 'black.35 0px 10px 24px 0px']  // [light, dark]
  },
  animation: {
    fadeIn: { from: { opacity: 0 }, to: { opacity: 1 } }
  },
  media: {
    mobile: '(max-width: 768px)',
    desktop: '(min-width: 1024px)'
  },
  useVariable:       true,
  useReset:          true,
  useFontImport:     true,
  useIconSprite:     true,
  useDocumentTheme:  true,
  useDefaultConfig:  true,
  globalTheme: 'dark'  // 'dark', 'light', or 'auto'
}
```

### Valid top-level config keys

```
color, gradient, theme, typography, spacing, sizes, timing,
font, font_family, icons, semantic_icons, svg, svg_data,
shadow, media, grid, class, reset, unit, animation, vars
```

Do NOT wrap these under `props` or other wrappers.

## Design system flags

| Flag | Default | Effect |
|---|---|---|
| `useReset` | `true` | Apply CSS reset |
| `useVariable` | `true` | Emit CSS custom properties for all tokens |
| `useFontImport` | `true` | Load font entries via @font-face |
| `useIconSprite` | `true` | Inline the icons SVG sprite into the DOM |
| `useSvgSprite` | `true` | Inline SVG sprite definitions |
| `useDefaultConfig` | `true` | Merge smbls default design system config |
| `useDocumentTheme` | `true` | Apply document theme to `<html>` |
| `useDefaultIcons` | `true` | Include default icon set |
| `verbose` | `false` | Suppress design system debug output |
| `focusableRing` | unset | The keyboard focus ring of every built-in that extends `Focusable` (`Button`, `Link`, `Input`, `Select`, …). Unset / `true`: the default `solid X currentColor` outline. A string sets the `:focus-visible` outline (`'hairline2 solid black'`); `{ outline, outlineOffset }` sets either or both. Values resolve like the same string on a component (size tokens, colour tokens with their theme). `false`: no ring (for a design system that paints its own, e.g. a box-shadow ring). A component's own `':focus-visible': { outline, outlineOffset }` still replaces each key. `Checkbox` / `Radio` / `Toggle` mirror the ring onto their visible box, also with `false` |

**`createConfig(name, overrides, { cleanBase })` strips ALL of these flags (plus `globalTheme`) from whatever base it clones** — they never inherit into an isolated secondary-app config, cleanBase or not. A secondary app (embedded iframe, multi-DS page) that wants its own reset, font import, icon sprite, or document-theme behavior must set the flags explicitly in the `overrides` it passes to `createConfig` / its own `config.js` — silently expecting them to carry over from the primary is a common source of "fonts don't load in the iframe" / "no CSS reset in the embedded app" bugs.

---

## Project config (top-level)

```js
// config.js — influences the resolver only; the runtime store comes
// from scratch CONFIG.
export default {
  useDocumentTheme: true,
  globalTheme: 'auto',
  themeStorageKey: 'my-app-theme'
}
```

---

## Switching theme at runtime — registered project function

```js
// functions/switchTheme.js — import-safe at module top
import { changeGlobalTheme } from 'smbls'

export function switchTheme () {
  const current = this.context.globalTheme === 'dark' ? 'light' : 'dark'
  changeGlobalTheme(current, this.context.designSystem)
  try {
    (this.context.window || window).localStorage.setItem('my-app-theme', current)
  } catch (e) {}
}
```

Wired in components:

```js
ThemeToggle: {
  extends: 'Button',
  onClick: (e, el) => el.call('switchTheme')
}
```

From editor/framework code (import-safe):

```js
import { changeGlobalTheme } from 'smbls'
changeGlobalTheme('dark')                                     // forced
changeGlobalTheme('auto')                                     // OS-follow
changeGlobalTheme('ocean')                                    // custom scheme — must exist in designSystem/theme.js
changeGlobalTheme('light', otherApp.context.designSystem)     // cross-app targeting
```

---

# Part 5 — Runtime APIs

```js
import { init, reinit, applyCSS, updateVars } from 'smbls'

init(designSystemConfig)                       // Setup design system (called once by create())
reinit(updatedConfig)                          // Update design system at runtime
applyCSS('.my-class { color: red }')           // Inject raw CSS
updateVars({ color: { primary: '#ff0000' } })  // Update CSS variables only
```

---

# Part 6 — Common mistakes (design-system-specific)

- **NEVER use UPPERCASE keys** (`COLOR`, `THEME`, `TYPOGRAPHY`, etc.) — always lowercase. UPPERCASE is deprecated and banned (Rule 0).
- Do NOT nest config under `props` or other wrappers.
- Use `font_family` (snake_case) not `fontFamily` in config.
- Define `typography` and `spacing` if you use tokens like `A`, `B2`, or `C+Z`.
- Use named color tokens, not raw hex, for all interactive/semantic colors (Rule 27).
- Dot-notation for opacity: `color: 'white.7'` (not `'white .7'` with space).
- `flow: 'x'` or `flow: 'y'` (not `flow: 'row'` or `flow: 'column'` — though those work too).
- `align: 'center center'` (space-separated: alignItems justifyContent).
- `round` is the shorthand for `borderRadius` — precedence: `shape` named token → `sizes` named token (back-compat) → spacing letters (em-relative) → passthrough (`'100%'`, `'0'`). Prefer `shape` tokens (`radiusControl`/`radiusCard`/`radiusSheet`/`radiusPill`) for product geometry; letters shrink with small fonts.
- `shadow` resolves from designSystem; `boxShadow` takes raw shadow syntax with color tokens.
- `backdropFilter` must use `style: { backdropFilter: 'blur(10px)' }` to avoid text leak (css-in-props bug on this specific property).
- Colors in `border` syntax: `border: '1px solid gray.5'` — the color token is resolved.
- **NEVER inline SVG via `html:` for icons** — use `Icon` component referencing `designSystem.icons` (Rule 29 / Rule 62).
- **NEVER write `setAttribute('data-theme', …)` from project code** — `changeGlobalTheme()` only (Rule 50).
- **NEVER store `globalTheme` / `theme` / `darkMode` in root state** — read from `el.context.globalTheme` (Rule 50).
- **Branded core colors** — pair every brand-tinted base (`color.black: '#10241A'`) with explicit `theme.document.@dark` / `@light` overrides using `neutral+45` / `neutral-45` modifiers. Otherwise the tint propagates to every surface.
