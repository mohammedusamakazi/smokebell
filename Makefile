# Every command a contributor or CI needs.
PY_DIRS = smokebell testbed own examples tests demo/facts.py

.PHONY: help install lint typecheck test rules check docs freeze results healthy

help:       ## List the commands
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-10s %s\n", $$1, $$2}'
install:    ## Install the pinned dependencies
	pip install -r requirements-dev.txt
lint:       ## Ruff
	ruff check $(PY_DIRS) && ruff format --check $(PY_DIRS)
typecheck:  ## mypy
	mypy
test:       ## Unit tests
	pytest --cov=smokebell --cov-report=term-missing
rules:      ## Test the starter alerts (needs promtool)
	promtool test rules rules/starter_test.yaml
check:      ## Validate the catalogue, its lock file and its generated page
	python -m smokebell check
docs:       ## Rewrite docs/catalogue.md from the catalogue
	python -m smokebell docs
results:    ## Rewrite docs/results.md from results/
	python -m smokebell results
healthy:    ## Rewrite signals/healthy.json from the recorded healthy days
	python -m smokebell healthy
freeze:     ## Record a deliberate catalogue change (explain it in the commit)
	python -m smokebell freeze
