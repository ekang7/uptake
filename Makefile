.PHONY: dev test eval db-apply db-check

dev:
	docker compose up --build backend frontend

test:
	cd backend && uv run --locked pytest
	npm --prefix frontend run lint
	npm --prefix frontend run typecheck

eval:
	cd backend && uv run --locked python -m app.eval $(EVAL_ARGS)

db-apply:
	cd backend && uv run --locked python -m app.db apply

db-check:
	cd backend && uv run --locked python -m app.db check
