// clk_gate for synthesis on sky130: the library's integrated clock gate with
// a scan enable, a latch that is open while the clock is low and an AND. Same
// ports and same behaviour as rtl/lib/clk_gate.sv.

module clk_gate (
  input  wire clk_i,
  input  wire en_i,
  input  wire test_en_i,
  output wire clk_o
);

  sky130_fd_sc_hd__sdlclkp_4 u_icg (
    .CLK  (clk_i),
    .GATE (en_i),
    .SCE  (test_en_i),
    .GCLK (clk_o)
  );

endmodule
