.PHONY: up down logs

ENV ?= local

up:
	@../scripts/env-guard.sh ledger $(ENV)
	ENV_FILE=.env.$(ENV) docker compose -p ledger-$(ENV) -f docker-compose.yml up -d --build

down:
	ENV_FILE=.env.$(ENV) docker compose -p ledger-$(ENV) -f docker-compose.yml down

logs:
	ENV_FILE=.env.$(ENV) docker compose -p ledger-$(ENV) -f docker-compose.yml logs -f
