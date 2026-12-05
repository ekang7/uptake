# Uptake

Uptake turns a patient's health conversations with consumer LLMs (ChatGPT, Claude) into a structured pre-visit intake for their clinician. It extracts clinical facts with citations to the source messages, asks the patient follow-up questions to fill gaps in an intake form, and renders a SOAP-style summary and symptom timeline.

It collects and organizes. It never diagnoses or recommends treatment.

- What we're building: [docs/SPEC.md](docs/SPEC.md)
- What's next: [docs/PLAN.md](docs/PLAN.md)
- Why things are the way they are: [docs/DECISIONS.md](docs/DECISIONS.md)
- Rules for agents working on the repo: [CLAUDE.md](CLAUDE.md)

## How it works

```
Ingest → Safety screen → Extract → Completeness check ─┬─ gaps → Generate questions → Patient answers → (re-screen) …
                                                       └─ done → Render summary + timeline
           red flag on a current emergency → ESCALATED (intake stops)
```

A deterministic state machine ([backend/app/orchestrator.py](backend/app/orchestrator.py)) owns the loop, budgets and termination. Each LLM step is a plain typed function, `run_<agent>(In) -> Out`, with Pydantic models on both sides.

| Area | Location |
|---|---|
| Data models | [backend/app/models.py](backend/app/models.py) |
| Ingestion (ChatGPT, Claude, pasted text, portal chat) | [backend/app/ingest/](backend/app/ingest/) |
| Health-relevance classifier | [backend/app/classifiers/](backend/app/classifiers/) |
| Agents (safety, extractor, reconciler, completeness, question_gen, summarizer) | [backend/app/agents/](backend/app/agents/) |
| Prompts, one per agent | [prompts/](prompts/) |
| Intake form, red-flag rules, escalation text | [schemas/](schemas/) |
| Quote and grounding validators | [backend/app/validators.py](backend/app/validators.py) |
| Clinical Tables and web search tools | [backend/app/tools/](backend/app/tools/) |
| API (FastAPI) | [backend/app/api.py](backend/app/api.py) |
| Frontend (Next.js, patient flow + provider view) | [frontend/](frontend/) |
| Synthetic patients | [fixtures/](fixtures/) |
| Evals | [evals/](evals/) |

### Entrypoints

**Backend.** `uvicorn app.api:app` serves the FastAPI app in [backend/app/api.py](backend/app/api.py). Routes are thin wrappers; the logic is in [backend/app/orchestrator.py](backend/app/orchestrator.py), whose `_advance` drives the state machine. All routes except `/health` are under `/sessions` and need the bearer token.

| Route | Orchestrator | Effect |
|---|---|---|
| `POST /sessions` | `create` | Ingest an upload or pasted text, run the relevance filter |
| `POST /sessions/{sid}/selection` | `select` | Screen, extract, check completeness, generate questions |
| `POST /sessions/{sid}/answers` | `answer` | Re-screen, re-extract, then ask more or render |
| `GET /sessions/{sid}/{conversations,questions,summary,timeline,provider}` | | Read session state |
| `GET /sessions/{sid}/export/{kind}` | | PDF or JSON export |

**Frontend.** [frontend/app/page.tsx](frontend/app/page.tsx) is the patient flow (Upload → Picker → Questions, in [frontend/components/PatientFlow.tsx](frontend/components/PatientFlow.tsx)). [frontend/app/provider/[id]/page.tsx](frontend/app/provider/[id]/page.tsx) is the provider view for one session.

**Without the UI.** [scripts/demo.sh](scripts/demo.sh) drives the whole flow through the API with curl, from upload to provider PDF.

## Setup

Requirements: Docker, [uv](https://docs.astral.sh/uv/), Node 24, a hosted Supabase project and an Anthropic API key.

```sh
cp .env.example .env   # fill in Supabase, Anthropic and API_TOKEN (any long random string)
make db-apply          # create the tables in Supabase
make dev               # backend on http://localhost:8100, frontend on http://localhost:3100
```

Without `make`, run `docker compose up --build --watch` from Git Bash.

Compose passes `API_TOKEN` to the frontend as `NEXT_PUBLIC_API_TOKEN`. The frontend calls the backend at `http://localhost:8100` ([frontend/lib/api.ts](frontend/lib/api.ts)); if you change `BACKEND_PORT`, also set `NEXT_PUBLIC_API_URL`. `FRONTEND_PORT` changes the frontend port. Model names per agent are set in [backend/app/config.py](backend/app/config.py) and can be overridden from `.env`.

### Using the app

Open http://localhost:3100. These steps make live LLM calls and cost money.

1. Upload an export. Synthetic ones: `fixtures/patients/<pXX>/chatgpt/conversations.json` or `fixtures/patients/<pXX>/claude/conversations.json` (patients `p01` to `p10`). Good ones to start with:

   | Patient | Conversations | Shows |
   |---|---|---|
   | `p02` | Jawline and back breakouts; Reversing a Linked List in Python | Relevance filter: the coding chat is marked not health-related |
   | `p05` | Sun protection for outdoor construction work; Dad's nose sore | Subject attribution: the dad's sore is not the patient's |
   | `p01` | Itchy elbows; Preparing for a dermatology visit | Plain happy path |
   | `p10` | Two welts chats and a gardening chat | Facts merged across conversations |

   From a Windows browser with the repo in WSL, type `\\wsl$` in the file picker to reach the files.
2. Deselect any conversations you don't want processed.
3. Answer the follow-up questions.
4. The provider view opens at `/provider/<session id>`, with PDF and JSON export.

### UI only (mock mode)

To click through the screens with no backend and no API cost, serve canned data from [frontend/lib/mock.ts](frontend/lib/mock.ts):

```sh
cd frontend
npm install
NEXT_PUBLIC_MOCK=1 npm run dev   # http://localhost:3000
```

In PowerShell, run `$env:NEXT_PUBLIC_MOCK="1"` first, then `npm run dev`.

## Testing

```sh
make test          # backend tests on recorded LLM responses + frontend typecheck and lint
make eval          # scored evals against live models (costs money)
make eval SMOKE=1  # smaller eval run
scripts/demo.sh    # end-to-end demo against the compose stack (live LLM calls)
```

## Data

Use only the synthetic fixtures in `fixtures/` or data you generate. Never commit real patient data.
