# =============================================================================
# OpenClaw Python — Makefile
# =============================================================================
# A Makefile provides shortcuts for common commands.
# Instead of typing long commands, you type:
#   make dev        → Start development server
#   make test       → Run tests
#   make lint       → Check code quality
#   make install    → Install dependencies
#
# HOW MAKEFILES WORK:
# Each "target" (like "dev", "test") is a shortcut for the commands below it.
# The commands MUST be indented with a TAB character (not spaces!).
# =============================================================================

.PHONY: install dev test lint format clean doctor help

# Default target — runs when you just type `make`
help:
	@echo "🐾 OpenClaw Python — Available Commands:"
	@echo ""
	@echo "  make install    Install dependencies"
	@echo "  make dev        Start the gateway (development)"
	@echo "  make test       Run tests"
	@echo "  make lint       Check code quality"
	@echo "  make format     Auto-format code"
	@echo "  make doctor     Run diagnostics"
	@echo "  make clean      Remove build artifacts"
	@echo ""

# Install the package in development mode with all optional deps
install:
	uv pip install -e ".[all,dev]"

# Start the gateway server in verbose mode
dev:
	python -m openclaw gateway --verbose

# Run the test suite
test:
	pytest tests/ -v --tb=short

# Run tests with coverage report
test-cov:
	pytest tests/ -v --tb=short --cov=openclaw --cov-report=term-missing

# Check code quality (linting)
lint:
	ruff check openclaw/ tests/
	mypy openclaw/

# Auto-format code
format:
	ruff format openclaw/ tests/
	ruff check --fix openclaw/ tests/

# Run diagnostics
doctor:
	python -m openclaw doctor

# Show current config
config:
	python -m openclaw config show

# Initialize config
init:
	python -m openclaw config init

# Check status
status:
	python -m openclaw status

# Remove build artifacts
clean:
	rm -rf __pycache__ .pytest_cache .mypy_cache .ruff_cache
	rm -rf dist/ build/ *.egg-info
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
	find . -type f -name "*.pyc" -delete 2>/dev/null || true
