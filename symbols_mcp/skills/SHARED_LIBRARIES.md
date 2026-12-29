# sharedLibraries

sharedLibraries allows projects to inherit components, functions, methods, state, designSystem, pages, files, snippets, and dependencies from external library projects. Libraries are merged into the consuming app's context at runtime — no manual re-exports needed.

This file documents the **merge engine** — input shapes, runtime merge algorithm, lockfile, `link` vs `destDir` semantics, `sideEffects: true` mechanics, `smbls libs` command reference, drift detection internals. For the **workspace topology** that uses this engine — multi-app monorepo layout, the two project shapes (flat library vs full app), the `symbols.json` + `sharedLibraries.js` two-file contract, no-transitive-resolution, the new-app-in-workspace checklist — read [WORKSPACE.md](./WORKSPACE.md).

**CRITICAL: When shared libraries are fetched from the platform, both `sharedLibraries.js` and `.symbols_local/libs/` folders are strictly READONLY — they are overwritten on every `smbls fetch`/`smbls sync`.** To override shared library components, define them in your local project files (app always wins).

`sharedLibraries.js` can be manually edited for custom linking to local folders (advanced use case), but fetched content must never be modified.

---

## Parcel tree-shaking — shared components need `sideEffects: true`

When a shared-package component is referenced ONLY by DOMQL string-key lookup at runtime (e.g. `AppAssistant: {}` at the app root), Parcel's tree-shaker may strip the component because the static analysis can't prove the export is used. Symptom: an empty `<div data-key="Foo"></div>` with no class, no children, no merged props.

Fix: put a `package.json` at the root of any shared-package directory with `"sideEffects": true`.

```json
{
  "name": "@symbo.ls/editor-shared",
  "version": "3.14.0",
  "private": true,
  "type": "module",
  "main": "./context.js",
  "sideEffects": true
}
```

After adding, do a full Parcel restart on every downstream app: `rm -rf .parcel-cache dist`, then respawn the dev server so the module graph re-analyzes under the new flag. See RULES.md Rule 57 for defense-in-depth (inlining positioning props at the consumer site).

---

## Key Format: `owner/key`

All shared library identifiers use the `owner/key` format. Default owner is `system`.

| Input | Normalized |
|---|---|
| `system/default` | `system/default` |
| `default` | `system/default` |
| `default.symbo.ls` | `system/default` (deprecated) |
| `myorg/mylib` | `myorg/mylib` |

The `.symbo.ls` suffix is deprecated and stripped automatically.

### Two owners, one key

Different owners can use the same key — `system/brand` and `acme/brand` are two libraries. The CLI never drops the owner. Every local name carries it:

| Where | Name | `system/brand` | `acme/brand` |
|---|---|---|---|
| Fetched folder | `.symbols_local/libs/<owner>--<key>/` | `system--brand/` | `acme--brand/` |
| npm package (fetch links it into `node_modules`; `smbls libs add` imports it) | `@symbo.ls/<key>` for `system`, `@symbo.ls/<owner>-<key>` for any other owner | `@symbo.ls/brand` | `@symbo.ls/acme-brand` |
| Import binding in `sharedLibraries.js` | camel case of the folder name | `systemBrand` | `acmeBrand` |
| `.symbols_local/lock.json` keys | `<owner>/<key>` | `system/brand` | `acme/brand` |

The owner comes from the platform, which names it with every library. A library entry without an owner (an older server) is filed under its record id, never under a guessed `system`.

Resolving a key to a platform library:

- `owner/key` resolves to that owner's library or to nothing — never to another owner's library of the same key.
- A bare key in `symbols.json` or in a `smbls libs ...` command means `system/<key>`.
- A bare key typed to `smbls project libs add|remove` resolves only when exactly one library uses it. When several owners use it, the command lists them (`owner/key` + id) and exits without a change — name the owner or pass the id.
- At runtime, a library the app loads from the platform API (when its cached copy is missing) is searched under its owner only (`system` for a bare key). Since smbls 3.14.865 (utils 3.14.856); before, the search took the first library of that key under any owner.

---

## Configuration

### symbols.json

Four supported input shapes (all normalize to a canonical entry shape):

```json
// 1. Array of strings (owner/key or bare key) — cloud, latest
"sharedLibraries": ["system/default", "system/landing"]

// 2. Object key:version — cloud, pinned
"sharedLibraries": { "system/default": "1.0.0" }

// 3. Object key:config (cloud) — version + optional destDir for scaffold relocation
"sharedLibraries": { "system/default": { "version": "1.0.0", "destDir": "./custom" } }

// 4. Object key:config (linked) — point at a sibling source-of-truth folder
"sharedLibraries": { "acme/brand": { "link": "../brand" } }
```

All formats normalize keys to `owner/key` via `normalizeLibraryKey()`.

`normalizeSharedLibrariesConfig` returns entries shaped:

```js
{ key, version, link, destDir, ignoreList, mode }
// mode = 'linked'  when `link` is set
// mode = 'cloud'   otherwise
// + transitive, only when the entry names it (see Link options below)
```

