# uptake

## Intake access

The browser signs in with an existing Supabase Auth email and password account.
Set `SUPABASE_URL` to the project's HTTPS URL and configure
`SUPABASE_PUBLISHABLE_KEY` and `SUPABASE_DB_URL` on the backend. Serve the browser
over HTTPS outside loopback development. The browser receives an HttpOnly
access cookie and prompts for sign-in again when it expires.

Patients can open their own saved summaries by session ID. To let a clinician
read, export, and approve a specific summary, set `app_metadata.uptake_role` to
`provider` on their Supabase Auth user through the administrator API, preserving
its other metadata. Grant access through the private database connection after
applying the schema with `make db-apply`.

```sql
INSERT INTO uptake_codex.provider_access (session_id, provider_id)
VALUES ('<session ID>', '<Supabase Auth user UUID>')
ON CONFLICT DO NOTHING;
```

The provider signs in and enters the session ID under **Open saved summary**.
Deleting the grant removes shared access. Approval records the verified provider
and timestamp with a SHA-256 digest of the stored JSON export. The UI shows
a draft whenever the export changes or a historical approval lacks attribution
or a matching digest.

API clients can send `Authorization: Bearer <Supabase access token>` to every
intake route. Browser sign-in uses `POST /api/auth/sign-in` with email and
password JSON, `GET /api/auth/me` returns `{ "provider": boolean }`, and
`POST /api/auth/sign-out` clears the browser cookie. Send `X-Uptake-Request: 1`
with sign-in, sign-out, and cookie-authenticated POSTs. Missing or invalid
credentials return 401. A patient requesting approval gets 403. A request for a
session outside the caller's scope gets 404. `GET /health` stays public.

For a legacy session, sign in from the browser that holds its original session
cookie and open it by ID. The browser calls `POST /api/intake/{id}/claim` to
transfer ownership once using the verified identity and the original cookie.
Output and export reads are recorded in `uptake_codex.access_audit` with the
session ID, verified actor ID, action, and timestamp.
