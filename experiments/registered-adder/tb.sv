`timescale 1ns/1ps
module tb;
    reg clk = 0;
    reg a, b;
    wire [1:0] c;
    reg [1:0] previous;
    adder dut (.clk(clk), .a(a), .b(b), .c(c));

    // Each call lasts 1 ns. Change inputs while clk is low.
    task check(input bit x, input bit y, input [1:0] expected);
        begin
            a = x;
            b = y;
            #0.4;
            $display("t=%0.1f ns   a=%b b=%b   before rising edge   c=%b", $realtime, a, b, c);
            if (c !== previous)
                $fatal(1, "c changed between rising edges, expected %b", previous);
            #0.1; clk = 1;
            #0.1; // Read after the nonblocking assignment has taken effect.
            $display("t=%0.1f ns   a=%b b=%b   after rising edge    c=%b", $realtime, a, b, c);
            if (c !== expected)
                $fatal(1, "a=%b b=%b expected=%b got=%b", a, b, expected, c);
            previous = expected;
            #0.4; clk = 0;
        end
    endtask

    initial begin
        $dumpfile("wave.vcd");
        $dumpvars(0, dut);
        previous = 2'bxx;  // No reset or initialization in this design.
        check(0, 0, 2'b00);
        check(0, 1, 2'b01);
        check(1, 1, 2'b10);
        check(1, 0, 2'b01);
        $display("PASS: 4 sums and pre-edge values");
        $finish;
    end
endmodule
