# Twiggy architecture

```mermaid
flowchart LR
  Browser -->|cookie /api/chat| Genie
  Genie -->|user bearer, HTTP SDK| MCP
  Inspector -->|user bearer /mcp| MCP
  Browser -->|cart and account API| FastAPI
  MCP --> Commerce
  FastAPI --> Commerce
  Commerce --> Catalogue
  Commerce --> SQLite
  Simulator --> SQLite
  SQLite --> SSE
  SSE --> Browser
```

## Runtime boundaries

The web service runs one FastAPI/Uvicorn process. The official Python MCP SDK handles Streamable HTTP, session negotiation, tool discovery, structured outputs and protocol errors. A common ASGI middleware resolves the user on each protected request. MCP accepts a bearer header. The browser uses an HttpOnly, SameSite cookie. Passwords use bcrypt and bearer lookup uses token digests. Domain functions derive ownership from request context.

Genie uses a loopback SDK connection with the authenticated user's grant. The deployed service loads a pinned, quantized SmolLM2-135M-Instruct model into its process on first inference. After commerce filters the catalogue, the model sees the user request and up to four eligible options. Constrained decoding produces the index of the dish to select, or of a follow-up question when the request needs clarification. Python renders the prices, ETA and approvals from the tool results. The model cannot invoke payment or change dietary rules. A separate Gemini search adapter can be enabled for unresolved phrases.

One lock serializes access to the shared CPU model, and a per-user async lock serializes chat turns. Each completed generation emits its model identity, selected option, input and output token counts, elapsed time and inference charge. The release image compiles llama.cpp against its Linux runtime and generates a token during the build. Catalogue projections omit restaurant descriptions from tool results, prompts and UI elements.

## Catalogue and rules

Original IDs are preserved. Prices are whole INR, and all totals are integer sums of quantity times unit price. Dishes carry their own diet, Jain flag, spice, allergens and prep time. A result must satisfy diet, exclusions, availability, city, price and ETA on the same item. Restaurant ETA uses Haversine distance at 25 km/h, rounded up, plus prep. The cart uses maximum prep time and one trip. Profiles lacking coordinates use the mean restaurant location in the requested city. The fixture's open flag controls service availability.

SQLite stores users, profiles, grants, cart lines, cart-wide exclusions and spending limits, quotes, immutable order receipts, retry results, pending dialogue and group membership. Store.py owns initialization and sessions. Commerce.py is shared by REST and MCP. Each mutation starts BEGIN IMMEDIATE. Rejected changes roll back. A cart can hold items from one venue. Per-user and group restrictions combine conservatively. Only the line author can edit their contribution. The host alone can commit a shared order.

## Confirmation and retries

A preview records the digest of a random confirmation ID, owner, exact serialized cart, revision and expiry five minutes in the future. Every mutation increments the revision and revokes outstanding quotes. A profile edit also revokes the quote. Placement re-reads availability and eligibility inside its write transaction. At a total over ₹2,000 the first approval issues a second random challenge. The next approval must provide both values. The final write saves the receipt, clears cart state and invalidates the quote atomically. Optional idempotency keys on add and place return the prior outcome for the same arguments.

Genie holds the preview ID server-side. Its stream sends a display reference that binds approval buttons to the latest review. A later affirmative turn commits. An edit or negative reply clears pending consent. Third-party assistants control their own consent UI. The service independently enforces token ownership, quote expiry, cart contents and the high-value challenge.

## Delivery and reconnect

Each receipt records a creation time, quoted ETA and prep time. The simulator reconciles stored orders every second. It moves through PLACED, ACCEPTED, PREPARING, OUT_FOR_DELIVERY and DELIVERED. CANCELLED is terminal. Status reads and cancellations also reconcile time before making decisions, including after process restarts. The event stream sends a current user-scoped snapshot on connection and when cart or order status changes. Reconnect recovers the latest state. Chat text and tool activity stream separately.

## Operating limits

This implementation targets one application instance. Conversation locks are process-local. SQLite persistence depends on the filesystem supplied by the host. The bundled catalogue is a snapshot, with no payment or real delivery integration. Dietary checks cover declared dataset tags. Unsupported restrictions prompt clarification. The default natural-language parser covers common English and Hinglish ordering expressions. Model fallback broadens search interpretation when configured. The UI retains displayed conversation text for the current page and stores pending approvals and order state on the server.

See [test and deployment instructions](README.md) and the [verified data inventory](planning/DATA_AUDIT.md).
