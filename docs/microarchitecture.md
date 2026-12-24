# Microarchitecture

Block by block, as of v7. Sizes are the defaults in `rtl/pkg/coh_pkg.sv`.

## Tile

![tile](img/arch.png)

| | |
|---|---|
| address | 32 bits, 32-byte lines, 4-byte words |
| L1 | 64 sets x 2 ways, 4 MSHRs |
| L2 bank | 64 sets x 8 ways, inclusive, holds the directory |
| home bank | address bits [6:5] |
| network | 2x2 mesh, XY routing, 137-bit flits, 3 virtual networks x 2 VCs |

The L1 and the directory bank of a tile are separate protocol agents. They
talk to each other through the network interface like any other pair of
tiles; a line whose home is the local bank still goes through the router's
local port.

## L1 data cache

![l1](img/l1.png)

Data is in two single-port SRAMs, one per way, each 64 x 256 bits with a byte
write mask. Tag, MESI state and the replacement bit are in flops, because
three things update state in the same cycle (the core pipeline, forwards,
responses) and an SRAM has one port.

A core request takes three stages.

| stage | work |
|---|---|
| S0 | pick who gets the array port, present the address; read the set's tags and states into the row register |
| S1 | compare tags from the row register, look the state up in the MESI table, answer a hit or start a miss |
| S2 | a store's bytes are written to the array through the byte mask |

A load hit answers in 2 cycles. A load that follows a store to the same line
takes the store's bytes from S2.

The tag and state arrays are 128 entries of flops, and reading one set out
of them is a 64-to-1 mux. S1 does not do that read. The set a request will
need is known a cycle earlier, so S0 reads it into a row register (2 tags,
2 states, the replacement bit) and S1 compares against flops. Forwards and
responses have a row register each, loaded while the message sits in its
input register. Six things can write a line's tag or state; each is a write
port that updates the array and, when the set matches, the three rows, so a
row always holds what the array will hold next cycle. An assertion compares
row and array whenever a row is used. The six ports are merged into one
write enable and one value per entry, so each tag is a register with one
enable and synthesis can put it behind a clock gate.

What a miss needs is held in four places, each sized for what it stores:

- MSHR, 4 entries of 85 bits: line address, transient state, ack count, the
  operation and one word. The word is the store data on the way out and the
  load result on the way back. An MSHR never holds a line.
- Fill buffer, one line: data arriving from the network waits here for one
  cycle and is written to the array with an address that comes from flops.
- Writeback buffer, 2 lines: a dirty or exclusive victim waits here until the
  directory acknowledges the Put. A forward that arrives for a line that is
  on its way out is answered from this buffer.
- Request queue, 4 headers: outgoing GetS, GetM and Put messages. A PutM
  picks its data up from the writeback buffer when it leaves.

One MSHR per line. A second request to a line that already has one waits; it
is not merged.

Four users want the pipeline. In priority order: a response from the network
(never made to wait), retirement of a finished miss, a forward or
invalidation, and the core. The core request queue is two entries so that
`ready` depends only on flops; the second entry absorbs the cycle it takes S1
to find out that the head has to wait.

Forwards and responses are registered on the way in. A forward is looked up
and the line's state changed in one cycle; if the line's data has to go out,
the array is read in the following cycles and the message leaves through a
two-entry response queue.

## Router

![router](img/router.png)

Five ports, input buffered. Each input port has six VC buffers (3 virtual
networks x 2 VCs), four flits deep. Flow control is credit based: a router
sends a flit only when the downstream buffer has a free slot, and gets the
credit back when the flit leaves that buffer.

A packet is a head flit alone (requests, acks, forwards) or a head plus two
body flits (anything carrying a line). Routing is XY, computed when the head
is written into the buffer.

The VC a packet travels on is fixed by its source tile and its virtual
network, and it keeps that VC on every hop. Two messages from one tile to
another therefore arrive in the order they were sent, which the protocol
relies on, and the router has nothing to allocate: the output VC is known
from the route. A head claims that VC when it wins the switch and holds it
until the credit for its tail comes back.

Switch allocation is two round-robin stages: one VC per input port, then one
input port per output port. A VC that could not send anyway (no credit, or a
head whose output VC is taken) is masked before the first stage, so it cannot
win and block the others on its port. Routes and grants stay one-hot from
the route register to the crossbar select.

Heads at different inputs that wait for the same output VC take turns. Each
output VC has a round-robin pointer over the inputs; the result is registered
as one "blocked" bit per input, a cycle ahead, so it costs no time in the
allocation path. Without it the only arbitration between such heads is the
stage-two pointer, which every other flit leaving on that port moves, and one
input can lose every time.

