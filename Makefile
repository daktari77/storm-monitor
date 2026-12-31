.PHONY: check lint test test-js

# Lint e test in parallelo; il target fallisce se uno di loro fallisce.
check:
	$(MAKE) -j3 --no-print-directory lint test test-js

lint:
	.venv/bin/ruff check .

test:
	.venv/bin/pytest -n auto -q

test-js:
	node --test tests/*.mjs
