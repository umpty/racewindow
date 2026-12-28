ROUNDS ?= 10

.PHONY: prove bench

prove:
	uv run python -m tests.prove --rounds $(ROUNDS) $(if $(GROUP),--group $(GROUP))

bench:
	uv run python -m tests.bench

.PHONY: frameworks

frameworks:
	uv run python -m tests.frameworks

.PHONY: readme

readme:
	uv run python -m tests.github_view
