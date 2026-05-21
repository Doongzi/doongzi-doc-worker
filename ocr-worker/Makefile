.PHONY: up down logs ps

ENV ?= local

up:
	@../scripts/env-guard.sh ocr $(ENV)
	ENV_FILE=.env.$(ENV) docker compose -p ocr-$(ENV) -f docker-compose.yml up -d --build

down:
	ENV_FILE=.env.$(ENV) docker compose -p ocr-$(ENV) -f docker-compose.yml down

logs:
	ENV_FILE=.env.$(ENV) docker compose -p ocr-$(ENV) -f docker-compose.yml logs -f

ps:
	ENV_FILE=.env.$(ENV) docker compose -p ocr-$(ENV) -f docker-compose.yml ps
