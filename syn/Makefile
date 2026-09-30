# Synthesis: sv2v -> yosys + abc, then timing with OpenSTA.
#
#   make tools                print which tools are missing
#   make pdk-asap7            fetch and merge the ASAP7 Liberty
#   make pdk-sky130           fetch the sky130_fd_sc_hd Liberty
#   make asap7                every block on ASAP7, typical corner (ss timed too)
#   make asap7 CORNER=ss      the slow corner
#   make sky130               the same on sky130
#   make clean
#
# Tools: yosys, sv2v, OpenSTA (`sta`), 7z and python3.

SHELL   := /bin/bash
HERE    := $(abspath $(CURDIR))
ROOT    := $(abspath $(CURDIR)/..)
PYTHON  ?= python3
PDK_ROOT ?= /opt/pdk
CORNER  ?= tt
SRAM    ?= blackbox

# Smallest first, so a flow problem shows up on a short run.
BLOCKS  ?= tile_nic dir_ctrl l1_cache router

.PHONY: tools pdk-asap7 pdk-sky130 asap7 sky130 clean $(BLOCKS)

tools:
	@for t in yosys sv2v sta 7z $(PYTHON); do \
	  printf '  %-8s ' "$$t"; \
	  if command -v $$t >/dev/null; then command -v $$t; else \
	    echo "MISSING"; fi; \
	done
	@echo ""
	@echo "  yosys   apt install yosys, or oss-cad-suite"
	@echo "  sv2v    github.com/zachjs/sv2v/releases (a single binary)"
	@echo "  sta     github.com/parallaxsw/OpenSTA, needs CUDD. Without it the"
	@echo "          flow still reports area and cells, but no timing"

pdk-asap7:
	@$(HERE)/fetch_pdk.sh asap7 $(PDK_ROOT)

pdk-sky130:
	@$(HERE)/fetch_pdk.sh sky130 $(PDK_ROOT)

define synth_one
	@$(PYTHON) $(HERE)/oss_synth.py --top $(1) --pdk $(2) --corner $(CORNER) \
	   --sram $(SRAM) --targets default $(3)

endef

asap7:
	$(foreach b,$(BLOCKS),$(call synth_one,$(b),asap7,--also-corner ss))

sky130:
	$(foreach b,$(BLOCKS),$(call synth_one,$(b),sky130,))

clean:
	rm -rf $(HERE)/out $(HERE)/.work
