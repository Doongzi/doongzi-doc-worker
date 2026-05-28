.PHONY: up down logs ps

ENV ?= local
PROJECT := ledger-$(ENV)

up:
	@../scripts/env-guard.sh ledger $(ENV)
	ENV_FILE=.env.$(ENV) docker compose -p $(PROJECT) -f docker-compose.yml up -d --build

down:
	ENV_FILE=.env.$(ENV) docker compose -p $(PROJECT) -f docker-compose.yml down

logs:
	ENV_FILE=.env.$(ENV) docker compose -p $(PROJECT) -f docker-compose.yml logs -f

ps:
	ENV_FILE=.env.$(ENV) docker compose -p $(PROJECT) -f docker-compose.yml ps
