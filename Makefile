DEPLOY_ENV ?= /etc/python-mi-mqtt/deploy.env
WAIT_TIMEOUT ?= 270
COMPOSE = docker compose -f compose.yaml $(if $(strip $(DEPLOY_ENV)),--env-file "$(DEPLOY_ENV)")

.DEFAULT_GOAL := status
.PHONY: check pull run deploy reload status logs logs-broker stop build

check:
	$(COMPOSE) config -q
	@images=$$($(COMPOSE) config --images) || exit 1; \
	if printf '%s\n' "$$images" | grep -Evq '@sha256:[a-f0-9]{64}$$'; then \
		echo 'Pin each deployed image by its full sha256 digest.' >&2; exit 1; \
	fi

pull: check
	$(COMPOSE) pull

run: check
	$(COMPOSE) up -d --wait --wait-timeout $(WAIT_TIMEOUT)

deploy: pull
	$(COMPOSE) up -d --wait --wait-timeout $(WAIT_TIMEOUT)

reload: check
	$(COMPOSE) up -d --force-recreate --wait --wait-timeout $(WAIT_TIMEOUT)

status:
	$(COMPOSE) ps -a

logs:
	$(COMPOSE) logs --tail 100 -f publisher

logs-broker:
	$(COMPOSE) logs --tail 100 -f mosquitto

stop:
	$(COMPOSE) stop

build:
	docker build -t python-mi-mqtt:development .
