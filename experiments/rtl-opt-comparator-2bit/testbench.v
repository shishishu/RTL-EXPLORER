`timescale 1ns/1ps

module tb;
    reg [1:0] a, b;
    wire [2:0] baseline_flags, golden_flags;
    reg [255:0] transitions = 0;
    integer vector_count = 0;
    integer symbol, next_symbol;
    string vcd_path;

    comparator_2bit baseline (
        .A(a), .B(b), .gt(baseline_flags[2]), .eq(baseline_flags[1]), .lt(baseline_flags[0])
    );
    comparator_2bit_ref golden (
        .A(a), .B(b), .gt(golden_flags[2]), .eq(golden_flags[1]), .lt(golden_flags[0])
    );

    task apply_vector(input [3:0] vector);
        reg [2:0] expected;
        begin
            if (vector_count != 0)
                transitions[{a, b, vector}] = 1'b1;
            {a, b} = vector;
            expected = {a > b, a == b, a < b};
            #1;
            if (baseline_flags !== expected || golden_flags !== expected)
                $fatal(1, "A=%0d B=%0d expected=%b baseline=%b golden=%b",
                       a, b, expected, baseline_flags, golden_flags);
            vector_count = vector_count + 1;
        end
    endtask

    initial begin
        if ($value$plusargs("vcd=%s", vcd_path)) begin
            $dumpfile(vcd_path);
            $dumpvars(0, tb);
        end

        if ($test$plusargs("transition_sweep")) begin
            // Concatenate the length-one and length-two Lyndon words in order.
            // Closing the de Bruijn cycle visits every ordered pair once.
            for (symbol = 0; symbol < 16; symbol = symbol + 1) begin
                apply_vector(symbol[3:0]);
                for (next_symbol = symbol + 1; next_symbol < 16; next_symbol = next_symbol + 1) begin
                    apply_vector(symbol[3:0]);
                    apply_vector(next_symbol[3:0]);
                end
            end
            apply_vector(4'd0);
            if (vector_count != 257 || transitions !== {256{1'b1}})
                $fatal(1, "Expected each of the 256 directed input transitions once");
            $display("PASS: 256 directed input transitions, all three outputs checked for both designs");
        end else begin
            for (symbol = 0; symbol < 16; symbol = symbol + 1)
                apply_vector(symbol[3:0]);
            $display("PASS: 16 input pairs, all three outputs checked for both designs");
        end

        $finish;
    end
endmodule
