#include <stdio.h>
#include <zlib.h>

int main(void) {
    Bytef buf[4096];
    for (size_t i = 0; i < sizeof buf; i++) {
        buf[i] = (Bytef)(i * 37 + 17);
    }

    uLong crc = 0;
    for (int i = 0; i < 1024; i++) {
        crc = crc32(crc, buf, sizeof buf);
    }
    printf("%lu\n", crc);
    return 0;
}
