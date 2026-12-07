# --- Makefile for telegram-user-mcp ---
# Usage: make [target]   (make help lists everything)

# Recipes avoid relying on .ONESHELL: macOS ships GNU Make 3.81, which ignores it.
SHELL := bash
.ONESHELL:
.SHELLFLAGS := -eu -o pipefail -c
.DELETE_ON_ERROR:
MAKEFLAGS += --warn-undefined-variables
MAKEFLAGS += --no-builtin-rules

# --- Project ---
PYTHON      ?= python3
VENV        ?= venv
PY          := $(abspath $(VENV))/bin/python
TOKEN_FILE  ?= private/mcp-token
TG_MCP_HOST ?= 127.0.0.1
TG_MCP_PORT ?= 12020
PY_SOURCES  := tg_mcp.py tg_mcp_http.py tg_triggers.py client tests

# --- Git ---
VERSION ?= $(shell git describe --tags --always --dirty 2>/dev/null || echo "dev")
COMMIT  ?= $(shell git rev-parse --short HEAD 2>/dev/null || echo "unknown")

# ============================================================================
.DEFAULT_GOAL := help

##@ Setup

.PHONY: install
install: ## Create the venv and install pinned dependencies
	$(PYTHON) -m venv $(VENV)
	$(PY) -m pip install -r requirements.txt

.PHONY: token
token: ## Create the HTTP bearer token file if it does not exist (never printed)
	install -d -m 700 $(dir $(TOKEN_FILE))
	if [ -f "$(TOKEN_FILE)" ]; then \
		echo "$(TOKEN_FILE) already exists, left unchanged"; \
	else \
		(umask 077; openssl rand -hex 32 > "$(TOKEN_FILE)") && echo "Created $(TOKEN_FILE)"; \
	fi

##@ Account

.PHONY: login
login: ## Log in to Telegram interactively (run in your own terminal)
	$(PY) client/tg.py login

.PHONY: status
status: ## Show whether the account is logged in
	$(PY) client/tg.py status

##@ Run

.PHONY: run
run: ## Start the HTTP MCP server on TG_MCP_HOST:TG_MCP_PORT (needs make token)
	@if [ ! -f "$(TOKEN_FILE)" ]; then echo "No $(TOKEN_FILE): run 'make token' first" >&2; exit 1; fi
	TG_MCP_TOKEN_FILE="$(TOKEN_FILE)" TG_MCP_HOST="$(TG_MCP_HOST)" TG_MCP_PORT="$(TG_MCP_PORT)" $(PY) tg_mcp_http.py

.PHONY: health
health: ## Check a running HTTP server
	curl -fsS "http://$(TG_MCP_HOST):$(TG_MCP_PORT)/health" && echo

##@ Testing

.PHONY: test
test: test-server test-client ## Run all unit tests (server and client)

.PHONY: test-server
test-server: ## Run server and HTTP tests
	$(PY) -m unittest discover -s tests -v

.PHONY: test-client
test-client: ## Run client tests
	cd client && $(PY) -m unittest discover -s tests -v

##@ Code Quality

.PHONY: lint
lint: ## Syntax-check all Python sources (no linter is configured)
	$(PY) -m compileall -q $(PY_SOURCES)

##@ CI

.PHONY: ci
ci: lint test ## Run the same checks as GitHub Actions, plus the syntax check

##@ Cleanup

.PHONY: clean
clean: ## Remove Python caches (keeps venv, accounts, outbox)
	find . -path ./$(VENV) -prune -o -path ./.venv -prune -o -type d -name __pycache__ -print \
		| xargs rm -rf

##@ Help

.PHONY: version
version: ## Show the git version and commit
	echo "$(VERSION) ($(COMMIT))"

.PHONY: help
help: ## Show this help
	@awk 'BEGIN {FS = ":.*##"; printf "Usage:\n  make \033[36m<target>\033[0m\n"} \
		/^[a-zA-Z_-]+:.*?## / {printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2} \
		/^##@/ {printf "\n\033[1m%s\033[0m\n", substr($$0, 5)}' $(MAKEFILE_LIST)
