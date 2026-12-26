.PHONY: start

VENV := .venv

start: .env $(VENV)/.deps
	$(VENV)/bin/python bin/netra-demo.py
	$(VENV)/bin/pytest -q tests/

.env:
	cp .env.example .env

$(VENV)/.deps: requirements.txt
	[ -x $(VENV)/bin/python ] || python3 -m venv $(VENV)
	$(VENV)/bin/pip install --no-cache-dir -q -r requirements.txt
	touch $@
