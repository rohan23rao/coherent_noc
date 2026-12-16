#!/usr/bin/env bash
# Lint the design at mesh sizes other than the default 2x2.
#
# Copies rtl/ and lint/ to a temp dir, rewrites NUM_TILES / MESH_X / MESH_Y in
# coh_pkg.sv and runs verilator -Wall on each configuration. Catches widths and
# mesh wiring that only work at four tiles. Elaboration only, no simulation.
#
# Usage: check_scale.sh <verilator> <rtl_dir> <lint_dir> "<src files>"
set -u

VERILATOR="$1"; RTL="$2"; LINT="$3"; SRCS="$4"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

cp -r "$RTL" "$TMP/rtl"
cp -r "$LINT" "$TMP/lint"

# tiles mesh_x mesh_y
CONFIGS=("4 2 2" "8 4 2" "16 4 4" "64 8 8")
fail=0

for cfg in "${CONFIGS[@]}"; do
  read -r n x y <<< "$cfg"
  sed -i -E \
    -e "s/(localparam int unsigned NUM_TILES *= *)[0-9]+;/\1$n;/" \
    -e "s/(localparam int unsigned MESH_X *= *)[0-9]+;/\1$x;/" \
    -e "s/(localparam int unsigned MESH_Y *= *)[0-9]+;/\1$y;/" \
    "$TMP/rtl/pkg/coh_pkg.sv"

  printf '  %-24s ' "$n tiles, ${x}x${y} mesh"
  # shellcheck disable=SC2086
  scaled=$(echo $SRCS | tr ' ' '\n' | sed "s|^$RTL|$TMP/rtl|" | tr '\n' ' ')
  if err=$("$VERILATOR" --lint-only -Wall --timing --top-module system_top \
             "$TMP/lint/waivers.vlt" "$TMP/lint/waivers_scale.vlt" \
             $scaled 2>&1); then
    echo "elaborates clean"
  else
    echo "FAIL"
    echo "$err" | grep -E '^%(Error|Warning)' | head -8 | sed 's/^/      /'
    fail=1
  fi
done

exit $fail
