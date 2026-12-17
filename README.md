<p align="center">
  <a href="https://reikun.app/">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="assets/emblems/emblem-dark.svg">
      <img src="assets/emblems/emblem.svg" alt="Reikun emblem" width="128">
    </picture>
  </a>
</p>

<h1 align="center">Reikun (例訓) — Semantic Japanese Dictionary & Reading Assistant</h1>

<p align="center">
  A Semantic Japanese Dictionary & Reading Assistant — search English or Japanese words and sentences, break them down word-by-word, see meanings and furigana, inspect kanji, and get grammar explanations tuned to your JLPT level.
</p>

<p align="center">
  <a href="https://github.com/AnkS4/Reikun/releases">
    <img src="https://img.shields.io/github/v/release/AnkS4/Reikun?style=flat&color=8b5cf6" alt="Release">
  </a>
  <a href="https://github.com/AnkS4/Reikun/blob/main/LICENSE">
    <img src="https://img.shields.io/badge/license-Apache--2.0-00a86b?style=flat" alt="License">
  </a>
  <a href="https://reikun.app/">
    <img src="https://img.shields.io/badge/Try_it_live-reikun.app-3a86ff?style=flat" alt="Try it live">
  </a>
  <a href="https://github.com/AnkS4/Reikun/blob/main/CHANGELOG.md">
    <img src="https://img.shields.io/badge/Changelog-Keep_a_Changelog-1abc9c?style=flat" alt="Changelog">
  </a>
</p>

## Demo

![Reikun demo — search, sentence breakdown, grammar explanation, conjugation tables, kanji tooltip and card](docs/videos/demo_v1.0_tight.gif)

## Features

- **Hybrid Search with query routing**: Dense + BM25 sparse vectors fused server-side in Qdrant (RRF). `mode=auto` routes the query: Japanese → BM25 + exact match, English word → hybrid + commonness prior, English sentence → dense-weighted fusion.
- **Opt-in romaji search**: the Japanese edition's search-row toggle accepts Hepburn/Kunrei/Wapuro input (`ohayou`, `bento`, `ramen`) and converts it to Japanese before searching. The strict table leaves ordinary English untouched, and dictionary-aware resolution supplies long-vowel spellings the literal conversion misses (`bento` → べんとう, `ramen` → ラーメン, `tokyo` → とうきょう). The preference is shared between the SPA and Lite through the `lite_translit` cookie; Lite uses a native HTML form, so it stays JavaScript-free.
- **Query Rewriting**: Natural-language questions ("how do you say hospital") are normalised to dictionary glosses before retrieval — regex heuristics handle common question forms, and the shipped `QUERY_REWRITE=auto` config adds LLM pivoting to ranked Japanese headwords for descriptive queries
- **Sentence Breakdown**: Paste Japanese text and Sudachi splits it into word units — furigana on top, gloss underneath, full breakdown on hover. Inflection tails merge into single chips and adjacent segments re-resolve into JMdict compounds
- **Kanji Lookup**: Deterministic kanji information (no LLM) — stroke-order diagrams (KanjiVG), readings, meanings, and common compound words
- **Grammar Explanations**: AI-generated explanations calibrated to your JLPT level (N5–N1) via a configurable LLM provider, on demand only, with a smaller fallback model if the primary is exhausted
- **Feedback & Telemetry**: Thumbs-up/down feedback and query telemetry as JSON events (stdout sink, picked up by platform logs) or a local SQLite file; search queries are logged verbatim (feedback/explanation text stays SHA-256-only; `QUERY_LOG=hash` redacts query text to hashes in both sinks) and SQLite rows are kept indefinitely by default (`TELEMETRY_RETENTION_DAYS` adds an automatic purge window when set). Cloudflare Web Analytics is supported but off by default (`PUBLIC_CF_ANALYTICS_TOKEN`); when enabled, it loads the cookieless beacon from `static.cloudflareinsights.com` — the only third-party request the app can make, and it is disabled unless the token is set
- **Interface**: Search-first landing page, furigana (`<ruby>`) headwords, animated stroke order, light/dark themes, five-locale UI chrome (en/es/hi/ja/mr), shareable URLs (`?q=猫&level=N3`), one-click level-aware grammar explanations
- **JavaScript-free UI**: A server-rendered `lite` variant at `/lite` (`app/lite/`) mirroring the main interface — same hero, example/recent search pills, random-kanji button and furigana toggle (all cookie/form/link based, no scripts), light/dark themes with a system default (the choice is shared with the full version via the `lite_theme` cookie, so switching variants keeps your look), `<ruby>` furigana and static stroke diagrams, no client bundle; usable without JavaScript, in text browsers and on slow connections. Each variant shows a switch link for the other (top-right in both; the lite side needs `WEB_BASE_URL`, which docker-compose sets)
- **HTTP API**: FastAPI layer (`app/api.py`) over the same pipeline — SSE streaming for explanations and JSON-shaped rendering (ruby parts, kanji card, segment chips, stroke data) for the web frontend

