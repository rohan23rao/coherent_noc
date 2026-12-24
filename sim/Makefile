# Lint, test and mutation targets. The repo-root Makefile forwards here.
#
# Targets: lint  test  test TEST=<name>  waves TEST=<name>  mutate  all  clean

SHELL      := /bin/bash
ROOT       := $(abspath $(CURDIR)/..)
RTL_DIR    := $(ROOT)/rtl
TB_DIR     := $(ROOT)/tb
SCRIPTS    := $(ROOT)/scripts
WAVE_DIR   := $(CURDIR)/waves

# Prefer the locally built Verilator: cocotb 2.x needs >= 5.036 and the distro
# package is 5.020.
VERILATOR  ?= $(shell test -x /opt/verilator/bin/verilator \
                && echo /opt/verilator/bin/verilator || echo verilator)
PYTEST     ?= python3 -m pytest
PYTHON     ?= python3

TOP        ?= system_top

# Package first, then leaves, then the top.
RTL_SRCS := \
	$(RTL_DIR)/pkg/coh_pkg.sv \
	$(RTL_DIR)/lib/reset_sync.sv \
	$(RTL_DIR)/lib/clk_gate.sv \
	$(RTL_DIR)/lib/rr_arbiter.sv \
	$(RTL_DIR)/lib/credit_counter.sv \
	$(RTL_DIR)/lib/fifo.sv \
	$(RTL_DIR)/lib/skid_buffer.sv \
	$(RTL_DIR)/lib/sram_1rw.sv \
	$(RTL_DIR)/noc/route_compute.sv \
	$(RTL_DIR)/noc/input_unit.sv \
	$(RTL_DIR)/noc/switch_allocator.sv \
	$(RTL_DIR)/noc/crossbar.sv \
	$(RTL_DIR)/noc/router.sv \
	$(RTL_DIR)/noc/noc_top.sv \
	$(RTL_DIR)/mem/mem_model.sv \
	$(RTL_DIR)/l1/mshr_file.sv \
	$(RTL_DIR)/l1/l1_coh_fsm.sv \
	$(RTL_DIR)/l2/dir_coh_fsm.sv \
	$(RTL_DIR)/l1/l1_cache.sv \
	$(RTL_DIR)/l2/l2_bank.sv \
	$(RTL_DIR)/l2/tbe_file.sv \
	$(RTL_DIR)/l2/dir_ctrl.sv \
	$(RTL_DIR)/lib/msg_hold.sv \
	$(RTL_DIR)/tile/tile_nic.sv \
	$(RTL_DIR)/pwr/pwr_ctrl.sv \
	$(RTL_DIR)/pwr/sleep_policy.sv \
	$(RTL_DIR)/pwr/l1_iso.sv \
	$(RTL_DIR)/pwr/pwr_switch_model.sv \
	$(RTL_DIR)/pwr/pwr_off_model.sv \
	$(RTL_DIR)/tile/tile_top.sv \
	$(RTL_DIR)/top/system_top.sv

VERILATOR_LINT_FLAGS_BASE := \
	--lint-only \
	-Wall \
	--timing

VERILATOR_LINT_FLAGS := $(VERILATOR_LINT_FLAGS_BASE) --top-module $(TOP)

WAIVERS := $(ROOT)/lint/waivers.vlt
# Extra waivers for the per-module pass only.
WAIVERS_PERFILE := $(ROOT)/lint/waivers_perfile.vlt

.PHONY: all lint lint-rtl lint-style lint-libs lint-slang lint-synth lint-synth-bb lint-upf-iso lint-scale test bench power-trace waves mutate print-rtl-srcs clean help

all: lint test

# ---- lint ----
# Verilator -Wall with no warnings, plus the style checks Verilator does not do.
lint: lint-style lint-rtl lint-libs lint-scale lint-synth lint-synth-bb lint-upf-iso lint-slang

lint-rtl:
	@echo "== verilator --lint-only -Wall =="
	$(VERILATOR) $(VERILATOR_LINT_FLAGS) $(WAIVERS) $(RTL_SRCS)
	@echo "lint: clean"

