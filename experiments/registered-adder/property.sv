// Independent bit-level specification. Compare only after the first sample.
module property_check(input clk, a, b);
    wire [1:0] c;
    reg [1:0] expected;
    adder dut (.clk(clk), .a(a), .b(b), .c(c));
    always @(posedge clk)
        expected <= {a & b, a ^ b};
    always @* assert (c == expected);
endmodule
