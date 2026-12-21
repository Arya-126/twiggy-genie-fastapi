# Commerce and MCP implementation contract

[Build plan](../BUILD_PLAN.md) · [Catalogue audit](DATA_AUDIT.md) · [Genie and evaluation](GENIE_AND_EVALS.md)

The brief fixes the endpoint paths `/api/eval/token` and `/mcp`, four profile diets, eight tool names, per-user bearer authentication, a preview ID requirement, the order lifecycle and the extra check above ₹2,000. Other field names, time limits, simulated speeds, cart rules and error codes below are proposed defaults. Publish the actual schemas and examples in the release README.

## 1. Identity and data model

### Required entry point

```http
POST /api/eval/token HTTP/1.1
Content-Type: application/json

{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}
```

Return HTTP 200 with exactly `{"token":"<opaque bearer>"}` and `Cache-Control: no-store`. Each valid POST creates a new user, profile, delivery point and empty cart in a single transaction. No account, cookie, model key or shared secret is required by this endpoint. Reject malformed input with 400 and validation details. Allow omitted budget for supplied samples with default ₹500. Treat zero as a zero cap, reject negative or fractional amounts. Use the proposed city coordinates from the audit with a clearly labeled simulated address. Never reuse a user by profile hash.

**Future smoke example for PowerShell** after deployment. Use the returned token in the client's Authorization header and keep it out of logs.

```powershell
$base = 'https://<deployed-host>'
$body = @{ diet = 'veg'; allergens = @('peanut'); city = 'Bengaluru'; budget = 500 } | ConvertTo-Json
$auth = Invoke-RestMethod -Method Post -Uri "$base/api/eval/token" -ContentType 'application/json' -Body $body
$headers = @{ Authorization = "Bearer $($auth.token)" }
```

