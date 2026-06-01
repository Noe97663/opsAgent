# OpsAgent Makefile
# Targets: setup, lint, test, run, eval, demo

PY ?= python
PKG = opsagent domains tests

.PHONY: setup lint format test run eval demo ingest serve clean lint-test

setup:
	$(PY) -m pip install --upgrade pip
	$(PY) -m pip install -e ".[dev]"

lint:
	$(PY) -m ruff check $(PKG)
	$(PY) -m ruff format --check $(PKG)
	$(PY) -m mypy opsagent domains

format:
	$(PY) -m ruff format $(PKG)
	$(PY) -m ruff check --fix $(PKG)

test:
	$(PY) -m pytest

# Convenience target used by the consolidated verification phase (Section 8.2).
lint-test: lint test

ingest:
	$(PY) -m opsagent.cli ingest --domain finance_invoices --source sample_items

run:
	$(PY) -m opsagent.cli run --all --adapter mock

eval:
	$(PY) -m opsagent.cli eval --domain finance_invoices

metrics:
	$(PY) -m opsagent.cli metrics

serve:
	$(PY) -m uvicorn opsagent.api:app --reload --port 8000

demo:
	$(PY) scripts/generate_demo.py

clean:
	rm -f opsagent.db
	rm -rf .pytest_cache .mypy_cache .ruff_cache
