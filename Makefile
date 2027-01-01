MDLINT ?= markdownlint-cli2
BUN ?= bun
# Resolve the directory of the selected Bun so a nested `bun test` script
# runs the same version, even when another Bun is earlier on the inherited PATH.
BUN_DIR = $(dir $(shell PATH="$(PATH)" command -v $(BUN) 2>/dev/null || printf '%s' '$(BUN)'))
BUN_RUN = PATH="$(BUN_DIR):$$PATH" $(BUN) run
NIXIE ?= nixie
MDTABLEFIX ?= mdtablefix
MDTABLEFIX_VERSION ?= 0.6.1
MDTABLEFIX_SELECT = --git --include-untracked
MDTABLEFIX_RULES = --wrap --renumber --breaks --ellipsis --fences
ACTIONLINT ?= actionlint
ACTION_VALIDATOR ?= action-validator
export PATH := $(HOME)/.local/bin:$(HOME)/.bun/bin:$(PATH)
UV ?= $(shell command -v uv 2>/dev/null || printf '%s/.local/bin/uv' "$$HOME")
# Every uv call but the spelling builder's goes through the vendored helper,
# which cleans the environment, uses the global uv cache, runs offline first and
# goes online at most once. The builder runs directly at its release tag,
# because the spelling baseline requires that form and the helper accepts only
# a full commit. See
# https://github.com/leynos/shared-actions/tree/main/uv_gate for the contract.
# `scripts/uv_gate.py` is the shared-actions helper, vendored byte for byte, so
# update it by copying the canonical file, never by editing it here. The helper
# finds uv on PATH (outside ~/.lody, which it removes), so there is no UV
# override: put the uv you want first. It needs python3 3.9 or newer. A uv
# that reports only `Git operation failed` for a Git source missing from the
# cache is not retried online: warm the cache once with `uv tool run`.
UV_GATE ?= python3 scripts/uv_gate.py
USER_CARGO := $(HOME)/.cargo/bin/cargo
USER_WHITAKER := $(HOME)/.local/bin/whitaker
USER_BIN_PATH := $(HOME)/.cargo/bin:$(HOME)/.local/bin:$(HOME)/.bun/bin
TOOLS = $(MDTABLEFIX) $(MDLINT) $(ACTIONLINT) $(ACTION_VALIDATOR)
VENV_TOOLS = pytest
UV_ENV = PYO3_USE_ABI3_FORWARD_COMPATIBILITY=1
TYPOS_CONFIG_BUILDER_VERSION ?= v0.1.5
TYPOS_CONFIG_BUILDER = env $(UV_ENV) $(UV) tool run --python 3.14 --from \
	"git+https://github.com/leynos/typos-config-builder.git@$(TYPOS_CONFIG_BUILDER_VERSION)" \
	typos-config-builder
