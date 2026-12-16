# Forwards every target to sim/Makefile.
.PHONY: all lint lint-synth lint-synth-bb lint-scale test bench waves mutate clean help
all lint lint-synth lint-synth-bb lint-scale test bench waves mutate clean help:
	@$(MAKE) --no-print-directory -C sim $@ $(if $(TEST),TEST=$(TEST),)
