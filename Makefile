.PHONY: setup up down logs worker-logs demo test eval e2e web-dev web-test lint fmt migrate revision shell

setup: ## Create .env with a freshly generated JWT secret (no-op if .env exists)
	@test -f .env && echo ".env already exists" || ( \
		cp .env.example .env && \
		python3 -c "import pathlib, secrets; p = pathlib.Path('.env'); p.write_text(p.read_text().replace('CHANGE_ME', secrets.token_urlsafe(48)))" && \
		echo "Created .env with a new JWT secret" )

up: setup ## Build and start everything: app on http://localhost:3000, API docs on http://localhost:8000/docs
	docker compose up --build -d

down: ## Stop everything (add -v by hand to also delete the database volume)
	docker compose down

logs: ## Follow the API logs
	docker compose logs -f api

worker-logs: ## Follow the ingestion worker logs
	docker compose logs -f worker

demo: ## Create a demo organization with sample documents and print the sign-in details
	docker compose exec api python -m app.demo

test: ## Run the backend tests inside the API container
	docker compose exec api pytest

eval: ## Print the retrieval and answer quality report (add ARGS=--check to enforce thresholds)
	docker compose exec api python -m evals $(ARGS)

e2e: ## Run the browser tests against the running stack (needs Node 22; first: npx playwright install chromium)
	cd frontend && npm install && npm run e2e

web-dev: ## Run the web app with hot reload against the API on localhost:8000 (needs Node 22)
	cd frontend && npm install && npm run dev

web-test: ## Lint, type-check and unit-test the web app (needs Node 22)
	cd frontend && npm run lint && npm run typecheck && npm test

lint: ## Lint and check formatting
	docker compose exec api ruff check .
	docker compose exec api ruff format --check .

fmt: ## Auto-fix lint issues and format
	docker compose exec api ruff check --fix .
	docker compose exec api ruff format .

migrate: ## Apply migrations
	docker compose exec api alembic upgrade head

revision: ## Autogenerate a migration: make revision m="add documents table"
	docker compose exec api alembic revision --autogenerate -m "$(m)"

shell: ## psql into the database
	docker compose exec db psql -U knowledgeos -d knowledgeos