BUILD_VERSION ?= 1.6.1
WITH_ACT ?= 0
ACT_TEST_ENV = $(if $(filter 1 true yes on,$(WITH_ACT)),RUN_ACT_VALIDATION=1,)
PYTEST_XDIST_WORKERS ?= auto
# Discover tracked and new Python sources, including hidden action directories.
PYTHON_TARGETS_FROM_GIT := $(if $(filter undefined,$(origin PYTHON_TARGETS)),1,0)
PYTHON_TARGETS ?=
RUFF_VERSION ?= 0.16.8
TY_VERSION ?= 0.0.56
HECATE_REF ?= 89588cd216d030c1464a32e5e04c3de35dfddace
HECATE_SPEC = git+https://github.com/leynos/hecate.git@$(HECATE_REF)
LINT_PYTHON ?= 3.14
RUFF = $(UV_ENV) $(UV_GATE) tool --python $(LINT_PYTHON) --from 'ruff==$(RUFF_VERSION)' -- ruff
TY = $(UV_ENV) $(UV_GATE) tool --python $(LINT_PYTHON) --from 'ty==$(TY_VERSION)' -- ty
# The helper accepts only a full commit; this is the v0.4.0 tag.
DF12_PYTHON_LINTS_REF ?= 1d6c3bba594651823c9ba8e8b40265cae59a1c52
DF12_PYTHON_LINTS = git+https://github.com/leynos/df12-python-lints.git@$(DF12_PYTHON_LINTS_REF)
DF12_PYLINT_MESSAGES = R9101,C9102,R9103,R9104,C9105,C9106,C9107,R9108,R9109,R9110,R9111,R9112,C9112
DF12_PYLINT = $(UV_ENV) $(UV_GATE) tool --python $(LINT_PYTHON) --from 'pylint==$(PYLINT_VERSION)' --with '$(DF12_PYTHON_LINTS)' -- pylint --disable=all --load-plugins=df12_python_lints --enable=syntax-error,$(DF12_PYLINT_MESSAGES)
AMBRLEAKS = $(UV_ENV) $(UV_GATE) tool --python $(LINT_PYTHON) --from '$(DF12_PYTHON_LINTS)' -- ambrleaks
SKYLOS = $(UV_ENV) $(UV_GATE) tool --python $(LINT_PYTHON) --from 'df12-python-lints[skylos] @ $(DF12_PYTHON_LINTS)' -- df12-skylos
DUPLICATION_GATE = $(UV_ENV) $(UV_GATE) tool --python $(LINT_PYTHON) --from '$(DF12_PYTHON_LINTS)' -- df12-duplication
# Pylint runs on CPython at the project baseline: no managed PyPy parses
# Python 3.14 syntax.
PYLINT_PYTHON ?= cpython@3.14
PYLINT_VERSION ?= 4.0.9
PYLINT_TARGETS ?= $(PYTHON_TARGETS)
PYLINT = $(UV_ENV) $(UV_GATE) tool --managed-python --python $(PYLINT_PYTHON) --from 'pylint==$(PYLINT_VERSION)' -- pylint


.PHONY: help all audit clean build build-web dist build-release test-dist lint lint-python architecture fmt check-fmt \
        check-python-sources install-js fmt-js check-fmt-js lint-js typecheck-js test-js audit-js \
        markdownlint nixie spelling test typecheck dead-code duplication install-nose lint-actions validate $(TOOLS) $(VENV_TOOLS)

.DEFAULT_GOAL := all
# Shared build caches require sequential gates even when make receives -j.
.NOTPARALLEL:

all: check-python-sources build build-web check-fmt lint typecheck test
	+$(MAKE) spelling

build: ## Build virtual-env and install deps
	$(UV_ENV) $(UV_GATE) prepare --group dev

check-bun: ## Require a Bun override named bun for nested package scripts
	@case "$(notdir $(BUN))" in bun) ;; *) \
	  printf "Error: BUN must name a 'bun' executable so nested scripts resolve it; got '%s'\n" \
	    '$(BUN)' >&2; exit 1 ;; esac

install-js: check-bun ## Install the locked TypeScript tooling with Bun 1.4.x
	$(call ensure_tool,$(BUN))
	@case "$$($(BUN) --version)" in 1.4.*) ;; *) \
	  printf 'Error: Bun 1.4.x is required\n' >&2; exit 1 ;; esac
	$(BUN) install --frozen-lockfile

fmt-js: install-js ## Format JavaScript, TypeScript, CSS, and JSON with Biome
	$(BUN_RUN) fmt

check-fmt-js: install-js ## Check Biome formatting without linting
	$(BUN_RUN) check:fmt

lint-js: install-js ## Run Biome and type-aware Oxlint with df12 rules
	$(BUN_RUN) lint

typecheck-js: install-js ## Check TypeScript without emitting files
	$(BUN_RUN) check:types

test-js: install-js ## Run JavaScript and TypeScript tests with Bun
	$(BUN_RUN) test

audit-js: install-js ## Audit the locked JavaScript dependencies
	$(BUN_RUN) audit

build-web: install-js ## Build the Tailwind styles and Bun browser bundle
	$(BUN_RUN) build

BUILD_RELEASE = $(UV_ENV) $(UV_GATE) tool --python $(LINT_PYTHON) \
	--from 'build==$(BUILD_VERSION)' -- python -m build

