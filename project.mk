ROUNDS ?= 10

.PHONY: prove bench

prove:
	uv run python -m tests.prove --rounds $(ROUNDS)

bench:
	uv run python -m tests.bench
