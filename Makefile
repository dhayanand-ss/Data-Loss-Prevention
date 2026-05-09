.PHONY: up down test eval harness clean

help:
	@echo "Targets:"
	@echo "  build      Build all Docker images"
	@echo "  up         Start the full stack (docker compose up -d)"
	@echo "  down       Stop and remove containers"
	@echo "  logs       Tail orchestrator logs"
	@echo "  test       Run pytest suite"
	@echo "  eval       Run run_eval.py"
	@echo "  harness    Run run_harness.py interactively"
	@echo "  clean      Remove __pycache__ directories and outbox json"

build:
	docker compose build

up:
	docker compose up -d

down:
	docker compose down

logs:
	docker compose logs -f orchestrator

test:
	pytest tests/ -v

eval:
	python run_eval.py

harness:
	@read -p "Fixture name: " fixture; \
	python run_harness.py --fixture $$fixture

clean:
	docker-compose down -v
	rm -rf agent3_notifier/outbox/*.json
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	find . -type d -name ".pytest_cache" -prune -exec rm -rf {} +