# Lint with SYNTHESIS defined, so SVA blocks and debug $display are compiled
# out. lint/waivers_synth.vlt covers the signals only assertions read.
WAIVERS_SYNTH := $(ROOT)/lint/waivers_synth.vlt

lint-synth:
	@echo "== verilator --lint-only -Wall -DSYNTHESIS =="
	$(VERILATOR) $(VERILATOR_LINT_FLAGS) -DSYNTHESIS \
	  $(WAIVERS) $(WAIVERS_SYNTH) $(RTL_SRCS)
	@echo "lint-synth: clean"

# Lint as a flow that inserts isolation from the UPF would compile it: the
# clamp module is plain wires.
lint-upf-iso:
	@echo "== verilator --lint-only -Wall -DSYNTHESIS -DUPF_ISOLATION =="
	$(VERILATOR) $(VERILATOR_LINT_FLAGS) -DSYNTHESIS -DUPF_ISOLATION \
	  $(WAIVERS) $(WAIVERS_SYNTH) $(RTL_SRCS)
	@echo "lint-upf-iso: clean"

# The same again with syn/blackbox/*.sv in place of the behavioural array and
# memory. Catches a stub whose port list has drifted from the real module.
WAIVERS_BB := $(ROOT)/lint/waivers_blackbox.vlt
SYN_DIR    := $(ROOT)/syn
RTL_SRCS_BB := $(patsubst $(RTL_DIR)/mem/mem_model.sv,$(SYN_DIR)/blackbox/mem_model.sv,\
                 $(patsubst $(RTL_DIR)/lib/sram_1rw.sv,$(SYN_DIR)/blackbox/sram_1rw.sv,$(RTL_SRCS)))

lint-synth-bb:
	@echo "== verilator --lint-only -Wall -DSYNTHESIS, black boxes substituted =="
	$(VERILATOR) $(VERILATOR_LINT_FLAGS) -DSYNTHESIS \
	  $(WAIVERS) $(WAIVERS_SYNTH) $(WAIVERS_BB) $(RTL_SRCS_BB)
	@echo "lint-synth-bb: clean"

# Elaborate at other mesh sizes. Checks parameterisation only, not function.
lint-scale:
	@echo "== verilator -Wall at other mesh sizes =="
	@$(SCRIPTS)/check_scale.sh $(VERILATOR) $(RTL_DIR) $(ROOT)/lint "$(RTL_SRCS)"

lint-style:
	@echo "== structural style checks =="
	@$(SCRIPTS)/check_style.sh $(RTL_DIR)

# Lint each module as its own top as well, so a module nothing instantiates
# yet is still fully checked.
LIB_MODULES := reset_sync clk_gate rr_arbiter credit_counter fifo skid_buffer sram_1rw msg_hold
NOC_MODULES := route_compute crossbar input_unit switch_allocator router noc_top mem_model mshr_file l1_coh_fsm dir_coh_fsm l1_cache l2_bank tbe_file dir_ctrl tile_nic tile_top

# Second SystemVerilog front end. Skipped with a notice if slang is not
# installed.
SLANG ?= $(shell test -x /opt/slang/bin/slang && echo /opt/slang/bin/slang || command -v slang)

lint-slang:
	@if [ -n "$(SLANG)" ]; then \
	  echo "== slang --lint-only =="; \
	  $(SLANG) --lint-only $(RTL_SRCS) || exit 1; \
	else \
	  echo "== slang: not installed, skipping second-opinion lint =="; \
	fi

