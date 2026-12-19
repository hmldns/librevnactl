# Build, develop, test, and install librevnactl (Python + compiled C++17 math library)
UV ?= uv
PYTHON ?= .venv/bin/python
BIN ?= $(HOME)/.local/bin/librevnactl
UNIT_DIR ?= $(HOME)/.config/systemd/user
DEVICE ?= $(shell $(BIN) devices --json 2>/dev/null | python3 -c 'import json,sys; c=[d["location"] for d in json.load(sys.stdin) if d["candidate"]]; print(c[0] if len(c)==1 else "")' 2>/dev/null)

.PHONY: help install uninstall dev native-test test lint check demo permissions skill-install skill-uninstall service-install service-uninstall

help:
	@echo "make install            install librevnactl + C++17 math lib to ~/.local/bin (uv tool)"
	@echo "make uninstall          remove installed tool"
	@echo "make dev                create .venv and compile editable package + C++17 math lib"
	@echo "make native-test        build and run standalone C++17 math unit tests (CMake/Ninja)"
	@echo "make check              run C++17 tests, pytest suite and ruff lint"
	@echo "make demo               run demo daemon + web UI (no hardware)"
	@echo "make permissions        install persistent udev rule for LibreVNA USB access (sudo)"
	@echo "make skill-install      install Agent Skill to ~/.agents/skills and link Codex/Claude/Gemini/Pi/Hermes"
	@echo "make skill-uninstall    remove installed Agent Skill and symlinks"
	@echo "make service-install    install systemd user service (DEVICE=1-8)"
	@echo "make service-uninstall  stop and remove systemd user service"

install:
	$(UV) tool install --force --reinstall .
	@command -v librevnactl >/dev/null 2>&1 || echo "note: ~/.local/bin is not on PATH" >&2

uninstall:
	$(UV) tool uninstall librevnactl

dev:
	$(UV) venv --allow-existing .venv
	$(UV) pip install --python $(PYTHON) -e '.[dev]'

native-test:
	cmake -S native -B native/build -G Ninja
	cmake --build native/build
	./native/build/test_math

test:
	$(PYTHON) -m pytest -q

lint:
	$(PYTHON) -m ruff check librevnactl tests

check: native-test test lint

demo:
	$(BIN) --demo daemon run

permissions:
	sudo $(BIN) permissions install --user $(USER)

skill-install:
	$(BIN) skill install

skill-uninstall:
	$(BIN) skill uninstall

service-install:
	@test -x $(BIN) || { echo "run make install first" >&2; exit 1; }
	@test -n "$(DEVICE)" || { echo "connect LibreVNA or pass DEVICE=<location from librevnactl devices>" >&2; exit 1; }
	mkdir -p $(UNIT_DIR)
	sed -e 's|^ExecStart=.*|ExecStart=$(BIN) --device $(DEVICE) daemon run|' examples/librevnactl.service > $(UNIT_DIR)/librevnactl.service
	systemctl --user daemon-reload
	systemctl --user enable --now librevnactl.service
	@echo "owner running for USB $(DEVICE); web link: $(BIN) web"

service-uninstall:
	-systemctl --user disable --now librevnactl.service
	rm -f $(UNIT_DIR)/librevnactl.service
	systemctl --user daemon-reload
