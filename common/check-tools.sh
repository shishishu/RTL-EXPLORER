#!/usr/bin/env bash
# Read-only check for the full open-source evaluation environment.
set -eu
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
failed=0
check() {
    local name=$1 output
    if ! command -v "$name" >/dev/null; then
        printf 'MISSING  %s\n' "$name"
        failed=1
    elif output=$("$@" 2>&1); then
        printf 'OK       %-15s %s\n' "$name" "${output%%$'\n'*}"
    else
        printf 'ERROR    %s: %s\n' "$name" "${output%%$'\n'*}"
        failed=1
    fi
}
check bash --version
check python3 --version
check iverilog -V
check vvp -V
check yosys -V
check yowasp-yosys -V
check sta -version
lib=${RTL_OPT_DIR:-$root/../RTL-OPT}/Results/RTL-OPT_Yosys/nangate45.lib
if [[ -r $lib && -s $lib ]]; then
    digest=$(sha256sum "$lib")
    if [[ ${digest%% *} == 2efd0b32eb580e4e60e72fc0575bb3bc69aac907c91d908442e4ae6d7fe55895 ]]; then
        printf 'OK       Nangate45       %s\n' "$lib"
    else
        printf 'DIFF     Nangate45 SHA-256 differs from the reference: %s\n' "$digest"
        failed=1
    fi
else
    printf 'MISSING  %s (see common/README.md)\n' "$lib"
    failed=1
fi
exit "$failed"
