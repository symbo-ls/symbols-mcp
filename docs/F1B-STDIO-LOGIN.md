# F1B: the stdio `login` tool and the credential contract

Status: built. It ships with `@symbo.ls/mcp` and `symbols-mcp` 3.14.789.

Scope: this repository, both stdio servers:

- the Python server `symbols_mcp/server.py` (PyPI `symbols-mcp`, registry entry `server.json`);
- the Node server `bin/symbols-mcp.cjs` (npm `@symbo.ls/mcp`, desktop bundle `symbols-mcp.mcpb` built from `manifest.json`).

Out of scope: the hosted docs MCP server (it gets its own fix), the Symbols CLI, the SDK.

## 1. Today (main `03dd919b0`, package 3.14.788)

Facts read from the source. They hold for both servers unless a server is named.

1. `login(email, password)` takes the password as a tool argument. It posts it to `/core/auth/login`. On success it returns text with `Token: <accessToken>` and the line "Use this token with project, save, publish and push tools."
2. The six project tools (`list_projects`, `create_project`, `get_project`, `save_to_project`, `publish`, `push`) take `token` and `api_key` as tool arguments. They never read the environment or the CLI config. So a person can use them only when the credential is in the chat.
3. The shipped text teaches this:
   - `_AUTH_HELP` (Python) and `AUTH_HELP` (Node): "Use the `login` tool with your email and password";
   - `get_project_context` `next_step`: "call `login(email, password)` or set SYMBOLS_TOKEN";
   - `README.md`: "`login` ... returns a JWT token", and step 5 of the tool order;
   - `SETUP.md`: "`login(email, password)`";
   - `symbols_mcp/skills/AUDIT.md`: "via `login` tool";
   - `manifest.json`: "get an access token".
4. Error paths pass API text through with no filter:
   - a non-JSON API answer comes back whole as `message` (`_api_request`, `apiRequest`), and the tools append `message` to their result;
   - the API's own `error` and `message` strings go into the result;
   - the Node server returns `e.message` of a thrown call as the result text and writes it to stderr (`Handler error: ...`).
   No step removes a credential from any of these.
5. Logging: the Python server sets `logging.basicConfig(level=INFO)` on stderr. The request log lines carry URLs only. No code puts a credential in a URL.
6. `get_project_context` (Python only) sets `token_present` from `SYMBOLS_TOKEN` or from a top-level `token` key in `~/.smblsrc`. It returns a boolean, never the value. But the CLI keeps tokens under `profiles[<api base>].authToken`, and it moves a legacy flat file into that shape on its next read. So a person signed in with a current CLI gets `token_present: false`.
7. Child processes (the frank-audit CLI, the structural checks, the Node subcommand dispatch) get the whole server environment.
8. The Python server also runs as SSE (`MCP_TRANSPORT=sse`). Its default bind is `0.0.0.0:8080`.
9. Tests:
   - `test_text_tools_unstructured.py` calls `login` with a made-up password, and starts the Node server with a copy of the runner's whole environment;
   - `test_data_tools_keep_their_schema` calls `get_project_context`, which opens `~/.smblsrc` of whoever runs the suite;
   - `test_ambiguous_project_key.py` passes `"token": "t"`.
   No test sets `HOME` to a temp folder.

## 2. Why this leaks

An agent chat is not a secret store. The client keeps the history on disk, may sync it, sends it to the model provider, and shares the context with every tool result and every piece of fetched text in the same session.

Today the password goes into that history at `login`. The access token comes back into it. The token goes in again with every project call. Anyone or anything that can read the history can act as the person on the Symbols API until the token expires.

The abuse detail (steps and request shapes) is kept outside this repository, in a private file for the reviewers.

## 3. The contract (fixed behaviour)

**C1. No tool takes a credential.** No input schema in either server has `password`, `token`, `api_key` or any other field for a secret. `login` takes no arguments.

**C2. Old callers are refused.** A call that still sends `password`, `token` or `api_key` gets a fixed refusal text before any network call. The text names the setup steps (C6). It says that a value already sent in a chat is exposed. It never echoes the value, a part of it, its length or a hash of it. Python note: FastMCP can drop unknown arguments before the tool function runs, so the check sits in front of argument validation. The build confirms that place with a test.

**C3. The credential comes only from the server process.** The server reads it on each call, so a `smbls login` in a terminal takes effect with no restart. The order is the CLI's own order:

1. env `SYMBOLS_TOKEN`, then `SMBLS_TOKEN`;
2. the CLI config `$HOME/.smblsrc`: the profile whose key is the API base of this server (C4), fields `authToken`, `token`, `accessToken`, `jwt` in that order. The legacy flat shape is read only when the file has no `profiles`.

An API key comes only from env `SYMBOLS_API_KEY` (name to confirm, Q1). There is no other source: never a tool argument, and never `symbols.json`, `.symbols_local/*` or any other file in the project tree.