A flit spends two cycles in a router: buffer write and route compute, then
switch allocation and crossbar traversal into the output register.

## Network interface

Splits a coherence message into flits and puts it on the virtual network for
its class; reassembles incoming flits per VC. Each virtual network has its
own packetizer, credits and reassembly, so a stalled request cannot hold up a
response. The flit port is shared per flit, not per packet: packets on
different VCs may interleave on the link.

## L2 and directory bank

![directory](img/directory.png)

The L2 tag entry carries the directory state for the line: state, a sharer
bit per tile, the owner, and whether the L2 copy is current. Tags and
directory state are in flops (64 x 8 entries), data in eight SRAMs.

Requests are served one at a time by a small sequencer: look up, decide,
write, send. An L2 hit takes 4 cycles. Responses from the L1s (returned
lines, invalidation acks) arrive on their own queue and are always accepted.

Every line the directory is waiting on has a transaction buffer entry with
the requester and the number of acks still expected. A request for a line
that is mid-transaction waits at the head of the request queue.

When a set is full the directory recalls the victim from the L1s that hold
it, writes it back to memory if it was dirty, and then reuses the way.

## Power domains

![power domains](img/power_domains.png)

The L1 is a switched power domain, `PD_L1`. The rest of the tile and the
router are always on, `PD_AON`: the bank is the directory and the L2 for a
quarter of all addresses, and the network interface and the router carry
other tiles' messages. What power gating adds to a tile is in `tile_top`,
on the always-on side:

| module | what it is |
|---|---|
| `pwr_ctrl` | the controller: 13 states, 10 flops. Every control it drives is a flop and one changes per step |
| `sleep_policy` | asks the controller for a sleep when the core has been idle for `sleep_timeout_i` cycles; 0 never asks. A 20-bit counter behind its own clock gate, and one flop for the request |
| `clk_gate u_l1_clk_gate` | stops the L1's clock from outside the L1 |
| `l1_iso` | one clamp per bit on every output of the L1, 691 bits, all to 0 |
| `pwr_switch_model` | simulation only: the switch's acknowledge, a programmable number of cycles after its enable |
| `pwr_off_model` | simulation only: random values on the L1's outputs while it has no supply |

Every signal that leaves `PD_L1` is a port of `l1_cache` and goes through
`l1_iso` and nowhere else. The L1's clock, reset, clamp enable and switch
enable all come from flops in `pwr_ctrl`.

The L1 has three inputs and three outputs for this. `quiesce_i` stops it
taking core requests. `flush_i` starts a walker that evicts every line: it
takes the head of the core pipeline, steps through the 64 sets, and for
each valid way uses the eviction path a miss uses to make room, with the
same messages and the same MSHR. It adds 2 flops. `quiet_o` says no core
request is in flight, `flush_done_o` that the walk is over, and `idle_o`
that nothing at all is left: no MSHR, no queued message, nothing arriving.

`system_top` has one `sleep_timeout_i` and one `sleep_req_i` per tile.
The first is the policy's timeout; the second asks for a sleep whatever
the count says. The L1 wakes on a core request, or when neither of the
two asks any more.

`PWR_GATE_EN = 0` builds the tile without the controller, the policy, the
gate and the clamps. The order of the steps, the reasons for it and the argument that
no message can reach an L1 that is off are in [power.md](power.md).

## Clocks

Each of the four blocks has one clock gate (`rtl/lib/clk_gate.sv`) in front
of all its flops and decides for itself when its clock runs.

| block | its clock runs when |
|---|---|
| L1 | the core, a forward or a response is at an input; or the pipeline, a queue, the fill or writeback path, or a finished miss still has a step to take |
| L2 + directory | a request, a response or the memory's reply is at an input; or the sequencer or a queue is not idle |
| network interface | a message, a flit or a credit is at an input; or a message is being sent, is received and not taken yet, or a credit is on its way back |
| router | a flit or a credit is at an input; or a flit is buffered, an output register is full, or the allocator has a turn to hand back |

A block that is only waiting for someone else stops: an L1 with a miss out
on the network, a bank with a transaction waiting for acknowledgements or
for memory. What it is waiting for arrives at an input and starts the clock
in the same cycle, so the flop that takes the message gets its edge.

The enables are made of flops and of input valids only. `CLK_GATE_EN = 0`
ties every gate open. The checks that a block is not stuck (the MSHR and
transaction age counters) and all assertions run on the free clock.

Inside a block, synthesis moves the enable of every group of 8 or more flops
with a common enable onto a clock gate. More in [power.md](power.md).
