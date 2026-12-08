SHELL := /bin/sh
PYTHON ?= python3
.DEFAULT_GOAL := help

.PHONY: help run preview test check smoke link clean

help:
	@printf 'SentinelCLI\n'
	@printf '  make run       open the interactive console\n'
	@printf '  make preview   render a static TUI preview\n'
	@printf '  make test      run the unit test suite\n'
	@printf '  make check     compile every module, then run tests\n'
	@printf '  make smoke     drive the real TUI through a pseudo-terminal\n'
	@printf '  make link      link sentinelcli into ~/.local/bin\n'
	@printf '  make clean     remove generated caches and builds\n'

run:
	./bin/sentinelcli

preview:
	./bin/sentinelcli preview --demo --width 100 --height 30

test:
	$(PYTHON) -m unittest discover -s tests -t . -v

check:
	$(PYTHON) -m compileall -q sentinelcli tests
	$(PYTHON) -m unittest discover -s tests -t . -v

smoke:
	$(PYTHON) tests/pty_smoke.py

link:
	mkdir -p "$(HOME)/.local/bin"
	ln -sf "$(CURDIR)/bin/sentinelcli" "$(HOME)/.local/bin/sentinelcli"
	@printf 'linked sentinelcli into %s/.local/bin\n' "$(HOME)"

clean:
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	rm -rf build dist *.egg-info
