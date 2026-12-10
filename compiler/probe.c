/* Requirements: prove native compilation and zlib linkage from the compiler image.
 * Unknowns: actual rolling Ubuntu zlib/glibc ABI and static-link availability.
 * Follow-up: use production downstream projects after this basic proof.
 * Optimization: tiny self-contained runtime; no added package dependencies.
 * Risks/verification: require the original bytes after compression/decompression.
 */
#include <stdio.h>
#include <string.h>
#include <zlib.h>

int main(void) {
    const unsigned char input[] = "Compiler Image downstream build";
    unsigned char compressed[256], output[sizeof input];
    uLongf compressed_size = sizeof compressed;
    uLongf output_size = sizeof output;
    if (compress2(compressed, &compressed_size, input, sizeof input,
                  Z_BEST_COMPRESSION) != Z_OK ||
        uncompress(output, &output_size, compressed, compressed_size) != Z_OK ||
        output_size != sizeof input || memcmp(input, output, sizeof input) != 0)
        return 1;
    printf("PASS: compiler downstream image; zlib=%s\n", zlibVersion());
    return 0;
}