### Link options: `ignoreList` and `transitive`

The object form (shapes 3 and 4) can carry two link options beside the source fields. They say how this project uses the library, not where the library comes from. `smbls push` writes them to this project's platform record (`libraryOptions`), and the platform applies them when it serves the project.

```json
"sharedLibraries": {
  "acme/brand": { "link": "../brand" },
  "acme/app-core": { "ignoreList": ["pages"], "transitive": false },
  "acme/app-kit": { "transitive": false }
}
```

| Option | Value | Effect |
|---|---|---|
| `ignoreList` | paths, e.g. `"pages"`, `"designSystem/color/secret"` | this project does not take these parts of the library (see [What Gets Merged](#what-gets-merged)) |
| `transitive` | `true` (the default) or `false` | `false`: a project that reaches the library only THROUGH this project does not get it |

**The platform walk is transitive.** When the platform serves a project, it gives the project its own libraries AND the libraries those libraries link (nested links). Say `acme/docs` links `acme/landing`, and `acme/landing` links `acme/app-kit`. Then `acme/docs` gets `acme/app-kit` too: its components, its pages and its payload size. `"transitive": false` on the landing's `acme/app-kit` entry stops that. The landing still gets the kit. `acme/docs` does not, and the libraries the kit links do not reach `acme/docs` through it either. A project that needs the kit links it directly. The local merge is different: it never walks nested libraries (see [WORKSPACE.md](./WORKSPACE.md#no-transitive-resolution--each-consumer-declares-every-dep-directly)).

- **Declare it in `symbols.json` only.** `sharedLibraries.js` cannot carry `transitive`: the option has no local meaning.
- **`true` or `false`, nothing else.** Any other value (`"false"`, `0`, `null`) stops the push before it writes anything.
- **To pass a library on again, set `"transitive": true`.** Deleting the key keeps the value the platform record already stores.
- **One write.** `smbls push` links a library that carries options in the same platform write that sets them, before the content push, and prints `linked with its options in one write`. It never links such a library first and sets its options after: every project that links this one would get the library in between.
- **A platform server that does not know `transitive` refuses it.** The push then stops before it links anything, names the libraries that are NOT linked, and writes nothing. Push again when the server supports the option. A server that takes the write but does not store `transitive: false` gets the link undone at once, and the push stops.
- **A CLI that does not know `transitive` ignores it** and links the library plainly, so the library passes on. Push a project that declares `transitive: false` only with a CLI whose push prints the one-write line above.
- **`smbls libs add` / `smbls libs link` never link a `transitive: false` library on the platform.** A plain link cannot carry the option. They write `symbols.json` and tell you to run `smbls push`. A re-add or a re-link keeps the entry's `ignoreList` and `transitive`.
- **`smbls project libs add` is a plain link.** It sends no options. Never use it for a library that must not pass through.

### `link` vs `destDir` (load-bearing distinction)

| Field | Semantic | Behavior in `scaffoldSharedLibraries` |
|---|---|---|
| `link: "../brand"` | "Use this folder as the source. Never scaffold over it." | **Skipped** — `toFS` is never called for this entry. The runtime imports from the link target. |
| `destDir: "../brand"` | "Scaffold the cloud payload to this folder instead of the default." | Scaffolds with `overwrite: true` — **clobbers contents on every fetch**. |

`destDir` was the only option historically. It has a real footgun: pointing it at a real source folder will overwrite that folder. **Use `link` for sibling-project workflows.** `destDir` remains supported for relocating the scaffold target to a custom local path.

### Lockfile (`.symbols_local/lock.json`)

| Field | Set by | Purpose |
|---|---|---|
| `sharedLibraryVersions: { "<owner>/<key>": "<version>" }` | `smbls fetch` | Skip re-scaffold when version unchanged |
| `sharedLibraryIds: { "<owner>/<key>": "<record id>" }` | `smbls fetch` | A folder is reused only when it was fetched from the same record; otherwise it is cleared and fetched again |
| `sharedLibraryModes: { "<owner>/<key>": "linked" \| "cloud" }` | `smbls libs link/add/remove` | Tell `fetch` which entries are user-owned and must be left alone |
| `pulledAt`, `etag`, `projectId`, `version`, `branch` | `smbls fetch` | Snapshot metadata |

### sharedLibraries.js (auto-generated on fetch/sync)

The CLI generates this file automatically after `smbls fetch`/`smbls sync`. Since cli `<r35 version>` each entry names its library by its platform key (see "sharedLibraries.js — canonical shape" below):

```js
// sharedLibrariesMode: 'npm' (the default) — fetch links node_modules/<package> to the fetched folder
import acmeBrand from '@symbo.ls/acme-brand/context.js'
import systemBrand from '@symbo.ls/brand/context.js'

export default [{ key: 'acme/brand', library: acmeBrand, ignoreList: [] }, { key: 'system/brand', library: systemBrand, ignoreList: [] }]
```

```js
// sharedLibrariesMode: 'local' — relative paths into the fetched folders
import systemDefault from '../.symbols_local/libs/system--default/context.js'

export default [{ key: 'system/default', library: systemDefault, ignoreList: [] }]
```

This file is overwritten on every fetch/sync. To customize behavior, override components/state/designSystem in your local project files instead.

### File Structure After Fetch

Directory names use `owner--key` format (double dash separator):

```
.symbols_local/libs/
  system--default/        # owner--key directory convention
    context.js
    components/
    designSystem/
    ...
```

The `owner--key` directory convention matches mermaid hosting URLs (`key--owner.preview.symbols.app`).

### context.js

The `sharedLibraries` array is included in the context export:

```js
import sharedLibraries from './sharedLibraries.js'
import * as components from './components/index.js'
import * as functions from './functions/index.js'
// ...

export default {
  sharedLibraries,
  components,
  functions,
  // ...
}
```

---

## Runtime Merge

### Entry Point

`smbls/src/createDomql.js:42-44`:

```js
if (context.sharedLibraries && context.sharedLibraries.length) {
  prepareSharedLibs(context)
}
```

This runs early in context initialization, **before** designSystem, state, components, and pages are prepared.

### Merge Logic

`smbls/src/prepare.js`:

```js
export const prepareSharedLibs = (context) => {
  const sharedLibraries = context.sharedLibraries
  for (let i = 0; i < sharedLibraries.length; i++) {
    const sharedLib = sharedLibraries[i]
    for (const key in sharedLib) {
      if (isObject(sharedLib[key]) && isObject(context[key])) {
        if (key === 'designSystem') {
          deepDefaults(context[key], sharedLib[key])
        } else {
          for (const k in sharedLib[key]) {
            if (!(k in context[key])) context[key][k] = sharedLib[key][k]
          }
        }
      } else if (!(key in context)) {
        // the app's own container, never the library's object (see below)
        context[key] = isObject(sharedLib[key]) ? { ...sharedLib[key] } : sharedLib[key]
      }
    }
  }
}
```

**The app ALWAYS wins.** Shared libraries only fill in missing keys (`!(k in context[key])`). designSystem uses `deepDefaults` which fills nested gaps while preserving all local values.

**A library object is never written.** The app never holds a library's own object:

- A bag the app does not have (`components`, `pages`, `functions`, `methods`, `snippets`, `state`, `files`, `dependencies`, `globalScope`, or any other key) lands as the app's own container, a shallow copy. A later library fills the app's copy, and so does the boot when it revives the bag's code. The values inside stay shared, as the add-missing merge always shares them.
- What `deepDefaults` fills into the design system is a copy, all the way down. This is also true when the app has no `designSystem` and takes a library's whole. `polyglot.translations` work the same way (see [Polyglot translations](#polyglot-translations)).
- An ignore path holds at every depth, also inside a bag the app does not have (`ignoreList: ['designSystem/color/secret']`).

So a second app that links the same library payload, and the livesync re-init that reads it again, see the library as it was published. One library object can serve many apps: the runtime registers every linked library on the realm-wide `__SMBLS_PKGS__` registry (the first registration wins), a frank dynamic-import facade (`await import('@symbo-ls/<key>/…')`) reads that registry, and one server process renders many projects. The server renderer (brender) takes back the entries a render's libraries added when that render ends (a render that throws or times out included), so a facade in one project's render answers that project's libraries only. The framework packages and everything else a render registers stay for the whole process. In one page, the first registration still wins: the registry key is the bare package name (`@symbo-ls/<key>` — no owner, no version), so two apps in one page that link two different libraries under one key both get the first one through a literal `await import(…)`. Give such libraries different keys.

**Each boot starts from its own defaults.** `create()` gives an app that brings no `components`, `pages`, `state`, `router` or `define` its own new container for each. The merge and the runtime write into these containers, so one boot never sees another boot's libraries through them.

**A prototype key never merges.** A library payload is parsed JSON, where `__proto__` is an ordinary key. The merge drops a key named `__proto__`, `constructor` or `prototype` in every bag it copies: the top level, the add-missing merge, `designSystem` and `polyglot.translations` at every depth, the scoped and bound copies of a library's code, and the files map. Such a key never reaches `Object.prototype`, never sets the prototype of an app's bag, and never lands in the app.

The loop above is the core, simplified. The real merge is `mergeSharedLibraries` in `@symbo.ls/utils` (`smbls/packages/utils/sharedLibraries.js`): it also merges `system/default` — the base library — LAST, whatever its position in the array, and ranks the default font family claim the same way (see [Order of Precedence](#order-of-precedence)). And it merges a library's `polyglot.translations` language by language and key by key, like `designSystem`, not by the missing second-level keys of the loop above (see [Polyglot translations](#polyglot-translations)).

### Per-context library registry

A declared library that a published function imports is found through two registries:

1. **The context's own map** — `context.globalScope[Symbol.for('smbls.libraryPackages')]`, a non-enumerable `spec -> view` map. Each view is a shallow, per-context copy of one `sharedLibraries` entry; its code bags (`functions`, `methods`, `snippets`) are copies bound to the library's own globalScope in THIS context (else the context's).
2. **The process-global `globalThis.__SMBLS_PKGS__`** — the RAW library objects; the first registration wins. No context is ever reachable from it.

An import BINDING at the top of a file (`import lib from '@symbo-ls/<lib>/context.js'`, `import { fn } from '@symbo-ls/<lib>/functions/x.js'`) reads the context's map before the process-global one; a binding from a bag folder (`components`, `functions`, `methods`, `pages`) reads the merged `context.<bag>` before both, and one from `designSystem` reads `context.designSystem`, then the process-global registry. A literal `import('@symbo-ls/<lib>/…')` in a function body reads only the process-global registry (see [Merge Logic](#merge-logic)).

Both registries key a library under both scope spellings (`@symbo-ls/<key>` and `@symbo.ls/<key>`) of:
- its PRIMARY name: `key`, else `name`, else `__libraryKey`;
- every npm-scoped identifier it carries, as an alias: `__libraryName`, and `__libraryKey` / `name` when they are `@symbo-ls/…` / `@symbo.ls/…`.

`__libraryName` is the library's npm package name. Frank stamps it from the library's `package.json` at the library's own push (only an `@symbo-ls/…` / `@symbo.ls/…` name), and the runner stamps it when it resolves a library. So a consumer that imports `@symbo-ls/acme-ui/…` reaches a library whose record key is different.

Every primary registers before any alias, so an alias never takes a slot another library owns by record key. When two libraries claim the same alias, the first keeps it and smbls warns: `shared library "<b>" also claims <spec>, which "<a>" already owns`.

Do not write either registry from project code, and do not read `__SMBLS_PKGS__` to reach a library's functions: the raw object's bags are bound to no context. Call the function through `el.call('name')`.

### deepMerge Behavior

`deepMerge` is the ELEMENT-DEFINITION merge (extends chains). The shared-library merge above never calls it, so its `METHODS_EXL` filter does not apply to library bags — the library merge has its own guard for method names, see [Methods named like built-in element methods](#methods-named-like-built-in-element-methods).

`smbls/packages/utils/object.js:61-76`:

```js
export const deepMerge = (element, extend, excludeFrom = METHODS_EXL) => {
  for (const e in extend) {
    if (_startsWithDunder(e)) continue       // skip __private
    if (excludeFrom.includes(e)) continue    // skip excluded keys
    const elementProp = element[e]
    const extendProp = extend[e]
    if (isObjectLike(elementProp) && isObjectLike(extendProp)) {
      deepMerge(elementProp, extendProp, excludeFrom)  // recursive
    } else if (elementProp === undefined) {
      element[e] = extendProp  // only fill undefined slots
    }
  }
  return element
}
```

Key rules:
- **App always wins** — only merges when the app property is `undefined`
- Skips `__` prefixed properties
- Recursively merges nested objects
- Skips METHODS_EXL keys: `node`, `context`, `extends`, `__element`, `__ref`, and all element/state/props methods — when merging element definitions only

---

## Order of Precedence

Libraries are processed sequentially. First library fills undefined slots, second fills remaining, etc. — except `system/default`, which always goes last.

```
App's own context   (highest priority — never overwritten)
  ↑
sharedLibraries[0]  (fills undefined slots)
  ↑
sharedLibraries[1]  (fills remaining undefined slots)
  ↑
system/default      (the BASE library — merges last, wherever it sits in the array)
  ↑
Framework defaults  (@symbo.ls/default-config design system; UIKit atoms in prepareComponents)
```

**`system/default` is the base, not a library you chose.** Every platform project starts linked to it. It fills only what no linked library defines: a brand library's `color.title`, `theme.document`, icons, components — every name both define — outrank system/default's, whatever the order of the links. Recognised by its key in any spelling (`default`, `system/default`, `default.symbo.ls`; the published payload carries the bare `default`). Another owner's library keyed `default` is an ordinary library.

**Locally the base needs a key too.** No library folder on disk names itself. The merge reads the library payload's own `key`, else the `key` of its wrapped `sharedLibraries.js` entry (`{ key: 'system/default', library: systemDefault, ignoreList: [] }`, written by the CLI since cli `<r35 version>`). Under `smbls start` the runner stamps `key: "default"` on a library it can prove is `system/default` — its `symbols.json`, its npm package `@symbo.ls/default`, or the `system--default` folder `smbls fetch` scaffolds (runner 3.14.612) — so the base merges last there, as in production. Since runner `<r35 version>` a declared entry key decides which library is the base: `acme12/default` installed as `@symbo.ls/default` is not stamped; an entry keyed `default` or `system/default` is the base in any folder. The folder proof counts only for an entry with no key. An existing payload `key` is never overwritten.

**The default font family claim follows the same ranking.** `fontFamily.<key>.isDefault` is a claim that competes across keys, so it is ranked on its own: the app's own claim wins; else a linked library's claim wins over system/default's `Default`; between two linked libraries, the order scratch reads them decides. The losing family stays usable by name — only its `isDefault` flag is dropped.

**Do not rely on the order between two linked libraries that define the same name.** Locally it is the `sharedLibraries.js` array order. On a published site it is the order the platform serves the project's libraries — today the libraries' creation order, each followed by the libraries it links itself — not the order you linked them. Define a shared name in one library only, or in the app.

A live edit (livesync re-init) re-merges the libraries with the same ranking — the design system, and the translations (a live-sync snapshot or op hands the page the project's own `polyglot`, so the libraries' translations are merged into it again).

After all merges, `prepareComponents` applies:

```js
// smbls/src/prepare.js:51-55
export const prepareComponents = (context) => {
  return context.components
    ? { ...UIkitWithPrefix(), ...context.components }
    : UIkitWithPrefix()
}
```

So the final component resolution is: **App > Shared Libraries > UIKit**

---

## What Gets Merged

| Merged (key by key, only where the app has no such key; a bag the app lacks lands as the app's own copy) | Never merged from a library |
|--------|--------------------------|
| components | `app` — the library's own root definition |
| functions | `sharePages`, `sharedLibIgnore` — merge directives, not content |
| methods | any path in the consumer's `ignoreList` or the library's `sharedLibIgnore` |
| snippets | `pages`, when the library sets `sharePages: false` |
| | a `methods` entry named like a built-in element method — the built-in wins (see below) |
| pages / routes | |
| state | |
| designSystem (deep defaults, into the app's own copy) | a key named `__proto__`, `constructor` or `prototype`, in any bag the merge copies |
| polyglot.translations (per language, key by key — see [Polyglot translations](#polyglot-translations)) | |
| polyglot — every other key (`defaultLang`, `languages`, `storageLangKey`, `fetch`, …) | |
| files | |
| dependencies (the served page's importmap maps the merged map too, less the libraries' own package names, since mermaid 3.14.853 / utils 3.14.862 — see FRANKABILITY.md → FA209) | |
| dependenciesOnDemand (never in the importmap: the runtime loads it by its full CDN URL) | |
| utils, cases, plugins | |

### What a served page carries

The browser merges the libraries; the Worker (and the runner, `smbls start`) sends them. Two rules keep the sent copy small and leave the merged result as it is:

- **A path the merge skips is not sent** (since mermaid 3.14.854 / utils 3.14.863). Each linked library is served without the paths its merge never takes: the consumer's `ignoreList` for it, the library's own `sharedLibIgnore`, and `pages` when the library sets `sharePages: false`. Merging the served copy gives the same context as merging the full library: the directives, the identity keys (`key`, `name`, `owner`, every `__` key) and any path a polyglot `translationsFrom` pointer reads stay. Code that imports the library's package at runtime sees the served copy too, so never read a skipped path from it.
- **An icon no text names is not sent** (since mermaid 3.14.854 / utils 3.14.863 / smbls 3.14.879). A linked library's `designSystem.icons` bag is served without the icons no string in the payload can name. A page served with its own origin also prunes when the project computes an icon name (`icon: (el, s) => s.icon`): an icon the page lacks loads by name on first use from `<origin>/v1/library-icons/<owner>/<key>?names=a,b` (one request per library per task), so it paints one request later instead of `noIcon`. Without a resolvable origin a computed icon name keeps every library icon. `settings.libraryIconPrune: false` turns the prune off for a project.

### Polyglot translations

**A library's strings reach the app.** A library component that renders `{{ key | polyglot }}` shows the library's string in every app that links it — also in an app that declares translations of its own. The library's `polyglot.translations` fill the app's language by language and key by key (nested namespaces too), the same rule as `designSystem`:

```js
// library: polyglot.translations
{ en: { kitHello: 'Hello from the kit', shared: 'Kit text', nav: { plan: 'Plan' } },
  ka: { kitHello: 'გამარჯობა კიტიდან', shared: 'კიტის ტექსტი', nav: { plan: 'გეგმა' } } }

// app: polyglot = { defaultLang: 'en', languages: ['en', 'ka'], translations: … }
{ en: { heroTitle: 'Build anything', shared: 'App text', nav: { pricing: 'Pricing' } },
  ka: { heroTitle: 'ააწყვე ყველაფერი', shared: 'აპის ტექსტი', nav: { pricing: 'ფასები' } } }

// merged: the app keeps every key it has, the library fills the rest
// en: { heroTitle: 'Build anything', shared: 'App text', kitHello: 'Hello from the kit',
//       nav: { pricing: 'Pricing', plan: 'Plan' } }   (ka the same way)
```

- **The app wins per key**, in every language. Between libraries the [order of precedence](#order-of-precedence) holds: an earlier library outranks a later one, `system/default` fills last.
- **The languages are the app's.** A library fills the languages the app's translations hold, and a language the app declares in `languages` but has no map for. A language the app neither holds nor declares is never added — without a `languages` list the app's languages are the keys of its translations, so a library must not add one.
- **Server labels stay the app's.** An app with `polyglot.fetch` (labels loaded from a server) keeps its static translations as they are: `translate()` reads the static maps before the server labels, so a library key would beat the app's own server label of the same name. (With no translations of its own, such an app takes the library's, as before.)
- **A flat dotted library key never shadows the app's nested value.** `translate()` looks a key up as written first, then by its dot path, so a library's `'nav.pricing'` does not land where the app answers `nav.pricing` through `nav: { pricing }`.
- **An app with no `polyglot`, or a `polyglot` without `translations`,** takes the library's whole, as before. The rest of `polyglot` (`defaultLang`, `languages`, `storageLangKey`, `fetch`) fills only the keys the app has not set. When both sides have `translations` and either one is not a plain object (a function), nothing merges.
- **Ignore paths hold at every depth:** `ignoreList: ['polyglot/translations/ka']` (one language), `'polyglot/translations/en/heroTitle'` (one key), `'polyglot/translations'` (none), on the consumer side or in the library's own `sharedLibIgnore`.
- **The library object is never written.** Every map the app takes from a library is a copy, so a later library, `upsertTranslation` and a live edit write into the app's copy — two apps on one page never see each other's keys.
- **Boot seeding treats the merged map like the app's own.** The active language's keys are seeded into the root state (`prepareState`); a key the app or a library declares in `state` keeps its declared value, and one `[polyglot]` warning names every colliding key. Read library strings with `{{ key | polyglot }}`, never as a bare `{{ key }}` or `s.root.key`.

### Methods named like built-in element methods

**Built-in element methods are protected; the logging hooks `log` / `warn` / `error` / `verbose` are override points.**

A library can NOT replace a protected built-in element method (`getRoot`, `getRootState`, `getRef`, `getChildren`, `getRootData`, `getRootContext`, `getContext`, `update`, `set`, `lookup`, `call`, … — every element method except the four override points):

- **The merge refuses the entry.** A library `methods` key named like a protected built-in is skipped on both merge branches (add-missing into the app's bag, and the wholesale copy when the app has no `methods` bag). The library's other methods merge as before. In a dev runtime (`NODE_ENV` not `production`, or a `localhost` / `*.localhost` host) one warning per refused name names the method and the library.
- **A later fold cannot bring it back.** `refreshContextProto(context)` re-syncs the element prototype with `context.methods`, but it never installs a protected built-in name that the prototype did not already carry when it was built. Code that copies a library's methods into the live `context.methods` after boot therefore cannot shadow a protected built-in either.
- **`el.call(name)` agrees with `el[name]` for a protected built-in name** — it resolves the element's own method (the built-in, or the app's own override), never a stray `context.methods` entry.
- **The app's OWN methods still win.** A key the app declares in its own `methods/` is an explicit decision and replaces the built-in exactly as before (Rule 63: an intentional override is declared by the app, never inherited from a library).

**Override points — `log`, `warn`, `error`, `verbose`.** These four are observability hooks, not element semantics, so a library's version merges like any other library method and wins over the built-in (the app's own version still wins over both). A shared library typically ships "log and continue" versions its own methods rely on — for example an `error` that reports and returns, where the built-in `error()` throws in development builds and is silent in production. A fold may install them too, and `el.call('error')` keeps the normal lookup order.

Why: the element prototype layers `context.methods` over the built-in element methods, so a library copy used to replace the built-in silently — and kept replacing it after the framework fixed the built-in. Measured on a live app: a library shipped an old copy of `getRoot` that read only `getRootState().__element`. The built-in resolves the app root element first (`el.__ref.root`, stamped on every element at create). Inside an installed module the root state is the module's own store, which names no element — so the copy answered `undefined`, and every popover inside the module (a dropdown reads `el.getRoot().DropdownRoot`) did nothing, with no error.

---

## CLI Integration

### Project Creation

```bash
smbls create my-app                           # Default: adds system/default + fetches
smbls create my-app --blank-shared-libraries  # Blank: no shared libraries, skips fetch
```

When creating with default libraries:
1. Project is created on the platform
2. `system/default` library is attached via API
3. Local files are scaffolded
4. `smbls fetch` runs to pull library data into `.symbols_local/libs/`

### Library Management

Two command groups:

**`smbls libs ...`** (top-level, prefer this for new flows) — edits BOTH `symbols.json` AND `sharedLibraries.js` in lockstep, plus best-effort cloud project record sync when authed:

```bash
smbls libs status                       # Show declared libs, JS imports, drift
smbls libs link ../brand                # Link a sibling project as a shared library
smbls libs unlink acme/brand            # Remove a linked entry
smbls libs add system/default           # Add cloud lib + run fetch + cloud sync
smbls libs add system/default@1.2.0     # Pinned version
smbls libs remove default               # Remove (cloud or linked)
smbls libs list                         # Mode-aware (linked/cloud)
```

**`smbls project libs ...`** (legacy, cloud-only) — manipulates the cloud project record only; relies on a follow-up `smbls fetch` to update local files:

```bash
smbls project libs available          # List all available libraries (shows owner/key)
smbls project libs list               # List libraries linked to current project
smbls project libs add system/default # Add by owner/key (cloud project record) — that owner's library only
smbls project libs add default        # Bare key → the one library with that key; several owners → lists them, exits
smbls project libs add <libraryId>    # By record id — always exact
smbls project libs remove system/default # Remove library (cloud project record)
```

The new top-level commands are a strict superset.

### Drift detection

`smbls libs status` matches each import in `sharedLibraries.js` to a declared library by **owner and key**: the folder the import resolves to on disk and the `owner`/`key` in that folder's own `symbols.json`, the declared `link`, a fetched `<owner>--<key>` folder, the npm name (`@symbo.ls/<owner>-<key>`), the binding (`acmeBrand`). A bare key in a path or binding counts only when no other declared library shares that key. So `acme/brand` and `system/brand` stay two libraries.

Reports:
- Declared libs that aren't imported (`missingFromJs`)
- Relative-path imports that load no declared library (`missingFromJson`)
- A library imported more than once (`duplicates`) — it would merge twice
- Whether the JS file is in canonical shape

`smbls libs remove|unlink` use the same matching: they remove the import of the named owner's library only, and leave the file untouched (with a warning) when no import matches. `smbls libs link <path>` keeps an import that already loads the linked folder, re-points an import that loads another copy of the same library, and adds an import only when none exists.

### sharedLibraries.js — canonical shape

```js
import systemDefault from '../.symbols_local/libs/system--default/context.js'
import acmeBrand from '../brand/context.js'

export default [{ key: 'system/default', library: systemDefault, ignoreList: [] }, { key: 'acme/brand', library: acmeBrand, ignoreList: [] }]
```

Since cli `<r35 version>`, `smbls fetch`, `smbls libs add` and `smbls libs link` write each entry with the library's platform key. No library folder on disk names itself, and the runtime merge ranks the base library (`system/default`) LAST — it fills only what the linked libraries leave open — only when it can name it. With bare entries (`export default [systemDefault, acmeBrand]`) a local `smbls start` / `smbls build` / `smbls brender` merged `system/default` first, so its tokens (the body font family, colours) won over the brand's, while the platform, which serves every library with its key, showed the brand's. An entry whose owner the platform did not serve stays a bare binding: the CLI never guesses an owner. The dev runner keeps a declared key and keys its cache by it; `smbls validate-domql` reads keyed entries and their ignore lists.

Bare entries stay valid, and a hand-written wrapper is canonical too, as long as its `library` is an imported binding and its `ignoreList` a literal string array (the runtime reads a wrapper only when it has an `ignoreList`): `export default [brand, { library: shared, ignoreList: ['pages'] }]`. The `libs` commands keep the text of every entry they do not add or remove.

Anything else (extra exports, side-effect statements, atypical comment placement, a multi-line array, a wrapper with other fields) is "non-canonical" and the CLI parser refuses to regenerate without `--force`. A non-canonical file is a strong signal that someone hand-edited it intentionally — overwriting silently would lose work.

The `marketplace` and `canvas` packages in the editor workspace currently have non-canonical, hand-managed `sharedLibraries.js` files because the cloud `symbols.json.sharedLibraries` declarations don't match the actual local relative imports. Use `smbls libs link` to migrate to the safe pattern when convenient.

### Scaffolding

`scaffoldSharedLibraries()` in `cli/bin/fs.js`:
1. Reads `sharedLibraries` from project JSON
2. Creates each library as a full project folder via frank's `toFS()`
3. Default location: `.symbols_local/libs/`
4. Auto-generates `sharedLibraries.js` with import statements (overwritten every time)

---

## Context Preparation Sequence

```
prepareContext() {
  1. Set key, define, cssPropsRegistry, window

  2. prepareSharedLibs(context)
     → deepMerge each library into context

  3. prepareDesignSystem(context)
     → uses context.designSystem (now includes shared lib data)

  4. prepareState(app, context)
     → merges context.state + app.state

  5. preparePages(app, context)
     → merges app.routes + context.pages

  6. prepareComponents(context)
     → { ...UIkit, ...context.components }

  7. prepareUtils(context)
     → spreads utils, router, snippets, functions

  8. prepareDependencies()

  9. prepareMethods(context)
     → spreads context.methods + require/router
}
```

---

## Editor Workspace Map

| Package | sharedLibraries | Role |
|---------|----------------|------|
| **brand** | `[]` | Provider — colors, typography, design system |
| **shared** | none | Provider — common components, functions |
| **preview** | `[brand, shared]` | Consumer — standalone preview app |
| **convert** | `[brand, shared]` | Consumer — code converter app |
| **inspect** | `[brand, cms, shared]` | Consumer — inspector editor |
| **cms** | `[brand, shared]` | Consumer — CMS editor |
| **docs** | `[shared]` | Consumer — documentation |
| **assistant** | `[platform, docs, brand, shared]` | Consumer — AI assistant (remote + local libs) |
| **no-code** | `[brand, cms]` | Consumer — no-code editor |
| **canvas** | `[]` | Consumer — canvas editor (no shared libs) |

---

## Key Takeaways

1. **Fetched shared libraries are readonly** — `sharedLibraries.js` and `.symbols_local/libs/` are overwritten on `smbls fetch`/`smbls sync` for cloud entries. Use `link:` (or `smbls libs link <path>`) for sibling-project linking — those are the only entries safe to edit locally.
2. **`link:` ≠ `destDir:`** — `link` means "use this folder as source, never scaffold over it." `destDir` means "scaffold cloud payload INTO this folder" (and will clobber it on every fetch). Always use `link` for local sibling sources.
3. **App always wins** — local project definitions take precedence over shared libraries.
4. **Override by defining locally** — to change a shared library component, define it in your local `components/` with the same name.
5. **Order matters** — first library in the array has priority over later ones for filling undefined slots. `system/default` — the base library — always ranks last, below every library the project linked; its default font family claim yields to a linked library's. The merge must be able to name it: locally that is the `key` of a keyed `sharedLibraries.js` entry or the runner's stamp (see [Order of Precedence](#order-of-precedence)).
6. **Key format is `owner/key`** — bare keys default to `system/` owner in `symbols.json` and `smbls libs`. Two owners can share a key (`system/brand`, `acme/brand`); folders, npm packages, bindings and lock keys always carry the owner.
7. **`smbls create` defaults to `system/default`** — use `--blank-shared-libraries` for no libraries.
8. **Built-in element methods are protected; the logging hooks are override points** — a library `methods` entry named like a protected built-in (`getRoot`, `getRootState`, `update`, …) is refused and the built-in wins (dev warning names it); a library's `log` / `warn` / `error` / `verbose` merge and win as before. The app's OWN `methods` win over both (see [Methods named like built-in element methods](#methods-named-like-built-in-element-methods)).
9. **`smbls libs status` is the drift detector** — run it whenever you suspect the JS file and JSON declarations are out of sync (especially after manual edits or merging branches). It matches imports to libraries by owner and key, not exact path, so it survives the `dir: "."` path-resolution edge case and keeps same-key libraries of two owners apart.
10. **`sharedLibraries.js` has a canonical shape** — keyed entries `{ key: '<owner>/<key>', library: <binding>, ignoreList: [] }` (what the CLI writes since cli `<r35 version>`), bare bindings, or a hand-written wrapper with a literal `ignoreList`; the CLI refuses to regenerate a non-canonical (hand-edited) file without `--force`.
11. **A library's strings reach the app** — `polyglot.translations` merge per language and key by key, the app's key wins; never copy a library's strings into the app's own translations (see [Polyglot translations](#polyglot-translations)).

---

## Source Files

| Purpose | File | Lines |
|---------|------|-------|
| Runtime merge entry | `smbls/packages/smbls/src/createDomql.js` | 42-44 |
| prepareSharedLibs | `smbls/packages/smbls/src/prepare.js` | 240-251 |
| deepMerge | `smbls/packages/utils/object.js` | 61-76 |
| overwriteShallow | `smbls/packages/utils/object.js` | 431-439 |
| METHODS_EXL | `smbls/packages/utils/keys.js` | 147-152 |
| Library merge + precedence (base library last, default-font ranking) | `smbls/packages/utils/sharedLibraries.js` | `mergeSharedLibraries` |
| Translations merge (per language, key by key) | `smbls/packages/utils/sharedLibraries.js` | `mergeLibraryTranslations`, `mergeSharedLibraryTranslations` |
| Livesync re-init merge (same ranking) | `smbls/plugins/sync/applier.js` | `buildReinitDesignSystem`, `reapplyLibraryTranslations` |
| Key normalization | `smbls/packages/cli/helpers/libraryKeyUtils.js` | — |
| Config normalization (with `link`/`mode`) | `smbls/packages/cli/helpers/symbolsConfig.js` | `normalizeSharedLibrariesConfig` |
| FS scaffolding (skips `mode:linked`) | `smbls/packages/cli/bin/fs.js` | `scaffoldSharedLibraries` |
| Local-edit helpers | `smbls/packages/cli/helpers/symbolsConfigEdit.js` | — |
| sharedLibraries.js parser/writer + drift | `smbls/packages/cli/helpers/sharedLibrariesFile.js` | — |
| `smbls libs` commands | `smbls/packages/cli/bin/libs/commands/` | — |
| `smbls project libs` commands (legacy) | `smbls/packages/cli/bin/project/commands/libs/` | — |
| Context modules | `smbls/packages/frank/toJSON.js` | 170-183 |
| Validation merge | `smbls/packages/cli/bin/validate-domql-runner.js` | 323-342 |
