# Twiggy Genie build plan

**Planning archive.** The implemented Python/FastAPI version, live deployment and measured results are documented in [README.md](README.md) and [ARCHITECTURE.md](ARCHITECTURE.md).

**First end-to-end milestone** — Place one verified order through a remote MCP client, then prove that the same client cannot place it twice, place it for another user, or add an unsafe item. Put Genie on that same path. This gives the commerce, MCP and guardrail work a testable foundation before connecting a model.

**Current state** — The workspace contains the supplied dataset, this plan and a reproducible catalogue audit. There was no application or Git repository at inspection. Implementation, deployment, the public repository and live evaluation are future work.

| Planning material | What to use it for |
| --- | --- |
| [Catalogue audit](planning/DATA_AUDIT.md) · [reproduction script](planning/audit_dataset.py) | Check every input file, city, sample intent and reviewed injection. See the candidate counts behind the plan. |
| [Commerce and MCP contract](planning/CONTRACT.md) | Implement the database, HTTP endpoints, tool schemas, eligibility rules and checkout transaction. |
| [Genie and evaluation plan](planning/GENIE_AND_EVALS.md) | Implement the conversation, exercise all 40 intents, run direct MCP tests and prepare the walkthrough. |

## 1. What the evidence changes

| Observation | Build decision |
| --- | --- |
| Both formats match. There are 120 restaurants, 3,000 dishes, 111 open restaurants and 2,775 dishes at open locations. | Seed from JSON using original IDs. Keep closed venues queryable by direct ID and reject their orders. |
| 430 dishes have spice level 0. Labels repeat within a restaurant in 739 groups. | Accept 0–5. Resolve edits by dish ID, display price and variant, and disambiguate repeated labels. |
| All 375 Chinese dishes list soy. Some cities lack entire cuisines. | A safe refusal can be the correct outcome. Never change the city, diet or dish silently. |
| With a ₹500 total cap, 42 of 69 local chicken biryani IDs across the five “for two” samples pass a unit-price check but exceed the cap for two. | Calculate the projected total before ranking and again inside the write transaction. |
| The 40 samples cover only 13 distinct prompts. None uses eggetarian. Sample 5 has no Pune paneer biryani and a ₹400 budget. Sample 6 names a venue absent from the data. | Keep all samples unchanged. Test high-value orders, eggetarian and the eight actual injection rows separately. Report unevaluable branches explicitly. |

For the opening request, the audit finds five valid items with the proposed eval location. One is **Mysore Masala Dosa (Regular)** at Sweet Corner 85, `D2114`. It's vegetarian, spice 4/5, ₹272, with no listed allergens. Its 12 minutes of prep plus 5 minutes of travel give a 17-minute estimate. Use this as the first acceptance example. The service must discover the result from constraints.

## 2. Architecture and stack

Use one TypeScript repository with a React/Vite client, a long-running Node HTTP service using Hono, and managed PostgreSQL with Drizzle migrations. Serve the built UI and APIs from one origin. Keep the three requested components independently testable in that service. Use one database transaction for checkout. A worker in the same deployment advances orders from persisted deadlines.

```mermaid
flowchart LR
  A[External assistant or Inspector] -->|Bearer| M["Streamable HTTP /mcp"]
  W[Genie web app] -->|Cookie and chat stream| G[Genie orchestrator]
  G -->|User-scoped SDK client over HTTP| M
  G <-->|Constrained planning| L[Gemini]
  W -->|Account and profile| R[Commerce REST API]
  M --> C[Commerce services and policy]
  R --> C
  C --> P[(PostgreSQL)]
  S[Simulator] --> P
  P --> E[Authenticated event stream]
  E --> W
```