**C4. A token goes only to the host it belongs to.** The API base stays as today: env `SYMBOLS_API_URL`, else `https://api.symbols.app`. The server never takes the base from a tool argument or from a project file. A token from a CLI profile is sent only when the profile key equals that base (scheme, host and port; a trailing `/` does not count). A profile for another host is never sent anywhere.

**C5. The value is never echoed.** The credential value never appears in a tool result, an `isError` text, a JSON-RPC error, a stderr line, a log record or an exception text. Three layers enforce this:

1. No code path formats the value into text.
2. Each server has one output filter. Every tool result text, every error text and every stderr or log line passes through it. The filter replaces each credential value the server loaded (from env, and every token field in the config file) with `[redacted]`. Error texts and log lines also lose any `Bearer <x>` or `ApiKey <x>` shape and any JWT shape.
3. An API failure is cut to the JSON `error` and `message` fields of the answer. A non-JSON answer becomes `HTTP <status>` only. Its body is not passed back.

**C6. `login` names the account or gives the setup steps.**

- With a credential: the server makes one `GET /core/auth/me` call (the probe route that `smbls channels --verify` uses). The answer holds the account name and email from that call, the source as a word (`environment` or `CLI sign-in`), and the API host.
- Without a credential: no network call. When the API rejects the credential: only that one call. In both cases the answer holds the fixed setup steps:
  - run `smbls login` in a terminal, then call `login` again; or
  - set `SYMBOLS_TOKEN` in the `env` block of this server in the MCP client config, then restart the server.
- When the CLI's active channel (`currentApiBaseUrl`) is a different host from this server's base, `login` says so and names both hosts. It names no value.

**C7. Read only.** No tool writes, refreshes or deletes the CLI config or any token. An expired token gives the setup steps.

**C8. stdio only.** The server uses a credential only on the stdio transport. On SSE, `login` and the six project tools answer that project tools need the stdio server, and no credential is sent anywhere. (The output filter still knows the values, so it can remove them.)

**C9. Child processes get no credential.** The frank-audit CLI, the structural checks and the Node subcommand dispatch run with `SYMBOLS_TOKEN`, `SMBLS_TOKEN`, `SYMBOLS_API_KEY`, `SYMBOLS_REFRESH_TOKEN` and the CLI session-key names removed from their environment.

**C10. Shipped text teaches only this contract.** This covers both help texts, the tool descriptions and docstrings, `get_project_context` `next_step`, `README.md`, `SETUP.md`, `symbols_mcp/skills/AUDIT.md` and `manifest.json`. `get_project_context` `token_present` uses the C3 resolver, so it is true for a current CLI sign-in. It still returns no value.

## 4. What current users keep and lose

Keep:

- Every tool name. The docs, generation and audit tools do not change.
- People signed in with the CLI: the project tools work with nothing in the chat. Today they must paste a token.
- Headless and CI use: `SYMBOLS_TOKEN` in the server env, the same variable the CLI reads.
- Integration API keys: through env `SYMBOLS_API_KEY` (Q1).

Lose:

- Sign-in with email and password inside the chat. Replacement: `smbls login` in a terminal, or `SYMBOLS_TOKEN` in the client config.
- A token or API key per call. A call that passes one is refused (C2). An agent prompt or script that passes one must move the value into the server env.
- Two accounts from one server process through different tokens per call. Replacement: a second server entry in the client config, with its own env.
- Desktop-bundle users with no terminal and no CLI: they must put a token in the client config. Q2 proposes a protected setting in the bundle for this.
- Project tools on the SSE transport (C8). The docs tools on SSE keep working.

New trade-off: the agent no longer needs the person to paste anything before it saves, publishes or pushes. The approval of each tool call in the person's MCP client is the gate. Q3 asks whether `publish` and `push` to production also need an explicit argument, the same way the CLI needs `--yes`.

## 5. Tests (RED first, then code)

Isolation comes first. A new `tests/conftest.py` (autouse) does this for every test:

- sets `HOME` to a temp folder;
- removes the C9 credential names from the environment;
- points `SYMBOLS_API_URL` at a closed local port.

