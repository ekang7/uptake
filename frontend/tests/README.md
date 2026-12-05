# Intake browser smoke

Install the project dependencies with `uv sync --locked` in `backend` and
`npm ci` in `frontend`. Run the following in separate terminals from the repo root.

```sh
cd backend
uv run --locked uvicorn intake_demo:app --app-dir tests --host 127.0.0.1 --port 8000
```

```sh
cd frontend
npm run build
npm run start -- --hostname 127.0.0.1
```

```sh
cd frontend
npx playwright-core install chromium
npm run test:smoke
```

The test backend uses a synthetic fixture, recorded model responses, and an
in-memory repository. The browser uses the actual Next rewrite and FastAPI
routes to upload, select, view citations and the timeline, and download the
provider PDF and JSON. It also exercises paste and the escalation screen.

The interactive journey uses the same generated Claude upload and the isolated
D1 recordings, extended for the demo. It submits free text, a numeric zero,
a choice, a boolean false, and a calendar date, then skips a follow-up. The
script prints the exact submitted JSON and verifies that the provider review
shows a draft until approval, that the API persists the approval timestamp,
and that the JSON download matches the pre-approval export. The smoke injects
distinct synthetic patient and provider cookies and switches accounts before
opening the saved summary by ID. The offline ASGI app grants the synthetic
provider access to its in-memory demo sessions and uses recorded responses.
