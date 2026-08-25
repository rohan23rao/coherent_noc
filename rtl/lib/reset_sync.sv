// Reset synchronizer: asynchronous assert, synchronous de-assert.
// The flops are reset by arst_n, so assertion needs no clock; de-assertion
// shifts 1s through the chain. Recovery/removal timing only has to be met at
// the last stage.

module reset_sync #(
  parameter int unsigned STAGES = 2
) (
  input  logic clk,
  input  logic arst_n,
  output logic rst_n
);

  if (STAGES < 2) begin : gen_param_check
    $error("reset_sync: STAGES must be >= 2");
  end

  logic [STAGES-1:0] sync_q;

  always_ff @(posedge clk or negedge arst_n) begin
    if (!arst_n) begin
      sync_q <= '0;
    end else begin
      sync_q <= {sync_q[STAGES-2:0], 1'b1};
    end
  end

  assign rst_n = sync_q[STAGES-1];

endmodule : reset_sync
