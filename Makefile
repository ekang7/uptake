.PHONY: dev test

dev:
	docker compose up --build backend frontend

test:
	cd backend && uv run --locked pytest
	npm --prefix frontend run lint
	npm --prefix frontend run typecheck
