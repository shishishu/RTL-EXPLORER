module adder (
    input  wire       clk,
    input  wire       a, b,
    output reg  [1:0] c
);
    always @(posedge clk) begin
        c <= a + b;
    end
endmodule
