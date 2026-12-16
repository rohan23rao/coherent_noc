// Dimension-ordered (XY) route computation. Runs on the head flit at buffer
// write; the input unit latches the result. Combinational.
//
// Tile n sits at (x,y) = (n[0], n[1]); y increases southward.
//
// XY is deadlock-free by the turn model: all of X before any of Y removes the
// Y-to-X turns, so the channel dependency graph has no cycle.

module route_compute
  import coh_pkg::*;
#(
  parameter int unsigned MY_X = 0,
  parameter int unsigned MY_Y = 0
) (
  input  logic [MESH_X_W-1:0] dst_x_i,
  input  logic [MESH_Y_W-1:0] dst_y_i,
  output port_e               out_port_o
);

  logic [MESH_X_W-1:0] my_x;
  logic [MESH_Y_W-1:0] my_y;

  assign my_x = MESH_X_W'(MY_X);
  assign my_y = MESH_Y_W'(MY_Y);

  always_comb begin
    out_port_o = PORT_LOCAL;
    if (dst_x_i != my_x) begin
      // X first, to completion
      out_port_o = (dst_x_i > my_x) ? PORT_EAST : PORT_WEST;
    end else if (dst_y_i != my_y) begin
      out_port_o = (dst_y_i > my_y) ? PORT_SOUTH : PORT_NORTH;
    end else begin
      out_port_o = PORT_LOCAL;
    end
  end

endmodule : route_compute
