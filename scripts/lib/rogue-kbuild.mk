# Linux 6.12 selects .NOTINTERMEDIATE on GNU Make >4.4, but the
# JH7110 DDK unconditionally declares the incompatible .SECONDARY.
# Let scripts/Kbuild.include use its own .SECONDARY path for this object
# directory only. Do not patch the locked checkout or change other submakes.
ifeq ($(obj),drivers/gpu/drm/img/img-rogue)
override .FEATURES := $(filter-out notintermediate,$(.FEATURES))
endif

# The vendor Makefile embeds the wall clock in every ESWIN compilation
# command. Use the kernel's UTC timestamp so the module and its build ID
# survive a clean rebuild and the compiler cache can reuse these objects.
ifeq ($(obj),drivers/net/wireless/eswin)
ifneq ($(strip $(KBUILD_BUILD_TIMESTAMP)),)
override DRIVER_BUILD_TIME := "$(KBUILD_BUILD_TIMESTAMP)"
endif
endif
