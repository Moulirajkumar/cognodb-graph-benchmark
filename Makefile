# One-command entry points. `make bench` is the full run.
VENV := .venv
PY   := $(VENV)/bin/python
export PYTHONPATH := src

.PHONY: help setup dataset doctor selftest run report bench clean

help:
	@grep -E '^[a-z-]+:.*?##' $(MAKEFILE_LIST) | sed 's/:.*##/\t/' | expand -t22

setup:  ## create the venv and install pinned dependencies
	python3 -m venv $(VENV)
	$(VENV)/bin/pip install --upgrade pip
	$(VENV)/bin/pip install -r requirements.txt

dataset:  ## download + canonicalise the dataset, print the manifest
	$(PY) -m gbench dataset

doctor:  ## show which platforms have credentials and are reachable
	-$(PY) -m gbench doctor   # nonzero exit when a platform is unreachable (useful in CI)

selftest:  ## verify the harness against the in-process engine (no credentials)
	$(PY) -m gbench selftest --iterations 30 --warmup 5 --repetitions 2 --mixed-duration 3

run:  ## load + benchmark every enabled platform
	$(PY) -m gbench run

report:  ## rebuild RESULTS.md and the charts from results/raw/
	$(PY) -m gbench report

bench: dataset run report  ## the full pipeline

clean:
	rm -rf results_selftest __pycache__ src/gbench/__pycache__ \
	       src/gbench/adapters/__pycache__