## Tech Stack

- **Frontend**: SvelteKit static SPA (`web/`, adapter-static); self-hosted IBM Plex subset web fonts (in-repo, OFL-1.1)
- **API**: FastAPI + Uvicorn (the production serving process; one worker)
- **Vector Database**: Qdrant (named dense + sparse vectors, server-side RRF hybrid)
- **Embeddings**: FastEmbed — `all-MiniLM-L6-v2` (dense, 384-dim) + `Qdrant/bm25` (sparse), ONNX-quantized for CPU
- **LLM**: Nebius (Nemotron-3_5-Lightning, default), Groq, Gemini, or Cohere via `LLM_PROVIDER` — powers grammar explanations, optional query rewriting, and LLM-judged evals (token-budgeted)
- **Telemetry**: JSON events (`app/common/telemetry.py`); optional SQLite sink (`app/common/telemetry.py`)
- **Containerization**: Docker & Docker Compose

## Installation

### Prerequisites

- **Docker and Docker Compose** (recommended path — runs the app + Qdrant)
- **LLM API key** — powers grammar explanations and optional query rewriting (see `docs/configuration.md` for provider options); search and kanji lookup work without it when `QUERY_REWRITE=heuristic` or `off`
- **Git** (to clone) and ~3 GB free disk (dictionary data + embedding models)
- Local development only: **Python 3.14+** and **[uv](https://docs.astral.sh/uv/)** (dependency manager — `pip` works too)

### Setup

1. **Clone the repository**:
   ```bash
   git clone https://github.com/AnkS4/Reikun
   cd Reikun
   ```

2. **Set up environment variables**:
   ```bash
   cp .env.example .env
   # Edit .env: see docs/configuration.md for all options
   ```

### Running the Application

#### Option 1: Docker (Recommended)

First run — pass `INGEST_VIA_DOCKER=1` on the compose command so the API container downloads, builds, and ingests all ~219k entries at boot (embedding takes ~1 hr). `scripts/startup.py` handles this: wait for Qdrant → check state → download → build → ingest with retries, then launch the app (also exposed as `--ingest`; `--ingest-only` runs just the pipeline). Plain `up` never ingests; do not put this flag in `.env`.

```bash
INGEST_VIA_DOCKER=1 docker compose up -d --build
```

Once Qdrant is populated, omit the flag so the same stack just serves; plain startups never touch the collection. To pick up upstream JMdict edits later, run with the flag again: a populated collection is only topped up (rsync delta, then an upsert of new or edited entries):

```bash
docker compose up -d        # API at http://localhost:8000, frontend at http://localhost:5173
docker compose logs -f app  # follow API logs
docker compose down
```
The `models` volume is seeded from the image only when it is first created, so after changing the embedding model run `docker compose down -v` (or remove the `models` volume) before rebuilding.

The JavaScript-free view is served by the API process at
[http://localhost:8000/lite](http://localhost:8000/lite) (`/lite/search`, `/lite/kanji/家`, `/lite/conjugations?word=走る`).
Search and dictionary links use `GET` and remain bookmarkable. Lite preference changes and clearing recent searches use HTML `POST` forms that return to the current page. Use the controls rather than opening an old toggle URL. No anti-bot cookie is required.

Both the API (`app`) and frontend (`web`) run in Docker. The browser calls same-origin `/api`; the web container proxies those requests to `app` over the Compose network.

#### Option 2: Local Development

For local development without Docker:

1. **Install Python dependencies** (creates `.venv` and installs locked deps):
   ```bash
   uv sync
   ```

2. **Download and process data**:
   ```bash
   uv run python -m scripts.ja.fetch_edrdg    # JMdict NG + KANJIDIC2 XML from EDRDG (needs rsync)
   uv run python -m scripts.ja.fetch_kanjivg  # KanjiVG stroke-order SVGs
   uv run python -m scripts.ja.build_chunks   # parse + chunk → data/processed/ja/
   ```

3. **Start Qdrant**:
   ```bash
   docker compose up -d qdrant
   ```

4. **Ingest data into Qdrant** (~219k entries; `--common` loads a ~37k quick-test subset; cached in `data/`; a rebuild refuses to drop a collection that already holds points unless you add `--force`, while `--update` tops one up in place):
   ```bash
   QDRANT_HOST=localhost uv run python -m scripts.common.ingest
   ```
   The Spanish edition is a separate pack: `bash scripts/es/sync_data.sh` downloads the weekly Tatoeba exports and rebuilds `data/processed/es/` (chunks plus the families, verb and idiom indexes) from the Wiktionary extracts; `--upload` also refreshes the `es_words` collection. The Wiktionary extraction itself stays a manual step, described at the top of that script.

5. **Run the HTTP API** — the same app the Docker image serves (`app/api.py`, routes at the root):
   ```bash
   uv run uvicorn app.api:app --reload          # Swagger UI at http://localhost:8000/docs
   ```

6. **Run the SvelteKit web frontend** (`web/` — needs the API running from step 5):
   ```bash
   cd web && npm ci && npm run dev          # dev server → http://localhost:5173
   npm run check                            # svelte-check type diagnostics
   npm run build                            # static build → web/build/ (adapter-static)
   ```

   The build syncs brand assets into `web/static/`. No `web/.env` is needed for local development: Vite proxies `/api` and both Lite editions to `http://127.0.0.1:8000`. Set `VITE_API_PROXY_TARGET` if the backend runs elsewhere. For deployment, serve the same-origin routes through the Worker or an equivalent proxy, or set `PUBLIC_API_BASE` at build time for a separate API origin (see `web/.env.example`).

7. **(Optional) Lint + tests** (the main CI checks; the full list is in `docs/CONTRIBUTING.md`):
   ```bash
   uv run ruff check .
   uv run ty check app
   uv run pytest -q                        # API + telemetry tests; no Qdrant needed
   uv run python -m scripts.dev.check_i18n # shared i18n key/placeholder parity
   uv run python -m scripts.dev.export_openapi && git diff --exit-code docs/api/openapi.json
   ```

### URL parameters

Search state lives in the URL, so results are shareable and the browser back button works:

| Param | Example | Meaning |
|---|---|---|
| `q` | `?q=食べる` | Runs the search on load |
| `level` | `?level=N3` | JLPT level used for grammar explanations (remembered until changed) |
| `kanji` | `?kanji=猫` | Legacy deep link — redirects to a single-kanji `?q=` search |

## Project Structure

<!-- Concise overview of the full structure; see the docs/ and eval/ trees -->
```
Reikun/
├── app/         # FastAPI backend
│   ├── api.py, config.py  # HTTP routes; settings from .env
│   ├── common/      # shared: embedder, llm, query_rewrite, ratelimit, telemetry
│   ├── ja/          # Japanese pack: retrieval, segment, kanji, grammar, conjugation, transliterate, …
│   ├── es/          # Spanish pack: search, explore, families
│   ├── lite/        # JavaScript-free Lite UI (both packs)
│   └── static/      # Lite CSS and icon font
├── web/         # SvelteKit static SPA frontend
├── assets/      # Brand assets (favicons, icons, OG images)
├── docs/        # API spec, screenshots, demo videos
├── eval/        # Gold set, benchmarks, reports
├── scripts/     # Container entrypoint and data/dev tooling (run as python -m scripts.<dir>.<name>)
│   ├── startup.py   # `reikun` entrypoint: optional ingest pipeline, then the API
│   ├── common/      # shared: ingest (Qdrant), push_snapshot, util helpers
│   ├── ja/          # Japanese pack: fetch_edrdg, fetch_kanjivg, build_chunks
│   ├── es/          # Spanish pack: filter_dumps, build_chunks (+ families, explore), sync_data.sh
│   └── dev/         # repo tooling: check_i18n, export_openapi, lite icons/tokens, brand assets
├── data/        # Raw/processed dictionary data, stroke SVGs
├── models/      # Cached embedding models
├── Dockerfile
└── docker-compose.yml
```

## Momentum Guide: Nebius & NVIDIA

Reikun is built for the [Nebius × NVIDIA Global AI Hackathon](https://nebiusglobalaihackathon.devpost.com).

- **Nebius Token Factory** is the default LLM provider (`LLM_PROVIDER=nebius`, `nvidia/Nemotron-3_5-Lightning`) — a runtime call to the Token Factory API powers the one-click, JLPT-calibrated grammar explanations and the Japanese-pivot query rewriting.
- **NVIDIA Nemotron** scores 93.3% Hit@1 on descriptive queries (see [Evaluation](#evaluation)) while reasoning-free inference keeps warm calls under 1s after `chat_template_kwargs: {"enable_thinking": false}` tuned Nemotron's default reasoning off for a latency-sensitive UX.
- Groq/Gemini/Cohere remain one-env-var alternatives, but the shipped default — and the production instance at reikun.app — is Nebius + Nemotron.

## Evaluation

360-query gold set: 300 ranking + 60 descriptive. The table uses the 218,786-point local collection, `mode=auto`, and default retrieval settings. Methodology: [eval/reports/eval.md](eval/reports/eval.md).

### Ranking queries (300)

Default config (`QUERY_REWRITE=auto`):

| subset | n | Hit@1 | Hit@2 | Hit@5 |
|---|---|---|---|---|
| en_verbs | 60 | 58 (96.7%) | 59 | 60 |
| en_words | 60 | 56 (93.3%) | 59 | 60 |
| ja_hiragana | 60 | 58 (96.7%) | 60 | 60 |
| ja_katakana | 60 | 60 (100.0%) | 60 | 60 |
| ja_words | 60 | 60 (100.0%) | 60 | 60 |
| **ranking total** | **300** | **292 (97.3%)** | **298** | **300** |

All 300 queries have a valid answer in the top 5; median ~15 ms per query. Per-query misses: [headword report](eval/reports/headword_eval.md).

### Descriptive queries (60)

Every model in the shipped provider defaults, plus the two retired Nebius predecessors (`*`), tested under the current Japanese-pivot rewrite (`QUERY_REWRITE=auto`), sorted by Hit@1, then Hit@2/Hit@5:

| provider | model | Hit@1 | Hit@2 | Hit@5 |
|---|---|---|---|---|
| Groq | `openai/gpt-oss-120b` | 57 (95.0%) | 57 | 57 |
| Nebius | `nvidia/Nemotron-3_5-Lightning` | 56 (93.3%) | 56 | 56 |
| Nebius* | `nvidia/NVIDIA-Nemotron-3-Nano-30B-A3B` | 56 (93.3%) | 56 | 56 |
| Nebius | `nvidia/Nemotron-3.5-Super-VL` | 55 (91.7%) | 55 | 55 |
| Nebius* | `nvidia/nemotron-3-super-120b-a12b` | 54 (90.0%) | 54 | 54 |
| Cohere | `command-r-plus-08-2024` | 53 (88.3%) | 53 | 54 |
| Cohere | `command-a-plus-05-2026` | 49 (81.7%) | 51 | 52 |
| Gemini | `gemini-3.5-flash-lite` | 46 (76.7%) | 46 | 48 |
| Groq | `openai/gpt-oss-20b` | 21 (35.0%) | 26 | 33 |

*Deprecated by Nebius Token Factory (Nov 9, 2026); migrated to non-deprecated replacements (Nemotron-3_5-Lightning, Nemotron-3.5-Super-VL).

Single-run scores; one-query gaps are within the paraphrase suite's ±1 jitter. Per-model details: [descriptive_models.md](eval/reports/descriptive_models.md).

## Licenses and data sources

- **JMdict**: Japanese-English dictionary data © Jim Breen & EDRDG (CC BY-SA 4.0)
- **KANJIDIC2**: Kanji dictionary data © Jim Breen & EDRDG (CC BY-SA 4.0)
- **Tatoeba via JMdict**: Japanese–English examples (CC BY 2.0 FR), including material from the original public-domain Tanaka Corpus
- **KanjiVG**: Kanji stroke order diagrams © Ulrich Apel (CC BY-SA 3.0)
- **Spanish and English Wiktionary**: Spanish definitions, forms, etymologies and English glosses (CC BY-SA 4.0)
- **Spanish–English Tatoeba**: Linked examples with source IDs and contributor credits (CC BY 2.0 FR)
- **wordfreq**: Japanese and Spanish frequency estimates (Apache-2.0 software; CC BY-SA 4.0 frequency data)
- **Synthetic headword audio**: [VOICEVOX Nemo](https://voicevox.hiroshiba.jp/nemo/term) (synthetic voice; the separately hosted clips follow its output terms)

Reikun's original code is licensed under [Apache-2.0](LICENSE). The
[third-party notices](NOTICE) list the separate terms for the data,
derived artifacts, interface assets and local models. The full web build
also ships the license texts for bundled browser dependencies. Reikun's
Japanese data refresh is described in [Configuration](docs/configuration.md#japanese-data-refresh).