dist: build-web ## Build the sdist and wheel from the prepared frontend
	rm -rf dist
	$(BUILD_RELEASE) --outdir dist

build-release: dist ## Inspect the built sdist and wheel
	$(UV_ENV) $(UV_GATE) run -- python -m scripts.release_dist_inspect dist

test-dist: build $(VENV_TOOLS) dist ## Verify the built distributions install
	$(UV_ENV) ISHIBAN_DIST_DIR="$(CURDIR)/dist" $(UV_GATE) run -- pytest -m distribution -v

clean: ## Remove build artefacts
	rm -rf build dist ishiban/web *.egg-info \
	  .mypy_cache .pytest_cache .coverage coverage.* \
	  lcov.info htmlcov .venv .uv-cache .uv-tools node_modules \
	  .typos-oxendict-base.json .typos-oxendict-base.toml
	find . -type d -name '__pycache__' -print0 | xargs -0 -r rm -rf

define ensure_tool
	@command -v $(1) >/dev/null 2>&1 || { \
	  printf "Error: '%s' is required, but not installed\n" "$(1)" >&2; \
	  exit 1; \
	}
endef

define ensure_tool_venv
	@$(UV_ENV) $(UV_GATE) run -- which $(1) >/dev/null 2>&1 || { \
	  printf "Error: '%s' is required in the virtualenv, but is not installed\n" "$(1)" >&2; \
	  exit 1; \
	}
endef

ifneq ($(strip $(TOOLS)),)
$(TOOLS): ## Verify required CLI tools
	$(call ensure_tool,$@)
endif


ifneq ($(strip $(VENV_TOOLS)),)
.PHONY: $(VENV_TOOLS)
$(VENV_TOOLS): build ## Verify required CLI tools in venv
	$(call ensure_tool_venv,$@)
endif


ifeq ($(PYTHON_TARGETS_FROM_GIT),1)
# Recipe expansion runs once, after prerequisites; check this capture's status
# before consumers expand their shared, simply expanded source list. The
# vendored uv helper is excluded: it is canonical, so ruff and pylint must not
# reformat or rewrite it.
check-python-sources:
	$(eval PYTHON_TARGETS := $(filter-out scripts/uv_gate.py,$(shell git ls-files --cached --others --exclude-standard '*.py' '*.pyi')))
	$(if $(filter 0,$(.SHELLSTATUS)),,$(error Error: git ls-files failed while discovering Python sources for PYTHON_TARGETS))
	@:
else
check-python-sources:
	@:
endif

fmt: check-python-sources build $(MDTABLEFIX) fmt-js ## Format sources
	$(RUFF) format $(PYTHON_TARGETS)
	$(RUFF) check --select I --fix $(PYTHON_TARGETS)

	$(MDTABLEFIX) --in-place $(MDTABLEFIX_SELECT) $(MDTABLEFIX_RULES)

check-fmt: check-python-sources build $(MDTABLEFIX) check-fmt-js ## Verify formatting
	$(RUFF) format --check $(PYTHON_TARGETS)

	@test "$$($(MDTABLEFIX) --version)" = "mdtablefix $(MDTABLEFIX_VERSION)" || { \
	  printf 'Error: mdtablefix %s is required\n' '$(MDTABLEFIX_VERSION)' >&2; exit 1; \
	}
	$(MDTABLEFIX) --check $(MDTABLEFIX_SELECT) $(MDTABLEFIX_RULES)

lint: lint-python architecture dead-code duplication lint-actions lint-js yamllint ## Run linters

architecture: build ## Check Python dependency boundaries and exercise the policy
	$(UV_ENV) $(UV_GATE) tool --python $(LINT_PYTHON) --from '$(HECATE_SPEC)' -- \
		hecate check --config architecture.toml
	$(UV_ENV) ISHIBAN_TEST_HECATE=1 $(UV_GATE) run --with '$(HECATE_SPEC)' -- \
		python -m pytest -q tests/test_architecture_gate.py tests/test_policy_imports.py