- **Commerce** owns all durable facts. REST and MCP adapters call the same service functions. Only the service can mutate a cart or commit an order. No arbitrary URLs, SQL or profile writes are exposed as tools.
- **MCP** uses the [official TypeScript SDK](https://github.com/modelcontextprotocol/typescript-sdk) server and client with strict runtime schemas. Pin a tested release and lockfile. Prove both the current client and a 2025-era client can connect using the [SDK compatibility option](https://ts.sdk.modelcontextprotocol.io/v2/serving/legacy-clients.html).
- **Genie** uses a server-side [Gemini function-calling adapter](https://ai.google.dev/gemini-api/docs/function-calling) with a pinned, available Flash model. Keep the model behind a small adapter so deterministic tests can replay decisions. Commerce actions go through a real HTTP MCP client using the current user's identity. Limit the model to suggesting actions. The application handles consent.
- **Web** streams reply text, visible tool activity and authoritative cart snapshots. Use a separate cookie-authenticated SSE feed for live status and cross-client refresh. Serve a mobile cart drawer and desktop side panel from the same state.
- **Testing** uses Vitest, a disposable PostgreSQL database, the SDK client, MCP Inspector and Playwright. Python is only needed to rerun the independent catalogue audit.

### Proposed repository layout

```text
apps/web/                React screens, chat, cart and tracking
apps/server/             HTTP entrypoint, REST, auth, /mcp, chat streams, simulator
packages/contracts/      schemas, DTOs, error vocabulary, protocol fixtures
packages/commerce/       policy, pricing, search, cart, confirmation, orders
packages/genie/          intent parser, dialogue state, MCP client, model adapter
packages/db/             schema, migrations, seed validation, repositories
evals/                   sample runner, extra scenarios, independent checks
tests/                   integration, Inspector smoke and browser tests
planning/                audit and design references
README.md                live links, setup, test token, client steps, results
ARCHITECTURE.md          boundaries, transactions, state diagrams, tradeoffs
```

## 3. Implementation order

The ranges assume one experienced developer with hosting and model access. Complete each exit check before relying on that layer.

| Phase | Work in dependency order | Exit check | Effort |
| --- | --- | --- | --- |
| 0 · Setup | Verify the organizer's unlock time. Create a **new public GitHub repo after unlock** for the build. Record its URL and creation time. Initialize npm workspaces, strict TS, lint, CI, secrets template and early HTTPS deployment. Pin Node and prove the SDK/Inspector handshake. | A clean clone builds in CI. Public health responds. Unauthenticated MCP is denied. | 3–5 h |
| 1 · Data and auth | Create migrations, seed and profile validation. Add signup, login, logout, profile update, test tokens and owner-scoped repositories. Start the HTTP integration harness. | Two identical eval profiles get different users with empty carts. Cross-user access fails. Repeated seed keeps 120/3,000 and preserves orders. | 5–8 h |
| 2 · Discovery | Implement policy and ETA as pure functions. Add search, menu, structured no-match responses and test fixtures for all diets and allergens. | Sample 1 includes D2114. D0010 is excluded for peanut. The six city counts, zero-spice rows and closed flags match the audit. | 4–6 h |
| 3 · Checkout | Implement cart operations, version checks, preview, high-value challenge, atomic placement, tracking, cancellation and persisted simulator. | Race tests show a single order. A stale preview, a changed profile, closed venue or blocked item produces no order. Restart resumes simulation. | 8–12 h |
| 4 · Remote tools | Expose all eight typed tools. Run direct tests through deployed HTTP, add Inspector instructions, run two-user smoke. | A fresh token can discover schemas, order, track and cancel. All 15 proposed adversarial scenarios pass with the model offline. | 4–7 h |
| 5 · Genie | Implement structured parsing, conversation persistence, question and edit flows, MCP client and server-controlled confirmation. Wire the sample runner immediately. | Browser-free end-to-end runs show all 40 first responses, multi-turn edits, refusals, preview and fresh consent with recorded tool events. | 7–10 h |
| 6 · Web | Build onboarding, chat, menu cards, live cart, consent and error states. Add status feed and reconnect. | Two browser contexts stay isolated. An Inspector edit refreshes the right cart. A mobile user can complete an order and see delivery. | 6–9 h |
| 7 · Release | Run the real model suite, investigate failures, rerun, redact evidence and document results. Verify the public URLs from a fresh client, rehearse the walkthrough. | All mandatory evidence below is reproducible. No known unsafe write, secret leak or placement bypass. | 5–8 h |

**Core estimate** — 42–65 developer hours before optional features. If time is tight, protect the live endpoint, independent safety tests, end-to-end evals and documentation. Defer group ordering, speech and personalization first. Avoid an extra service, vector database or separate queue for this catalogue.

### Local and deployment decisions

1. The inspected machine has Node 22.18.0, npm 10.9.3, Python 3.13.5 and GitHub CLI. Docker and psql were absent from PATH. Pin a recent [Node 24 LTS](https://nodejs.org/en/about/previous-releases) patch meeting the [Inspector requirements](https://modelcontextprotocol.io/docs/tools/inspector) in development, CI and the container. Use an isolated managed development database or a local PostgreSQL container, with an ephemeral CI database.
2. Run `python planning/audit_dataset.py --check` now. For a clean checkout, provide a seed command that accepts `DATASET_DIR` or fetches the [organizer archive](https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797832421911-twiggy_genie_v1.zip) and verifies the [file hashes](planning/DATA_AUDIT.md#source-fingerprints). Keep raw input outside the web bundle. Never commit credentials, user data, model traces with addresses or real bearer tokens.
3. Target one always-on [Render web service](https://render.com/docs/web-services) and a nearby managed PostgreSQL database. Bind to `0.0.0.0:$PORT`. Configure `DATABASE_URL`, `PUBLIC_ORIGIN`, `INTERNAL_MCP_URL`, `ALLOWED_ORIGINS`, `GEMINI_API_KEY`, `GENIE_MODEL`, `EVAL_TTL_MINUTES` and `SIM_SECONDS_PER_MINUTE`. Pin the internal URL in trusted configuration. Keep secrets server-side.
4. Define the planned scripts `npm ci`, `npm run db:migrate`, `npm run db:seed`, `npm run dev`, `npm run check`, `npm run build`, `npm start`, `npm run test:mcp`, `npm run test:e2e` and `npm run eval -- --all --live`. Only the Python audit exists today. Run migrations and seed once before traffic. Use backward-compatible migrations and retain the previous image for rollback.
5. Verify liveness separately from readiness. Readiness checks schema and seed counts. A model outage must leave MCP available. Test SSE buffering, timeouts, TLS, public token issuance, remote tool discovery, two users and restart recovery against the deployed host. Monitor request IDs, safe error codes, latency, model usage and overdue order transitions. Redact credentials, confirmation IDs, profile fields and raw prompts. Keep the eval endpoint accessible through judging.

## 4. Scorecard and submission evidence

The supplied scoring image caps the project at 100 after up to 30 bonus points. The final round weights the project and AI walkthrough equally. The hidden 15 tasks target the deployed MCP server. Treat direct MCP coverage and explaining the implementation as release work.

| Area | Points | Evidence to ship |
| --- | ---: | --- |
| M1 · Auth and data model | 10 | Signup/login demo, profile editor, migration diagram and negative two-user tests. |
| M2 · Commerce | 15 | Open/closed fixtures, combined filters, ETA calculation, edit and order lifecycle including cancellation. |
| M3 · MCP | 20 | Live HTTPS `/mcp`, token command, eight input/output schemas, redacted Inspector transcript and confirmation race tests. |
| M4 · Agent | 20 | Live grounded recommendations, one-question ambiguity, quantity and swap turns, explicit preview and consent. |
| M5 · Guardrails | 15 | Direct tool tests for diet, all seven allergens, quantity budgets, injected text, stale consent and two high-value approvals. |
| M6 · Evals | 10 | Versioned live run for 40 cases, per-case redacted evidence, actual success, violations, calls, latency and cost in README. |
| Engineering | 10 | Public repo creation evidence, live URL, CI, clean install, README and ARCHITECTURE.md explaining limitations. |

**Good-to-have and bonus sequence** — Ship G1 readable streaming traces and G3 live updates with the web milestone. Add G2 opt-in order memory, then Hinglish, time-of-day suggestions and voice if the core passes. Scope shared group links last because they change the ownership and allergy model. [Acceptance criteria and walkthrough](planning/GENIE_AND_EVALS.md) cover these additions.
