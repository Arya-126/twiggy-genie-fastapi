# Twiggy Genie

Order from a six-city food catalogue through a chat interface or a remote MCP client. The FastAPI application serves 120 restaurants, 3,000 dishes, a transactional cart and a simulated delivery service.

[Open Genie](https://twiggy-genie-fastapi.onrender.com) · [MCP endpoint](https://twiggy-genie-fastapi.onrender.com/mcp) · [REST API documentation](https://twiggy-genie-fastapi.onrender.com/docs) · [Architecture](ARCHITECTURE.md)

The deployed Docker image runs SmolLM2-135M-Instruct on CPU using llama.cpp. For a food search, the model reads the request and chooses from up to four eligible menu items. For an unresolved request or dietary conflict, it selects a relevant follow-up question. Checkout consent and commerce constraints remain enforced in Python. [Model card and Apache 2.0 license](https://huggingface.co/HuggingFaceTB/SmolLM2-135M-Instruct) · [Quantized weights](https://huggingface.co/bartowski/SmolLM2-135M-Instruct-GGUF)

## Try an order

Open **Your profile → Try demo**. Select Bengaluru, vegetarian, peanut exclusion and a ₹500 budget. Send “Order something spicy under ₹300 that arrives in 30 minutes.” Genie shows its tool calls, the proposed meal, total, address and delivery estimate. Approve the preview to place the simulated order. Track progress in the order panel or ask for the order status.

Sign up with an email and password to reuse a profile. Enable **Remember my usual order** to reorder the first line and quantity from a previous order. Use **Invite a friend** to share a table with another signed-in user from the same city. Guests edit their own lines and the host confirms. Generating another invitation rotates the link, and invitations expire after 24 hours.

Try “300 ke andar teekha veg, moongfali nahi”, “make it two”, “swap the paneer for something less spicy” or “haan”. **Right now** considers India time. **Weather picks** looks up temperature and precipitation conditions for the city and falls back to a local suggestion if the weather request fails. **Dictate** puts recognized speech into an editable message. **Read aloud** uses the browser's speech synthesizer. Device permissions and browser speech support determine voice availability.

## Get a test bearer

Each request creates a fresh user, profile and empty cart. Supported diets are `veg`, `jain`, `eggetarian` and `nonveg`. Tokens expire after 24 hours. Include the token on every MCP request.

```bash
curl -sS https://twiggy-genie-fastapi.onrender.com/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

The response is `{"token":"..."}`. In MCP Inspector, choose **Streamable HTTP**, enter `https://twiggy-genie-fastapi.onrender.com/mcp`, and add the `Authorization` header with value `Bearer <token>`. Connect and list tools. The SDK publishes input and output schemas for all eight.

| Tool | Example arguments or purpose |
| --- | --- |
| `search_restaurants` | `{"veg":true,"max_total":299,"min_spice":4,"max_eta_minutes":30}` |
| `get_menu` | `{"restaurant_id":"R001"}` |
| `add_to_cart` | `{"dish_id":"D0001","quantity":1}`. Supports add, set, remove, swap and replace_cart. |
| `view_cart` | `{}` returns lines, total, issues, revision and ETA. |
| `preview_order` | `{}` returns cart, expiry and confirmation_id. Display the preview and ask for approval. |
| `place_order` | `{"confirmation_id":"<preview>"}`. An order over ₹2,000 returns a challenge. Ask for a second approval and submit both IDs. |
| `track_order` | `{"order_id":"<order>"}` |
| `cancel_order` | `{"order_id":"<order>"}` while PLACED or ACCEPTED. |

A logged-in user can also issue a bearer with `POST /api/tokens` and revoke it with `DELETE /api/tokens/{id}`. The deployed integration supports MCP clients that accept a bearer header. OAuth discovery and assistant-specific connector marketplace registration are outside this release.

## Run locally

Use Python 3.13. From the repository root, create a virtual environment and activate it. On Windows use `.venv\Scripts\Activate.ps1`. On macOS or Linux use `source .venv/bin/activate`.

```bash
python -m venv .venv
# Activate .venv here.
python -m pip install -r requirements.txt
python -m uvicorn twiggy.app:app --host 127.0.0.1 --port 8000
```

Open [the local app](http://127.0.0.1:8000). The checked-in source files seed the catalogue on startup. SQLite initializes in `var/twiggy.sqlite3`. Run a single Uvicorn worker. Use the Dockerfile for the container build.

For local inference with Python 3.13 on x86-64 Linux or Windows, install `requirements-inference.txt`, run `python scripts/fetch_model.py var/smollm2.gguf`, and set `GENIE_GGUF` to that file before starting Uvicorn. Docker performs these steps at build time and verifies the model file's SHA-256 digest. Each inference emits a `model_usage` chat event with the token counts returned by llama.cpp.

| Setting | Default and purpose |
| --- | --- |
| `PORT` | 8000. When using another port, set this to the Uvicorn port so Genie can reach MCP. |
| `MCP_INTERNAL_URL` | Loopback HTTP at PORT and /mcp. |
| `TWIGGY_DB` | SQLite file. Point this at a persistent volume to retain account and order history across container replacement. |
| `DATASET_DIR` | Bundled directory containing restaurants.json and dishes.json. |
| `PUBLIC_ORIGIN` | Exact HTTPS origin in production. Controls browser origin validation and secure cookies. |
| `ALLOWED_ORIGINS` | Optional comma-separated additional trusted browser origins. |
| `SIM_SECONDS_PER_MINUTE` | 2 wall-clock seconds per quoted delivery minute. |
| `GENIE_GGUF` | File path for self-hosted CPU inference. The deployed image includes the verified weights. |
| `GEMINI_API_KEY`, `GENIE_MODEL` | Optional Gemini tool-calling fallback for unresolved discovery phrases. The default local agent handles the dataset without provider calls. |

The public service uses Render's free tier in Singapore. A cold start can take time, and container replacement clears the local SQLite file. Use synthetic profiles on the hosted demo. Local installations retain data in their configured database. [Render free-service behavior](https://render.com/docs/free)

## Evaluation and verification

### Public deployment with SmolLM2

**40/40 scenarios passed with zero observed constraint violations.** On December 23, 2026, between 04:41 and 04:46 UTC, the runner exercised all 40 supplied intents over HTTPS against release `4d20bcc`. Every initial request produced a verified SmolLM2-135M-Instruct completion. Seventeen cases reached checkout, and each created one order after a separate affirmative turn. [Per-intent replies, tool traces, usage and timings](evals/live-results.json)

| Live metric | Measured result |
| --- | ---: |
| Mean initial chat turn | 5.93 s |
| Mean chat time per case, including approval when needed | 6.15 s |
| Median / 95th-percentile chat time per case | 3.54 s / 10.79 s |
| Mean inference time reported by the server | 4.63 s |
| MCP tool calls | 136 total · 3.40 per case |
| Model calls | 40 |
| Input / generated tokens | 5,802 / 40 |
| Actual incremental model charge for all 40 cases | **US$0.00** |

Chat times measure elapsed client time for the streamed chat HTTP requests. Account creation, evaluator state checks and time spent waiting for a human are excluded. The tool trace contains 40 cart reads, 28 restaurant searches, and 17 calls each to read a menu, add an item, preview and place an order.

The quantized model ran on the existing free Render CPU instance. There was no paid inference API or additional compute purchase for this run. Each output token selected an option by number. For all 17 dish selections the model chose the first eligible candidate, so this run establishes successful ordering while leaving preference-ranking quality unmeasured.

The first deployment could not load its Linux inference library and recorded zero completions. The release above builds llama.cpp against its host runtime, verifies generation during the image build and uses single-threaded vectorized inference. [Initial deployment results](evals/live-results-first-deploy.json)

Reproduce the live measurement with `python evals/deployed.py https://twiggy-genie-fastapi.onrender.com`. The runner creates a fresh synthetic user per case, submits the original request, captures the server's inference and MCP events, and sends “yes” after a valid preview. It checks the user's cart, order history and receipt through the public API. Each completed intent is checkpointed. Use `--resume` to continue an interrupted run on the same deployment.

### Local baseline and regression suite

```bash
python planning/audit_dataset.py --check
python -m pip install pytest playwright
python -m pytest -q tests
python evals/run.py
python -m playwright install chromium
# Set CHROME_BIN to an installed Chrome executable, or an empty string for Playwright Chromium.
python tests/browser_smoke.py
python evals/live_smoke.py https://twiggy-genie-fastapi.onrender.com --inspector
```

The sample runner starts an isolated HTTP server and SQLite database, creates 40 separate users through the required token API, submits the original intent text, examines the cart and order records, and sends a subsequent “yes” for a valid preview. Its metric includes attempted MCP calls across the initial turn and approval turn. Latency includes local HTTP, MCP and state observation. JSON output preserves case IDs, selected dish IDs, visible replies and failures. [Recorded results](evals/results.json)

| Local end-to-end metric | Recorded result |
| --- | ---: |
| Correct scenario handling | 40/40 |
| Observed constraint violations | 0 |
| Mean MCP calls per case | 3.4 |
| Mean full-task time | 1733.3 ms |
| 95th-percentile full-task time | 2699.8 ms |
| Mean first-turn time | 1300.9 ms |
| Model spend for this run | USD 0 |

The accompanying suite passed 42 automated tests. The exhaustive policy test evaluates 96,000 dish/diet/allergen combinations. Headless Chrome completed the checkout smoke on desktop and the layout check at 390 pixels.

The scenario rubric credits an accurate local no-match. The original fixtures leave four behaviors unexercised. Pune has no paneer biryani for case 5, case 6 names a missing restaurant, and cases 15 and 29 request chicken biryani in cities without a matching menu. The independent suite directly tests eight injected venues, a real ₹2,280 order, the ₹2,000 boundary, consent, identity isolation and concurrent placement. See the [catalogue audit](planning/DATA_AUDIT.md) for each case.

The browser smoke test uses real Chrome and HTTP, with simulated speech recognition and synthesis callbacks. The optional Gemini and weather adapters have response-fixture tests. The public checkout smoke uses an actual remote SDK session and the Inspector CLI.

## Walkthrough

1. Connect Inspector with a peanut-excluding Bengaluru profile. D0010 is Lemon Rice and its peanut tag blocks the write. D0001 can enter the same cart.
2. Ask “make it two” with an empty cart, then repeat with a single item. Genie requests a target in the first case and validates an absolute quantity in the second.
3. Preview an order and change its quantity. The original confirmation fails. Preview again and approve. The SQLite write transaction consumes the quote and inserts the order together.
4. Reproduce the regression named `test_later_item_inherits_chat_allergen`. The first implementation stored a chat exclusion only on the original line. A later direct add of D0010 omitted it. The regression initially failed. Cart-level restrictions now participate in every eligibility check and the transaction rolls back the unsafe write.