lint-python: check-python-sources build ## Run Python linters
	$(RUFF) check $(PYTHON_TARGETS)
	$(UV_ENV) $(UV_GATE) run -- interrogate --fail-under 100 $(PYTHON_TARGETS)
	$(PYLINT) $(PYLINT_TARGETS)
	$(DF12_PYLINT) $(PYTHON_TARGETS)
	$(AMBRLEAKS) tests


typecheck: check-python-sources build typecheck-js ## Run typechecking
	$(TY) --version
	$(TY) check $(PYTHON_TARGETS)

audit: build audit-js ## Audit dependencies for known vulnerabilities
	$(UV_ENV) $(UV_GATE) run -- pip-audit


markdownlint: $(MDLINT) ## Lint Markdown files and spelling
	env -u NO_COLOR $(MDLINT) '**/*.md'
	+$(MAKE) spelling

spelling: ## Enforce en-GB-oxendict spelling
	$(TYPOS_CONFIG_BUILDER) gate --repository . --scope all

nixie: ## Validate Mermaid diagrams
	$(call ensure_tool,$(NIXIE))
	$(NIXIE) --no-sandbox

test: build $(VENV_TOOLS) test-js ## Run tests
	$(UV_ENV) PATH="$(BUN_DIR):$$PATH" $(ACT_TEST_ENV) $(UV_GATE) run -- pytest -v -n $(PYTEST_XDIST_WORKERS)


validate: ## Validate the Makefile
	mbake validate Makefile

dead-code: ## Run the shared strict Skylos gate
	$(SKYLOS) check --repository .
	$(UV_ENV) $(UV_GATE) tool --python $(LINT_PYTHON) --from 'vulture==2.16' -- vulture tests

install-nose: ## Install the pinned detector with the shared verified installer
	$(DUPLICATION_GATE) install --repository .

duplication: install-nose ## Check every duplication family with the shared gate
	$(DUPLICATION_GATE) check --repository .

# actionlint 1.7.12 predates GitHub's `concurrency.queue`. Remove this
# single-diagnostic ignore when https://github.com/rhysd/actionlint/pull/654
# ships.
lint-actions: build $(ACTIONLINT) $(ACTION_VALIDATOR) ## Validate workflows and local actions
	$(call ensure_tool,shellcheck)
	$(ACTIONLINT) -ignore 'unexpected key "queue" for "concurrency" section'
	@set -eu; tmpdir=$$(mktemp -d /tmp/template-actions-XXXXXX); \
	workflow="$$tmpdir/workflow.yml"; actions="$$tmpdir/actions"; \
	trap 'rm -rf "$$tmpdir"' EXIT; \
	find .github/actions -type f \( -name action.yml -o -name action.yaml \) -print > "$$actions"; \
	while IFS= read -r action; do \
	  $(ACTION_VALIDATOR) "$$action"; \
	  $(UV_ENV) $(UV_GATE) run -- python scripts/action_workflow.py "$$action" > "$$workflow"; \
	  if [ -s "$$workflow" ]; then \
	    $(ACTIONLINT) -stdin-filename "$$action" - < "$$workflow"; \
	  fi; \
	done < "$$actions"

help: ## Show available targets
	@grep -E '^[a-zA-Z_-]+:.*?##' $(MAKEFILE_LIST) | \
	awk 'BEGIN {FS=":.*##"; printf "Available targets:\n"} {gsub(/^[[:space:]]+/, "", $$2); printf "  %-20s %s\n", $$1, $$2}'

YAMLLINT := $(UV_GATE) tool --from 'yamllint==1.38.0' -- yamllint

# yamllint reads `.yamllint.yml`, which extends `.yamllint-estate.yml`, and
# resolves that path against the working directory, so it runs from the root.
.PHONY: yamllint
yamllint: ## Lint every tracked YAML file strictly
	git ls-files --cached -- '*.yml' '*.yaml' >/dev/null
	git ls-files -z '*.yml' '*.yaml' | $(UV_ENV) xargs -0 -r $(YAMLLINT) --strict --
