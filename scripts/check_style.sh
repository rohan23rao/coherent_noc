#!/usr/bin/env bash
# Structural checks Verilator does not do. Run as part of `make lint`.
#
#   1. Packed dimensions are written [N-1:0], not [N].
#   2. No `initial`, `#<delay>`, force or release under rtl/.
#   3. Every always_ff has an async reset or a "no-reset:" note.
#   4. No bare `always @(...)`.
#   5. Simulation-only system tasks are inside `ifndef SYNTHESIS.
#   6. No logic on a clock outside rtl/lib/clk_gate.sv.
#
# Prints file:line for every hit and exits non-zero if any check fails.
set -uo pipefail

RTL_DIR="${1:-rtl}"
fail=0

# "file:line:code" for every line under $RTL_DIR, with // comments blanked so
# the checks do not match words like "force" in comment text.
code_lines() {
  find "$RTL_DIR" -name '*.sv' -print0 \
    | xargs -0 awk '{
        line = $0;
        note = (index($0, "no-reset:") > 0) ? " NORESET" : "";
        sub(/\/\/.*/, "", line);
        printf "%s:%d:%s%s\n", FILENAME, FNR, line, note
      }'
}

report() {
  local label="$1"; shift
  local hits="$1"; shift
  if [ -n "$hits" ]; then
    echo "STYLE FAIL: $label"
    echo "$hits" | sed 's/^/  /'
    fail=1
  fi
}

# 1. Packed dimension with no colon after a type keyword.
hits=$(code_lines | grep -E '\b(logic|wire|reg|bit)[[:space:]]*\[[^]:]*\]' \
       | grep -vE '\[[^]]*:' || true)
report "packed dimension must be [N-1:0], not [N]" "$hits"

# 2. Simulation-only constructs.
hits=$(code_lines | grep -E ':[[:space:]]*initial\b|\bforce\b|\brelease\b|#[[:space:]]*[0-9]' || true)
report "initial / #delay / force / release are not allowed under rtl/" "$hits"

# 3. Every always_ff takes negedge rst_n or has a "no-reset:" note on the same
#    line. Verilator's SYNCASYNCNET is waived (SVA `disable iff (!rst_n)` trips
#    it), so this is the reset check.
hits=$(code_lines | grep -E 'always_ff[[:space:]]*@[[:space:]]*\([[:space:]]*posedge' \
       | grep -vE 'negedge a?rst_n' | grep -v 'NORESET' || true)
report "always_ff must use 'or negedge rst_n' or carry a 'no-reset:' note" "$hits"

# 4. Bare always blocks.
hits=$(code_lines | grep -E '\balways[[:space:]]*@' || true)
report "use always_ff / always_comb, not bare always @" "$hits"

# 5. Simulation-only system tasks must be inside `ifndef SYNTHESIS. Outside
#    the guard yosys keeps them and writes a $write into the netlist, which
#    the downstream Verilog reader rejects.
#
#    An elaboration-time $error in a generate block is allowed (reset_sync
#    uses one to reject STAGES < 2). Recognised by a `begin : gen_*` label
#    within the 3 lines above.
hits=$(find "$RTL_DIR" -name '*.sv' -print0 | xargs -0 awk '
  FNR == 1 { guard = 0; gen = -99 }
  /^[[:space:]]*`ifndef[[:space:]]+SYNTHESIS/ { guard++; next }
  /^[[:space:]]*`ifn?def/                     { if (guard) guard++; next }
  /^[[:space:]]*`endif/                       { if (guard) guard--; next }
  /begin[[:space:]]*:[[:space:]]*gen_/        { gen = FNR }
  guard == 0 && /\$(error|display|write|fatal|warning|info|monitor|strobe)[[:space:]]*\(/ {
      if (FNR - gen > 3) printf "%s:%d:%s\n", FILENAME, FNR, $0
  }
' || true)
report "simulation-only system tasks must be inside \`ifndef SYNTHESIS" "$hits"

# 6. Clocks. Only clk_gate.sv may compute a clock. Everywhere else a clock is
#    named clk, clk_g or clk_i, is only ever a bare name in a sensitivity list
#    or a port connection, and the one assignment allowed is the bypass
#    `assign clk_g = clk;` for a gate that is not built. A clock enable
#    (*clk_en, *clk_en_o) is ordinary logic.
others() { code_lines | grep -v '/lib/clk_gate\.sv:'; }
hits=$(others | grep -E '\bassign[[:space:]]+[A-Za-z_0-9]*clk[A-Za-z_0-9]*[[:space:]]*=' \
       | grep -vE 'assign[[:space:]]+clk_g[[:space:]]*=[[:space:]]*clk[[:space:]]*;' \
       | grep -vE 'assign[[:space:]]+[A-Za-z_0-9]*clk_en(_o)?[[:space:]]*=' || true)
report "a clock may only be assigned in clk_gate.sv (or bypassed with 'assign clk_g = clk;')" "$hits"

hits=$(others | grep -E '\b(always_latch|negedge[[:space:]]+[A-Za-z_0-9]*clk)' || true)
report "latches and falling-edge clocking are only allowed in clk_gate.sv" "$hits"

hits=$(others | grep -E 'posedge[[:space:]]+[A-Za-z_0-9.\[\]]+' -o --with-filename 2>/dev/null \
       | grep -vE 'posedge[[:space:]]+(clk|clk_g|clk_i)$' || true)
report "flops are clocked by clk, clk_g or clk_i only" "$hits"

hits=$(others | grep -E '\.clk[A-Za-z_0-9]*[[:space:]]*\(' \
       | grep -vE '\.clk[A-Za-z_0-9]*[[:space:]]*\([[:space:]]*(clk|clk_g|clk_i)[[:space:]]*\)' || true)
report "a clock port takes a clock by name, not an expression" "$hits"

hits=$(others | grep -E '([&|^~!?:][[:space:]]*clk(_g|_i)?\b|\bclk(_g|_i)?[[:space:]]*([&|^?]|==|!=))' || true)
report "a clock is not an operand outside clk_gate.sv" "$hits"

if [ "$fail" -eq 0 ]; then
  echo "style: clean"
fi
exit "$fail"
