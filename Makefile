# Developer and CI entry points. The python-quality workflow runs these same
# targets, so `make lint typecheck coverage` locally matches the PR check;
# `make check` runs those and the shell tests in one go, and `make help` lists
# every target.
# Source folders that do not exist yet are skipped, so every target works from
# the first PR on. Unit-scoped commands are in each unit's unit-test-instructions.md.

PYTHON_SOURCES := $(wildcard agents tools/ci tools/claude-hooks tools/lab tools/build tools/deploy tools/skeleton tools/spikes)
PYTHON_LINT_PATHS := $(PYTHON_SOURCES) $(wildcard tests)

SHELL_SCRIPTS := $(shell git ls-files '*.sh')

.PHONY: help check lint fmt typecheck test test-u1 test-u2 test-u3 coverage shell-test shellcheck package

# List the targets.
help:
	@echo "make check       everything a pull request is checked on locally: lint, typecheck, coverage, shell-test"
	@echo "make lint        Ruff lint and format check"
	@echo "make fmt         apply Ruff's formatting and safe fixes"
	@echo "make typecheck   mypy in strict mode"
	@echo "make test        every test, without the coverage report"
	@echo "make test-u2     u2's tests only: the guard, its hook process and its benchmark"
	@echo "make test-u3     u3's tests only: the lab's settings, the stop job and the lab tool"
	@echo "make coverage    every test, held to the 80% line coverage floor"
	@echo "make shell-test  the pin check's own tests"
	@echo "make shellcheck  ShellCheck over every tracked shell script (needs shellcheck on PATH)"
	@echo "make package     the function apps' packages and the images' build contexts"

# What CI checks, minus what needs the runner's tools (ShellCheck, kustomize, helm, terraform).
check: lint typecheck coverage shell-test

# Ruff lint and format check (REQ-150.1).
lint:
	uv run ruff check $(PYTHON_LINT_PATHS)
	uv run ruff format --check $(PYTHON_LINT_PATHS)

# Apply Ruff's formatting and its safe fixes.
fmt:
	uv run ruff format $(PYTHON_LINT_PATHS)
	uv run ruff check --fix $(PYTHON_LINT_PATHS)

# mypy in strict mode with the Pydantic plugin (REQ-150.1).
typecheck:
	uv run mypy $(PYTHON_SOURCES)

# Every test, quickly, with no coverage report.
test:
	uv run pytest -q

# u1's tests only.
test-u1:
	uv run pytest tests/u1 -q

# u2's tests only: the guard's rules, its hook process and its timing benchmark.
test-u2:
	uv run pytest tests/u2 -q

# u3's tests only: the lab's settings, the stop job and the lab tool.
test-u3:
	uv run pytest tests/u3 -q

# Every test, held to the 80% line coverage floor set in pyproject.toml (REQ-150.1).
coverage:
	uv run pytest --cov --cov-report=term-missing

# The pin check's own shell tests. The guard's tests, the retired shell guard's
# cases among them, are in tests/u2 and run with the others.
shell-test:
	bash tools/ci/test-check-pins.sh

# ShellCheck over every tracked shell script, as the platform-render workflow runs it.
shellcheck:
	shellcheck $(SHELL_SCRIPTS)

# Reproducible function app packages and image build contexts, each with a SHA-256
# manifest (plan Steps 28 and 33).
package:
	@if [ -f tools/build/package.py ]; then \
		uv run python tools/build/package.py; \
	else \
		echo "package: tools/build/package.py is not here; nothing to build."; \
	fi
