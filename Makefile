.PHONY: dev test eval db-apply

dev:
	docker compose up --build --watch

test:
	cd backend && UPTAKE_LLM_MODE=replay uv run --locked pytest
	cd frontend && npm run typecheck && npm run lint

eval:
	@echo "eval: not implemented yet"

db-apply:
	@echo "db-apply: not implemented yet"
