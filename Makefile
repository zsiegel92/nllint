.DEFAULT_GOAL := help

ENV_FILE ?= .env
API_PORT ?= 8080
WEB_PORT ?= 5175
API_HOST ?= 127.0.0.1
BACKEND_URL ?= http://127.0.0.1:$(API_PORT)
MODAL ?= uv run --locked modal
ARGS ?=
OFFLINE_EVAL_SPLIT ?= development
OFFLINE_EVAL_NAME ?= local
OFFLINE_EVAL_OUTPUT ?= evals/results/$(OFFLINE_EVAL_NAME)-$(OFFLINE_EVAL_SPLIT).json
WEB_DEPS := gateway/web/node_modules/.nllint-installed
IDE_DEPS := ide-extension/node_modules/.nllint-installed

GATEWAY_PYTHON = uv run --locked --directory gateway
GATEWAY_RUN = $(GATEWAY_PYTHON) --env-file "$(abspath $(ENV_FILE))"
UVICORN = $(GATEWAY_RUN) uvicorn nllint_gateway.main:app --host $(API_HOST) --port $(API_PORT)
VITE = pnpm --dir gateway/web run dev -- --host 127.0.0.1 --port $(WEB_PORT) --strictPort

.PHONY: web-icons help dev api-dev web-dev serve web-install web-build modal-serve deploy worker
.PHONY: db-migrate db-migrate-remote db-check daemon-start daemon-stop daemon-restart cli-build cli-release cli-install cli-run cli-watch ide-package ide-install skill-install check test
.PHONY: format format-check lint lint-python lint-typescript nllint offline-eval

help: ## List commands and their configurable arguments
	@awk 'BEGIN { FS = ":.*## " } /^##@ / { print "\n" substr($$0, 5) } /^[a-z][a-z-]*:.*## / { printf "  %-16s %s\n", $$1, $$2 }' $(MAKEFILE_LIST)
	@printf '\n  ENV_FILE=%s  API_HOST=%s  API_PORT=%s  WEB_PORT=%s\n  BACKEND_URL=%s\n  ARGS="..." passes arguments to nllint, cli-run, cli-watch, or offline-eval.\n' "$(ENV_FILE)" "$(API_HOST)" "$(API_PORT)" "$(WEB_PORT)" "$(BACKEND_URL)"

##@ Local servers
dev: web-install $(ICON_OUT) ## Run local gateway and Vite together with reload
	+bash tools/dev.sh

api-dev: ## Run local gateway with reload for a separate Vite server
	NLLINT_DEV_UI_URL=http://localhost:$(WEB_PORT) $(UVICORN) --reload

web-dev: web-install ## Run Vite against BACKEND_URL (local, Modal serve, or deployed)
	$(MAKE) --no-print-directory vite

.PHONY: vite
vite:
	NLLINT_VITE_BACKEND_URL="$(BACKEND_URL)" $(VITE)

serve: web-build ## Serve built frontend assets and the gateway locally on API_PORT
	$(UVICORN)

ICON_SRC := assets/what-the-smell.png
ICON_OUT := gateway/web/src/assets/what-the-smell.png gateway/web/public/favicon.ico

web-icons: ## Regenerate web icons from assets/what-the-smell.png (requires ImageMagick)
	@touch $(ICON_SRC)
	@$(MAKE) --no-print-directory $(ICON_OUT)

gateway/web/src/assets/what-the-smell.png: $(ICON_SRC)
	magick $< -resize x256 $@

gateway/web/public/favicon.ico: $(ICON_SRC)
	magick $< -background none -gravity center -extent "%[fx:max(w,h)]x%[fx:max(w,h)]" -define icon:auto-resize=64,48,32,16 $@

web-install: $(WEB_DEPS) ## Install frontend dependencies from the lockfile

$(WEB_DEPS): gateway/web/package.json gateway/web/pnpm-lock.yaml
	pnpm --dir gateway/web install --frozen-lockfile
	@touch $@

web-build: web-install $(ICON_OUT) ## Build the Vite frontend
	pnpm --dir gateway/web run build

##@ Modal
modal-serve: web-build ## Run a temporary Modal gateway with built frontend assets
	cd gateway && $(MODAL) serve modal_app.py

deploy: web-build ## Deploy the gateway and built frontend assets to Modal
	cd gateway && $(MODAL) deploy modal_app.py

