.PHONY: up down test-ci test-ui test-infra test-docker baf-smoke baf bench-mount bench-sandbox report-cp3
up:
	docker compose up --build -d --wait
down:
	docker compose down -v --remove-orphans
test-ci:
	uv run --offline --locked pytest -m "not docker"
	$(MAKE) test-docker
	$(MAKE) baf-smoke
test-ui:
	uv run pytest tests/ui
test-infra:
	uv run pytest tests/infra -m "not docker"
test-docker:
	uv run --offline --locked pytest -m docker
baf-smoke:
	uv run --offline --locked rah-baf --tasks smoke --concurrency 3 --replay --output results/replay-smoke.jsonl
baf:
	uv run rah-baf --tasks all --repeat 3 --output results/baf.jsonl
bench-mount:
	uv run rah-bench-mount
bench-sandbox:
	uv run rah-bench-sandbox

report-cp3:
	uv run --locked python -X utf8 -m rah.baf_report --cp3 $(wildcard results/cp3-baseline-v41.jsonl results/cp3-structured-v41.jsonl results/cp3-langgraph-v41.jsonl results/cp3-best-own-v4.jsonl)
