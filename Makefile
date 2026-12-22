PYTHON ?= python3

.PHONY: install test
install:
	$(PYTHON) -m pip install .
test:
	PYTHONPATH=src $(PYTHON) -m unittest discover -s tests -v
	$(PYTHON) -B integrations/claude-code/test_stop.py
