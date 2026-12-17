module add_sub_candidate (
    input [15:0] a, b,
    input control,
    output [15:0] result
);
    wire subtract = ~control;
    wire [15:0] operand_b = b ^ {16{subtract}};
    assign result = a + operand_b + {15'b0, subtract};
endmodule