lint-libs:
	@echo "== verilator -Wall, each library module as its own top =="
	@for m in $(LIB_MODULES); do \
	  printf '  %-16s ' "$$m"; \
	  $(VERILATOR) $(VERILATOR_LINT_FLAGS_BASE) --top-module $$m \
	    $(WAIVERS) $(WAIVERS_PERFILE) $(RTL_DIR)/pkg/coh_pkg.sv $(RTL_DIR)/lib/$$m.sv \
	    > /dev/null 2>$(CURDIR)/.lint_$$m.err || true; \
	  if [ -s $(CURDIR)/.lint_$$m.err ]; then \
	    echo "FAIL"; cat $(CURDIR)/.lint_$$m.err; rm -f $(CURDIR)/.lint_*.err; exit 1; \
	  else \
	    echo "clean"; rm -f $(CURDIR)/.lint_$$m.err; \
	  fi; \
	done
	@for m in $(NOC_MODULES); do \
	  printf '  %-18s ' "$$m"; \
	  $(VERILATOR) $(VERILATOR_LINT_FLAGS_BASE) --top-module $$m \
	    $(WAIVERS) $(WAIVERS_PERFILE) $(RTL_SRCS) \
	    > /dev/null 2>$(CURDIR)/.lint_$$m.err || true; \
	  if [ -s $(CURDIR)/.lint_$$m.err ]; then \
	    echo "FAIL"; cat $(CURDIR)/.lint_$$m.err; rm -f $(CURDIR)/.lint_*.err; exit 1; \
	  else \
	    echo "clean"; rm -f $(CURDIR)/.lint_$$m.err; \
	  fi; \
	done

# ---- test ----
# `make test` runs everything; `make test TEST=<name>` selects by pytest
# node-id substring. pytest exit code 5 (no tests collected) is mapped to 0
# explicitly; `|| true` would hide real failures as well.
test:
	@echo "== pytest =="
	@cd $(TB_DIR) && $(PYTEST) tests -v $(if $(TEST),-k "$(TEST)",); \
	rc=$$?; \
	if [ $$rc -eq 5 ]; then \
	  echo "pytest: no tests collected"; \
	  exit 0; \
	fi; \
	exit $$rc

# ---- waves ----
# Same as test, with tracing on. Keeps the VCD.
waves:
ifndef TEST
	$(error `make waves` requires TEST=<name>)
endif
	@mkdir -p $(WAVE_DIR)
	@cd $(TB_DIR) && COCOTB_TRACE=1 WAVE_DIR=$(WAVE_DIR) $(PYTEST) tests -v -k "$(TEST)"
	@echo "waves written under $(WAVE_DIR)"

# System benchmarks: latency per transaction type, throughput, miss breakdown.
bench:
	@cd $(TB_DIR) && $(PYTEST) tests/bench_system.py -v -o python_files='bench_*.py'

# Port traces for the power flow: one simulation per workload, written to
# sim/power/. `make power-trace WORKLOAD=<name>` records one.
power-trace:
	@cd $(TB_DIR) && $(if $(WORKLOAD),WORKLOAD=$(WORKLOAD),) \
	  $(PYTEST) tests/bench_power.py -v -o python_files='bench_*.py'

# ---- mutate ----
# Each mutation is a one-line RTL edit plus the test that has to fail on it.
# `make mutate MUT=<name>` runs one; `make mutate RACE=R3` runs one race's set.
mutate:
	@$(PYTHON) $(SCRIPTS)/mutate.py \
	  $(if $(MUT),--only $(MUT),) $(if $(RACE),--race $(RACE),)

# syn/oss_synth.py reads the file list from here, so there is one copy of it.
print-rtl-srcs:
	@for f in $(RTL_SRCS); do echo $$f; done

clean:
	rm -rf obj_dir sim_build $(WAVE_DIR)/*.vcd $(WAVE_DIR)/*.fst
	find $(TB_DIR) -name '__pycache__' -type d -exec rm -rf {} + 2>/dev/null || true
	rm -rf $(TB_DIR)/.pytest_cache $(ROOT)/.pytest_cache

help:
	@echo "make lint                 verilator -Wall + structural checks"
	@echo "make test                 run the whole cocotb suite"
	@echo "make test TEST=<name>     run tests matching <name>"
	@echo "make waves TEST=<name>    run <name> and keep the waveform"
	@echo "make mutate               run the mutation set"
	@echo "make bench                latency and throughput, to sim/bench.json"
	@echo "make power-trace          record the power workloads, to sim/power/"
	@echo "make lint-synth           elaborate with SYNTHESIS defined"
	@echo "make lint-synth-bb        the same, with the syn/ black boxes substituted"
	@echo "make lint-scale           elaborate at 8, 16 and 64 tiles"
	@echo "make bench                run the system benchmarks, write sim/bench.json"
	@echo "make all                  lint + test"