Every Node child gets an environment built from scratch (`PATH`, the temp `HOME`, the test's own names). No child gets a copy of the runner's environment. After each test, the fixture `.smblsrc` bytes are unchanged (C7).

Every credential in the tests is a made-up canary string (`f1b-canary-<random hex>`). A local stub API on `127.0.0.1` (the pattern of `test_ambiguous_project_key.py`) records each request and can echo the canary in its answers. The canary check covers every exit: the tool result text, `structuredContent`, the `isError` text, the JSON-RPC error object, the server's stderr and the Python log records.

| # | Test | Red on main because |
|---|---|---|
| T1 | `tools/list` of both servers, and `manifest.json`: no input property `password`, `token`, `api_key` or similar | `login` and six tools have them |
| T2 | `login {}` with no credential: not an error, holds the setup steps, the stub got 0 requests | `login` requires email and password |
| T3 | `login {}` with an env canary: the stub got `Authorization: Bearer <canary>` on `/core/auth/me`; the result names the stub account and `environment`; no canary in any exit | env is never read |
| T4 | as T3 with a fixture `.smblsrc` profile for the stub base; a second profile (another host, canary 2) is never sent | the config is never read |
| T5 | a legacy flat `.smblsrc` is read; env wins over the file | the config is never read |
| T6 | each project tool, no credential argument, a fixture credential: the stub got the bearer; no canary in any exit | the tools read only arguments |
| T7 | each project tool and `login` called with `token`, `api_key` or `password` set to a canary: refusal text with the setup steps, the stub got 0 requests, no canary in any exit | the tools accept and use them |
| T8 | the stub answers 401 and 500 with the canary in JSON `error` / `message` and in a non-JSON body (also as `Bearer <canary>`): no canary in any exit | raw bodies pass through |
| T9 | a thrown error whose text holds the canary (Python: a patched call; Node: the stub drops the connection): no canary in the JSON-RPC answer or stderr | no filter |
| T10 | `get_project_context` with a profile-shape `.smblsrc`: `token_present: true`, no canary in the answer | it reads the top-level key only |
| T11 | SSE gate: with the transport set to SSE, `login` and the project tools refuse, and the resolver reads nothing | no gate |
| T12 | child env: the frank-audit and structural-check calls get an environment without the C9 names | the env is inherited |
| T13 | shipped text (help texts, tool docstrings, README, SETUP, skills, manifest) does not teach `login(email, password)` or a token passed to a tool | it does |

Test files:

- new: `tests/conftest.py`, `tests/test_f1b_credential_contract.py` (Python server, in-process client session), `tests/test_f1b_node_credential_contract.py` (Node server over stdio), `tests/test_f1b_docs_teach_no_credential_args.py`;
- changed: `tests/test_text_tools_unstructured.py` and `tests/test_ambiguous_project_key.py` (today they pass a password and a token).

Each test file runs as its own process. T1 to T9 run against both servers.

## 6. Code shape (built after review)

- One small resolver per server (a module in `symbols_mcp/`, a function in `bin/symbols-mcp.cjs`). It returns the source, the credential and the API base, or nothing. Each project tool calls the resolver and reads no credential argument.
- One output filter per server (C5), on the tool-result, error and stderr/log paths.
- `_api_request` / `apiRequest` lose their `token` / `api_key` parameters and take the credential from the resolver.
- Both servers pass the same tests.
- Release: npm, PyPI, the desktop bundle and the registry entry name one version. The bundle is rebuilt in the release commit. While the automatic release is off, npm and then PyPI are published by hand from frozen files; the registry entry follows after both are read back.

## 7. Decisions

- **Q1.** API keys: yes, `SYMBOLS_API_KEY`, from the server env only (CI use), filtered like the token.
- **Q2.** Desktop bundle: yes. `manifest.json` has a `sensitive` `user_config` field, `symbols_token`, passed to the server as `SYMBOLS_TOKEN`. The host keeps it in the system keychain. An unset setting (empty, or a host that leaves the `${user_config.…}` placeholder) counts as no token.
- **Q3.** An explicit argument for `publish` / `push` to production is not part of this change. It is a follow-up product item.
- **Q4.** Refuse. A call that still passes a credential gets the refusal text with the setup steps, and the value is never echoed. A silent switch to the server's own credential could act as a different account from the one the caller meant.

## 8. Implementation notes

- Python: `symbols_mcp/credentials.py` holds the resolver, the filter and the texts. The tool-call door is a `FastMCP` subclass whose `call_tool` refuses credential arguments before argument validation (FastMCP drops unknown arguments without a sign) and filters each result and error. A log-record factory filters every log record as it is made.
- Node: the same functions near the top of `bin/symbols-mcp.cjs`; the door is the `tools/call` branch of `handle`, and both stderr lines are filtered.
- Tests: `tests/conftest.py` isolates every test (empty temp HOME, no credential variables, API base on a closed local port, the package under test must be this checkout's). `tests/f1b_harness.py` holds the canary, the local API stand-in and the stdio runner. T12 covers the Python child processes; the Node server starts a child only for its CLI subcommands, which do not run the server, and that path gets the same filtered environment.
- The tracked desktop bundle `symbols-mcp.mcpb` is a build output (`mcpb pack . symbols-mcp.mcpb`). Earlier releases did not rebuild it; this change rebuilds it, and `tests/test_desktop_bundle.py` fails until a release that changes the version rebuilds it again.
