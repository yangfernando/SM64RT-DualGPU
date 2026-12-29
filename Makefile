CXX ?= g++
PYTHON ?= python3
export TMPDIR := $(CURDIR)/build
export PYTHONDONTWRITEBYTECODE := 1

.PHONY: test demo audit fetch
build/frame_fixture: tests/frame_fixture.cpp src/mgpu_pt_core/frame_metrics.h
	mkdir -p build
	$(CXX) -std=c++17 -Wall -Wextra -Wpedantic -Werror -I src/mgpu_pt_core $< -o $@

test: build/frame_fixture portable shaders
	$(PYTHON) -m unittest discover -s tests -v

demo: build/frame_fixture
	mkdir -p runs/synthetic
	cp tests/fixture.json runs/synthetic/manifest.json
	cd runs/synthetic && ../../build/frame_fixture
	$(PYTHON) tools/phase0/baseline.py runs/synthetic/manifest.json > runs/synthetic/report.json
	@echo "Synthetic only: runs/synthetic/report.json"

audit:
	$(PYTHON) tools/phase0/source.py

fetch:
	$(PYTHON) tools/phase0/source.py --fetch

CHECK_FLAGS = -std=c++17 -Wall -Wextra -Wpedantic -Werror -I src/mgpu_pt_core
PORTABLE = build/partition build/transfer_test build/replay_fixture build/reference_renderer
$(PORTABLE): build/%: tests/%.cpp $(wildcard src/mgpu_pt_core/*.h tools/phase1/*.h)
	mkdir -p build
	$(CXX) $(CHECK_FLAGS) -O2 $< -o $@

.PHONY: portable shaders prepare verify kit sanitize
portable: $(PORTABLE)
	./build/partition
	./build/reference_renderer
	./build/transfer_test

shaders:
	mkdir -p build
	@if test -f src/sm64rt-legacy-renderer/src/RT64.sln; then \
	    $(PYTHON) src/renderer/shaders/check_shaders.py; \
	else echo "No RT64 source available. Shader checks skipped."; fi

prepare:
	$(PYTHON) tools/dev/prepare.py

verify:
	$(PYTHON) tools/dev/prepare.py --verify

kit: test
	$(PYTHON) tools/dev/prepare.py --package

sanitize:
	mkdir -p build
	@set -e; for target in partition transfer_test replay_fixture; do \
	    $(CXX) $(CHECK_FLAGS) -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer \
	    tests/$$target.cpp -o build/$$target-sanitize; \
	    ASAN_OPTIONS=detect_leaks=0 ./build/$$target-sanitize build/sanitize-fixture stripe 50 64 4 0; \
	done

.PHONY: migrate
migrate: test demo audit
	$(PYTHON) tools/dev/migrate.py
