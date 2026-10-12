.PHONY: help start stop restart health purge logs ps clean build pull

# Default target
help:
	@echo "🚀 AI Workflow Builder - Available Commands"
	@echo "============================================"
	@echo ""
	@echo "  make start        - Start all services"
	@echo "  make stop         - Stop all services"
	@echo "  make restart      - Restart all services"
	@echo "  make health       - Check service health"
	@echo "  make logs         - View logs from all services"
	@echo "  make logs SERVICE=<name> - View logs from specific service"
	@echo "  make purge        - ⚠️  Remove all data and volumes"
	@echo ""

start:
	@./scripts/start.sh

stop:
	@./scripts/stop.sh

restart: stop start

health:
	@./scripts/health-check.sh

purge:
	@./scripts/purge.sh

logs:
ifdef SERVICE
	@docker compose logs -f $(SERVICE)
else
	@docker compose logs -f
endif