##@ Postgres and workers
worker: ## Run a standalone local queue worker
	$(GATEWAY_RUN) python -m nllint_gateway.worker_main

db-migrate: ## Apply the schema using DATABASE_MIGRATION_URL
	$(GATEWAY_RUN) python -m nllint_gateway.database_command migrate

db-migrate-remote: ## Apply the schema using REMOTE_DATABASE_URL
	$(GATEWAY_RUN) sh -ec 'DATABASE_MIGRATION_URL="$${REMOTE_DATABASE_URL:?Set REMOTE_DATABASE_URL to the direct remote migration role DSN}" exec python -m nllint_gateway.database_command migrate'

db-check: ## Verify DATABASE_URL and the restricted runtime role
	$(GATEWAY_RUN) python -m nllint_gateway.database_command check

##@ Rust CLI and daemon
daemon-start: ## Build CLI and start the detached local lint gateway
	NLLINT_ENV_FILE="$(abspath $(ENV_FILE))" NLLINT_HOST=$(API_HOST) NLLINT_PORT=$(API_PORT) cargo run --locked -q -p nllint -- gateway start -d

daemon-stop: ## Stop the detached local lint gateway
	cargo run --locked -q -p nllint -- gateway stop

daemon-restart: ## Restart the detached local lint gateway
	$(MAKE) --no-print-directory daemon-stop
	$(MAKE) --no-print-directory daemon-start

cli-build: ## Compile the Rust CLI in debug mode
	cargo build --locked -p nllint

cli-release: ## Compile the optimized Rust CLI into target/release
	cargo build --locked --release -p nllint

cli-install: ## Install the optimized CLI and schemas on your PATH
	./install-to-path.sh

cli-run: ## Run the CLI with ARGS
	cargo run --locked -q -p nllint -- $(ARGS)

cli-watch: ## Run the CLI watcher with ARGS
	cargo run --locked -q -p nllint -- watch $(ARGS)

##@ Integrations and checks
$(IDE_DEPS): ide-extension/package.json ide-extension/pnpm-lock.yaml ide-extension/pnpm-workspace.yaml
	pnpm --dir ide-extension install --frozen-lockfile
	@touch $@

ide-package: $(IDE_DEPS) ## Build the VS Code extension package
	pnpm --dir ide-extension package

ide-install: ## Build and reinstall the VS Code extension
	./ide-extension/install.sh

skill-install: ## Install the NLLint agent skill
	./install-skill.sh

format: web-install ## Format Python and web files
	uvx ruff format gateway tools
	pnpm --dir gateway/web run format

format-check: web-install ## Check Python and web formatting
	uvx ruff format --check gateway tools
	pnpm --dir gateway/web run format:check

lint: lint-python lint-typescript ## Run Python and TypeScript static checks

lint-python: ## Run Python checks on the gateway, tests, tools, and evals
	uvx ruff check gateway tools
	$(GATEWAY_PYTHON) pyright --project pyproject.toml
	$(GATEWAY_PYTHON) pyright --project ../evals

lint-typescript: web-install $(IDE_DEPS) ## Type-check and lint the web app and extension
	pnpm --dir gateway/web run typecheck
	pnpm --dir gateway/web run lint
	pnpm --dir ide-extension run typecheck
	pnpm --dir ide-extension run lint

nllint: cli-run ## Run NLLint on this repo with optional ARGS

offline-eval: ## Replay frozen hosted reviewer fixtures (OFFLINE_EVAL_SPLIT, OFFLINE_EVAL_NAME)
	PYTHONPATH="$(CURDIR)" $(GATEWAY_RUN) python -m evals.hosted_reviewer \
		--split "$(OFFLINE_EVAL_SPLIT)" --name "$(OFFLINE_EVAL_NAME)" \
		--output "$(abspath $(OFFLINE_EVAL_OUTPUT))" $(ARGS)

check: lint ## Run Python, TypeScript, and Rust static checks
	cargo fmt --all --check
	cargo clippy --locked --workspace --all-targets -- -D warnings

test: $(IDE_DEPS) ## Run Rust, gateway, and extension tests
	cargo test --locked --workspace
	$(GATEWAY_PYTHON) python -m unittest discover -s tests
	pnpm --dir ide-extension check
