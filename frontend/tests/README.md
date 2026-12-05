# Intake browser smoke

Install the project dependencies with `uv sync --locked` in `backend` and
`npm ci` in `frontend`. Run the following in separate terminals from the repo root.

```sh
cd backend
uv run --locked uvicorn intake_demo:app --app-dir tests --host 127.0.0.1 --port 8000
```

```sh
cd frontend
npm run dev -- --hostname 127.0.0.1
```

```sh
cd frontend
npx playwright-core install chromium
npm run test:smoke
```

The test backend uses a synthetic fixture, recorded model responses, and an
in-memory repository. The browser uses the actual Next rewrite and FastAPI
routes to upload, select, view citations and the timeline, and download the
provider PDF and JSON. It also exercises the escalation screen.
