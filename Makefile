SHELL := /bin/bash

BOARD ?= universal
ifeq ($(BOARD),all)
override BOARD := universal
endif
BUILD_TYPE ?= release

# The board profile is the single source of truth for which U-Boot tree is
# built.  Reading it here as well as in build-uboot.sh keeps `make fetch` from
# silently downloading a tree that the build then refuses to use.
UBOOT_SOURCE := $(shell bash -c 'source "board/$(BOARD)/profile.conf" >/dev/null 2>&1; printf %s "$$UBOOT_SOURCE"')

.PHONY: test check profile verify-sources host-check fetch kernel uboot opensbi gpu-package rootfs install-kernel image compress manifest

# Two of the tests import the Python the image ships, and a stock CPython writes
# bytecode beside the source it imports.  The overlay is what the image is built
# from, so the whole suite runs without writing any; macOS hides this by keeping
# bytecode in a per-user cache, which is why it only shows up on the machine
# that builds the image.  tests/test-shipped-python.py is what catches a tree
# that carries bytecode anyway.
test: export PYTHONDONTWRITEBYTECODE = 1

check: test profile host-check verify-sources

# Host-side regressions can run without the Linux image-building toolchain.
test:
	bash tests/test-hostname.sh
	bash tests/test-account.sh
	bash tests/test-diagnostics.sh
	bash tests/test-greeter.sh
	bash tests/test-kernel-merge.sh
	bash tests/test-prepare.sh
	python3 tests/test-oobe-backend.py
	python3 tests/test-oobe-wizard.py
	python3 tests/test-gpu-runtime.py
	python3 tests/test-xorg.py
	python3 tests/test-build-cache.py
	python3 tests/test-mirrors.py
	python3 tests/test-build-reproducibility.py
	python3 tests/test-boot-config.py
	python3 tests/test-universal.py
	python3 tests/test-board-info.py
	python3 tests/test-release-assets.py
	python3 tests/test-shipped-python.py
	python3 tests/test-image-inputs.py
	python3 tests/test-image-checks.py
	python3 tests/test-documented-commands.py
	python3 tests/test-homeassistant.py
	python3 tests/test-console-and-ssh.py

.PHONY: prepare-inputs
prepare-inputs:
	python3 scripts/image_inputs.py prepare

profile:
	./scripts/validate-profile.sh "$(BOARD)"

verify-sources:
	./scripts/verify-source-lock.sh

host-check:
	./scripts/host-check.sh

fetch:
	@test -n "$(UBOOT_SOURCE)" \
	    || { echo "unknown or incomplete board profile: $(BOARD)" >&2; exit 1; }
	./scripts/fetch-sources.sh starfive_linux_6_12 "$(UBOOT_SOURCE)" starfive_opensbi

kernel:
	./scripts/build-kernel.sh "$(BOARD)"

uboot:
	./scripts/build-uboot.sh "$(BOARD)"

opensbi:
	./scripts/build-opensbi.sh "$(BOARD)"

gpu-package:
	./scripts/build-gpu-package.sh "$(BOARD)"
	./scripts/build-pvr-mesa.sh "$(BOARD)"

rootfs:
	./scripts/build-rootfs.sh "$(BOARD)"

install-kernel:
	./scripts/install-kernel-into-rootfs.sh "$(BOARD)"

image:
	./scripts/build-image.sh "$(BOARD)"

compress:
	./scripts/compress-image.sh "$(BOARD)"

manifest:
	./scripts/generate-manifest.sh "$(BOARD)"

# A local UI edit should not need a compiler, a network or root privileges.
.PHONY: preview fast stage-dtb pvr-mesa
ifeq ($(shell uname -s),Darwin)
fast:
	python3 -B scripts/mac-build.py "$(BOARD)" "$@"
else
fast:
	bash scripts/fast-build.sh "$(BOARD)"
endif

ifeq ($(BOARD),universal)
preview:
	$(MAKE) BOARD=visionfive2 preview
	$(MAKE) BOARD=mars preview
else ifeq ($(shell uname -s),Darwin)
preview:
	python3 -B scripts/mac-build.py "$(BOARD)" "$@"
else
preview: export BOARD := $(BOARD)
preview: export G_DEBUG := fatal-criticals
preview: export NO_AT_BRIDGE := 1
preview:
	@set -eu; case "$$BOARD" in mars|visionfive2) ;; *) echo "expected BOARD=visionfive2 or BOARD=mars" >&2; exit 2;; esac; \
	    export GTK_PREVIEW_DIR="build/previews/$$BOARD"; \
	    for size in 800x480 1024x600 1366x768; do \
	        xvfb-run -a -s "-screen 0 $${size}x24" python3 -B tests/gtk-smoke.py; \
	    done; echo "Previews in $$GTK_PREVIEW_DIR"
endif

pvr-mesa:
	./scripts/build-pvr-mesa.sh

stage-dtb:
	@set -eu; source "board/$(BOARD)/profile.conf"; \
	    dir="$$OUTPUT_ROOT/$(BOARD)"; mkdir -p "$$dir/release"; \
	    for dtb in "$${KERNEL_DTBS[@]}"; do \
	        install -m 0644 "$$dir/kernel/arch/riscv/boot/dts/starfive/$$dtb" "$$dir/release/$$dtb"; \
	    done
