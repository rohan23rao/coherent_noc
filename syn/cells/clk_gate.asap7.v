// clk_gate for synthesis on ASAP7: the library's integrated clock gate, a
// latch that is open while the clock is low and an AND. Same ports and same
// behaviour as rtl/lib/clk_gate.sv.

module clk_gate (
  input  wire clk_i,
  input  wire en_i,
  input  wire test_en_i,
  output wire clk_o
);

  ICGx4_ASAP7_75t_R u_icg (
    .CLK  (clk_i),
    .ENA  (en_i),
    .SE   (test_en_i),
    .GCLK (clk_o)
  );

endmodule