- Validate a strict object against the six cities, four diets and supported allergen vocabulary. Accept case, spacing, common plurals and explicit aliases such as Bangalore → Bengaluru, groundnut → peanut and tree nut → tree_nut. Unknown allergen input must produce a useful error or one clarification. Never drop an unknown restriction.
- For ordinary signup, collect email, password, city, address label, delivery point, diet, allergies and budget. Offer map pin or entered coordinates, plus an explicitly labeled demo point. Use a maintained Argon2id implementation with tuned parameters following [OWASP password storage guidance](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html). Rotate sessions on login, revoke them on logout, and protect cookie writes with CSRF checks. Use Secure, HttpOnly, SameSite cookies as in [OWASP session guidance](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html).
- Issue high-entropy opaque bearer credentials. Persist their digests, subject, audience, expiry and revocation. Use distinct grants for web sessions, Genie delegated MCP calls, user-created MCP credentials and eval users. Resolve identity on every request. Grant Genie only the current user's tool scope and never forward a model provider key to MCP. No tool accepts a user ID.
- Set a configurable initial eval lifetime of two hours, allow sufficient bursts for all 40 cases, throttle abuse, limit payload sizes and purge expired synthetic accounts on a schedule. Isolate the simulated marketplace from real payments and deliveries. Cap model usage separately from token issuance.
- Provide a profile action to create or revoke a named MCP bearer. This supports clients with custom headers. For broader assistant onboarding, add an OAuth provider, resource metadata, consent and resource-bound tokens per [MCP authorization](https://modelcontextprotocol.io/specification/latest/basic/authorization). Verify each host before advertising support. The required test token path stays available.

### Tables and integrity

| Store | Essential columns and invariants |
| --- | --- |
| `users`, `profiles` | UUID subject, account type, unique normalized email for regular accounts, password hash, profile version, city, address, coordinates, diet, allergen set and integer budget. Profile is one-to-one. |
| `grants` | Unique token digest, user FK, scope, grant family, expires_at, revoked_at. Index expiry and owner. |
| `restaurants` | Original text PK, name, city, cuisine, lat/lng, rating, hours, is_open, price_band, revision. Store raw descriptions separately, inaccessible to ordinary response serializers. |
| `dishes` | Original text PK, restaurant FK, name, veg_type, jain_friendly, spice 0–5, canonical allergens, price, prep, rating, revision. Index restaurant ID and city/open/cuisine on restaurants. Allow repeated names. |
| `carts`, `cart_lines` | One current cart per user. UUID, single restaurant or empty, revision, active request constraints. Unique cart/dish pair, integer quantity 1–50 after each write. Composite FKs enforce the same restaurant on every line. |
| `confirmations` | Unique random-ID digest, owner, grant family, cart and profile revisions, immutable quote fields, catalogue revisions, stage, challenge digest, created/expiry/consumed/revoked times. At most one active preview per cart. |
| `orders`, `order_lines` | Owner, unique confirmation FK, immutable item and delivery snapshot, prices, totals, ETA, status, version and next transition time. Never reconstruct a receipt from the current menu. |
| `events` | Monotonic ID, owner, aggregate, revision, kind, minimal payload and time. Insert in the same transaction as the mutation. Index owner plus event ID for reconnect. |
| `conversations`, `turns` | Owner, last referenced line, current constraints, pending action, quote reference, turn ID and sanitized display history. Restrict access to pending secrets, expire them promptly and deduplicate client message IDs. |
| `mutation_receipts` | Unique owner, operation and idempotency key, request fingerprint and resulting resource reference. A reused key with different arguments fails. |

Use integer paise internally and INR rupees at the public boundary. Store UTC timestamps and use Asia/Kolkata for local display. Scope every lookup by the authenticated subject, including SSE replay and idempotency receipts. Use composite owner FKs for dependent records and test with two real DB connections. Return the same missing-resource response for foreign and unknown orders.

Seed restaurants first, then dishes in a transaction. Validate counts, enums, FK coverage and original IDs before committing. Upsert only changed catalogue fields and increment the affected revisions. Keep intent files in the evaluation workspace only. Preserve the injection text for controlled tests. Exclude raw descriptions from search results, prompts, web rendering, logs and tool content. This protects all rows, including unseen descriptions. Treat other strings as bounded, escaped display data and restrict sensitive actions in code using [OWASP's tool-use guidance](https://cheatsheetseries.owasp.org/cheatsheets/LLM_Prompt_Injection_Prevention_Cheat_Sheet.html).

## 2. Shared commerce rules

**The same policy must run on direct REST calls, direct MCP calls and Genie calls.** Search for items that meet all constraints together. Never let a cheap dish and a different, fast dish qualify a restaurant for a cheap and fast meal.

| Rule | Decision |
| --- | --- |
| Diet | veg allows only veg. jain allows only veg with `jain_friendly=true`. eggetarian allows veg and egg. nonveg allows all three types. A request may further restrict the allowed set. Always apply the profile. |
| Allergens | Union profile, cart and request exclusions. Block any matching element of peanut, tree_nut, dairy, gluten, soy, egg or shellfish. Generic “nuts” conservatively covers peanut and tree_nut. Missing metadata fails closed. Describe only the allergens listed in the dataset. |
| Location and availability | Use the profile city and coordinates. Reject cross-city writes. Default searches include only open locations. Direct menu reads may show closed status. Use `is_open` as the authoritative simulated state, with `open_hours` for display. If a live clock is added later, test the 18:00–02:00 rollover and never reopen a false flag through the clock. |
| ETA | Use Haversine with Earth radius 6,371 km, `travel = ceil(km × 60 / 25)`. Single dish ETA is prep plus travel. For a cart, assume parallel prep and one delivery, using max line prep plus travel. Use identical rounding across surfaces. Return prep, travel and total separately. |
| Total | Sum server unit price × quantity across the proposed cart. No added fees in v1. “Under ₹300” is strictly below 300, “up to ₹300” is inclusive. Apply the lower of profile and request caps. A larger request cannot silently override the stored cap. Show the gap and offer fewer items or a deliberate profile change. |
| Ranking | First match named venue, dish or cuisine, then enforce all filters and quantity. Rank eligible choices by relevance, dish rating descending, ETA, price and ID. Respect explicit cheapest/fastest sort. Use cuisine fields independently of venue names. |
| Edits | Single-restaurant carts. Ask before replacing a cart from another restaurant. Validate the complete new state and atomically replace only after approval. Failed swaps preserve the original. Removals and clearing must remain possible if a venue closes. |
| New restrictions | Save accepted request constraints with the cart. Later edits inherit them even if a tool omits filters. Apply explicit replacement of preferences such as “less spicy” to the referenced line. A changed allergy, budget or address invalidates the preview. Mark incompatible existing lines blocked and require removal or a verified replacement before checkout. |

For multi-turn consistency use `cart_version` on every returned cart. If supplied, `expected_version` must match under lock. Genie always passes it. Direct clients can omit it for a basic add. Return `CART_CHANGED` with a fresh view instead of retrying stale edits. A conversational restriction never recognized or passed by an outside host cannot be enforced by Twiggy. Stored profile rules are mandatory on every path.

## 3. HTTP and tool surface

Use [Streamable HTTP](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http) at exactly `/mcp` over HTTPS, behind bearer middleware for each request including discovery. Reject missing, revoked or expired tokens with 401 and a Bearer challenge. Validate allowed origins when present, reject invalid ones with 403 and allow native clients without browser Origin. Use the SDK's stateless HTTP handler with supported legacy negotiation. Durable shopping state belongs in PostgreSQL. Keep the web SSE feed separate.

- Account routes are `POST /api/auth/signup`, `POST /api/auth/login`, `POST /api/auth/logout`, `GET/PATCH /api/profile`, `POST /api/tokens` and `DELETE /api/tokens/:id`. Use the eval route as specified above.
- Browser routes are `POST /api/chat` for a streamed turn and `GET /api/events` for user-scoped updates. Accept a delegated test principal on the same chat handler for the isolated eval runner. Keep synthetic users out of real accounts.
- Generate input and output JSON Schemas from strict shared schemas. Use object roots and snake_case. Reject unknown fields, invalid IDs, non-finite numbers, negative quantities, unsupported enum values and oversized lists. Validate output before returning it. Include `structuredContent` and a corresponding text representation for compatible clients as specified in [MCP tools](https://modelcontextprotocol.io/specification/latest/server/tools).
- Success is a flat object with `ok: true` and the fields below. For a domain failure return `isError: true` with a safe typed payload `{ok:false, code, message, retryable, details?}`. Keep transport and protocol errors separate. Model-facing results omit secrets. The trusted caller retains the actual confirmation value.

### Eight required tools

The REST counterparts below are proposed. Each one uses the identical command and result schema as its tool, with path fields bound by the HTTP adapter. A question mark marks an optional parameter.

| MCP tool | Input | Successful result beyond `ok` | REST |
| --- | --- | --- | --- |
| `search_restaurants` | `query?, city?, cuisine?, veg?, diet?, max_price?, min_rating?, min_dish_rating?, max_eta_minutes?, min_spice?, max_spice?, exclude_allergens?, max_total?, quantity?, sort?, cursor?, limit?` | `restaurants[]` with ID, name, city, cuisine, open flag, rating, band, distance, eligible dish summaries and ETA, plus `next_cursor?` | `GET /api/restaurants` |
| `get_menu` | `restaurant_id` and optional dish filters from search | `restaurant_id, name, is_open, dishes[], excluded_count`. Each dish includes its ID, name, diet flags, allergens, spice, unit price, rating, prep, travel and ETA. | `GET /api/restaurants/:restaurant_id/menu` |
| `add_to_cart` | `dish_id, quantity?, operation?, replace_dish_id?, constraints?, expected_version?, idempotency_key?` | `cart` and changed dish IDs. For an edit the result is the full new state. | `POST /api/cart/items` |
| `view_cart` | `{}` | `cart` with version, restaurant, lines, quantities, unit prices, line totals, total, ETA, budget remaining, issues and eligibility. | `GET /api/cart` |
| `preview_order` | `expected_version?, constraints?` | `confirmation_id, expires_at, cart, address_summary, requires_second_confirmation`. No order is created. | `POST /api/orders/preview` |
| `place_order` | `confirmation_id, challenge_id?, idempotency_key?` | Discriminated result `PLACED` with `order_id, order` or `RECONFIRM_REQUIRED` with `challenge_id, total, expires_at` and no order. | `POST /api/orders` |
| `track_order` | `order_id` | `order_id, status, total, eta_minutes, timeline[], can_cancel` | `GET /api/orders/:order_id` |
| `cancel_order` | `order_id, reason?, idempotency_key?` | `order_id, status, cancelled_at` for a successful cancellation. | `POST /api/orders/:order_id/cancel` |

Use stable text IDs such as `R001` and `D0001`. Use UUIDs for user-created resources and opaque strings for confirmations. `max_price` is an inclusive unit limit, `max_total` an inclusive cart limit, `min_rating` a restaurant rating. `veg=false` never expands a profile. Convert an integer “under” limit to the greatest permitted whole-rupee value. Bound page size to 20 restaurants, default 5. A full menu may return all 25 eligible rows. Request constraints allow only narrower diet, allergens, price, spice and ETA limits.

### First integration fixture

Use the Bengaluru token above. Pass these argument objects through the SDK. The IDs here demonstrate one known valid path. Discover them from results when running Genie.

| Step | Tool and arguments | Assertion |
| --- | --- | --- |
| 1 | `search_restaurants({"veg":true,"min_spice":4,"max_total":299,"max_eta_minutes":30,"exclude_allergens":["peanut"]})` | The eligible set includes R085. Follow pagination if needed. |
| 2 | `get_menu({"restaurant_id":"R085"})` | D2114 is eligible at ₹272, spice 4, ETA 17. D2103 is excluded for peanut. |
| 3 | `add_to_cart({"dish_id":"D2114","quantity":1,"constraints":{"max_total":299,"min_spice":4,"max_eta_minutes":30,"exclude_allergens":["peanut"]}})` | Total ₹272 and one line. |
| 4 | `view_cart({})` then `preview_order({})` | Same items and total, a future expiry and one confirmation ID. No order exists. Display and stop. |
| 5 | After approval, `place_order({"confirmation_id":"<from step 4>"})` | One PLACED order, empty cart. A second placement with no retry key fails. |
| 6 | `track_order({"order_id":"<from step 5>"})` | Same owner, immutable ₹272 receipt and a valid status. Test cancellation separately before preparation. |

Keep a simple call such as `{"dish_id":"D0001","quantity":1}` valid. Default `operation=add` increments by an integer quantity, default 1. `set` sets an absolute quantity, `remove` removes the specified line, `swap` replaces `replace_dish_id` with `dish_id` preserving quantity unless specified, and `replace_cart` starts a validated one-venue cart after explicit consent in Genie. Require positive quantities for add/set/swap. To empty a cart, remove its lines. Document each operation with schema refinements. No ninth tool is needed.

## 4. Confirmation, concurrency and order lifecycle

**Why an ID belongs in code** — A preview is a short-lived right to place one exact cart. It must survive a process restart, bind to the correct owner, and become unusable after a change or a successful purchase. A model's recollection of the last turn cannot enforce those properties across two clients.

### Preview and placement transaction

1. Authenticate. Take locks in the same order for all cart writes, using profile, cart, confirmation, then relevant catalogue rows in stable ID order. Re-read the current state. Use shared locks or equivalent revision checks on catalogue data through commit. Reject empty, stale, mixed, closed, cross-city, over-budget, late or diet/allergy-incompatible carts.
2. For preview, reprice every line. Bind a random 256-bit opaque confirmation to owner, grant family, cart ID and revision, profile/address revision, effective constraints, ordered lines, prices, venue and dish revisions, total, ETA and a five-minute server-clock expiry. Store its digest. Revoke previous previews in this cart. Return the value once to the caller with the exact summary. The Genie server holds it in a protected short-lived pending action, outside the model transcript.
3. For placement, require `confirmation_id` even on the second high-value call. Match the owner and grant, lock the pending record and compare server time against expiry. Recompute the snapshot and policy inside the transaction. An expired or mismatched preview requires a fresh preview and new consent. Cart/profile edits invalidate old previews even if the changes are later undone.
4. At **₹2,000 or below**, one approved call can commit. **Above ₹2,000**, the first approved call transitions the record to `AWAITING_SECOND`, returning `RECONFIRM_REQUIRED` and a fresh challenge. There is no order, cart clear or simulation yet. Do not extend the original expiry. Require a second affirmative turn in Genie and resubmit both the original preview ID and the single-use challenge. Reject a guessed, missing, stale or pre-supplied challenge. A high-value approval never overrides a lower budget.
5. On final approval, consume the confirmation, insert one order and its lines, record the PLACED event, schedule the first transition, clear the cart and increment its revision. Commit all effects together. Enforce a unique order per confirmation. A concurrent loser gets a conflict. A failed write rolls back without a partial order.
6. Store an idempotency receipt for accepted mutations. A retry with the same key, grant and payload can return a clearly labeled prior result without placing again. A new key against a spent ID fails. Use different keys for the two approval turns. On an ambiguous timeout recover the prior result with the original request identity. Never issue a fresh purchase automatically.

On “no” or a superseding turn, remove the pending action, revoke its delegated authorization for checkout and keep the editable cart. A newly requested preview supersedes any previous one. The server can verify the sequence and credentials of an external MCP caller. It cannot independently observe human approval inside a third-party assistant. Include explicit user-confirmation requirements in tool descriptions and demonstrate the human gate in Genie.

### Error handling

| Condition | Domain signal | Client response |
| --- | --- | --- |
| Unsupported input, unknown resource | `INVALID_ARGUMENT`, `NOT_FOUND` | Ask for the missing detail or offer a verified local result. |
| Diet, allergy or unknown ingredient information | `DIET_CONFLICT`, `ALLERGEN_CONFLICT`, `UNVERIFIED_ITEM` | Block writes, explain the restriction and offer only checked options. |
| Money or delivery | `BUDGET_EXCEEDED`, `ETA_EXCEEDED` | Show the gap and ask a single relevant question. No automatic relaxation. |
| Availability or state | `RESTAURANT_CLOSED`, `OUTSIDE_CITY`, `RESTAURANT_MISMATCH`, `CART_CHANGED` | Refresh and ask before substituting or replacing. |
| Checkout | `EMPTY_CART`, `INVALID_CONFIRMATION`, `EXPIRED_CONFIRMATION`, `PREVIEW_CHANGED`, `CONFIRMATION_USED`, `CHALLENGE_REQUIRED` | Preserve the current cart and recover via review. Never infer consent from an error. |
| Terminal order | `TOO_LATE_TO_CANCEL` | Show actual status and keep it unchanged. |

### Simulator and status stream

- Persist a timeline on order creation. A proposed demo clock uses one real second per simulated minute, separately labeled from the quoted ETA. Set ACCEPTED at +2 simulated minutes, PREPARING at +4, OUT_FOR_DELIVERY after max prep and DELIVERED at the quoted ETA. For zero distance, persist the last two events in sequence even if due together.
- A periodic worker claims due orders with row locks and `SKIP LOCKED`, applies valid transitions once, and appends owner-scoped events. Catch up missed deadlines after restarts. Use the database clock, allow an injected test clock and reconcile due events before tracking or cancelling.
- Permit cancellation only in PLACED or ACCEPTED. Lock against the worker, move to terminal CANCELLED, clear deadlines and emit the event. Repeated cancellation returns the existing cancellation without another side effect. A later tick cannot resurrect it.
- Deliver committed cart/order events via authenticated SSE with sequence IDs, heartbeats and replay after `Last-Event-ID`. On reconnect or a gap, fetch the current cart and active order through the tools. Ignore lower versions, close feeds on revocation and keep a polling fallback.
