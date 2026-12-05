.PHONY: dev test eval db-apply

dev:
	mkdir -p ~/.local/state/uptake-claude  # else Docker creates missing parents root-owned
	docker compose up --build --watch

test:
	cd backend && UPTAKE_LLM_MODE=replay uv run --locked pytest
	cd frontend && npm run typecheck && npm run lint

eval:
	PYTHONPATH=backend uv run --project backend --locked python -m evals.run $(if $(SMOKE),--smoke)

db-apply:
	cd backend && uv run --locked python -m app.db_apply
