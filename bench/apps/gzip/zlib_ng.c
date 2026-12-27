/* Gzip benchmark adapter for zlib-ng built with ZLIB_COMPAT disabled. */
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <inttypes.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#include <zlib-ng.h>

static bool encode(FILE *input, FILE *output, int level) {
    uint8_t plain[65536], compressed[65536];
    zng_stream stream = {0};
    if (zng_deflateInit2(&stream, level, Z_DEFLATED, 31, 8, Z_DEFAULT_STRATEGY) != Z_OK)
        return false;

    bool complete = false;
    for (;;) {
        const size_t bytes = fread(plain, 1, sizeof(plain), input);
        if (ferror(input))
            break;
        const int flush = feof(input) ? Z_FINISH : Z_NO_FLUSH;
        stream.next_in = plain;
        stream.avail_in = (uint32_t)bytes;
        do {
            stream.next_out = compressed;
            stream.avail_out = sizeof(compressed);
            const int status = zng_deflate(&stream, flush);
            // A drained Z_NO_FLUSH call can ask for more input without emitting bytes.
            if (status == Z_BUF_ERROR && flush == Z_NO_FLUSH && stream.avail_in == 0)
                break;
            if (status != Z_OK && status != Z_STREAM_END)
                goto done;
            const size_t written = sizeof(compressed) - stream.avail_out;
            if (fwrite(compressed, 1, written, output) != written)
                goto done;
            if (status == Z_STREAM_END) {
                complete = true;
                goto done;
            }
        } while (stream.avail_in != 0 || stream.avail_out == 0 || flush == Z_FINISH);
    }
done:
    return zng_deflateEnd(&stream) == Z_OK && complete;
}

static bool decode(FILE *input, FILE *output, uint64_t remaining) {
    uint8_t compressed[65536], plain[65536];
    zng_stream stream = {0};
    if (zng_inflateInit2(&stream, 31) != Z_OK)
        return false;

    bool at_member_end = false, at_eof = false, complete = false;
    for (;;) {
        if (stream.avail_in == 0 && !at_eof) {
            const size_t bytes = fread(compressed, 1, sizeof(compressed), input);
            if (ferror(input))
                break;
            stream.next_in = compressed;
            stream.avail_in = (uint32_t)bytes;
            at_eof = feof(input);
        }
        if (at_member_end) {
            if (stream.avail_in == 0 && at_eof) {
                complete = true;
                break;
            }
            const uint8_t *next = stream.next_in;
            const uint32_t available = stream.avail_in;
            if (zng_inflateReset(&stream) != Z_OK)
                break;
            stream.next_in = next;
            stream.avail_in = available;
        }
        const uint32_t before = stream.avail_in;
        // One extra byte distinguishes a full limit from trailers and empty members.
        const uint32_t capacity = remaining < sizeof(plain) ? (uint32_t)remaining + 1 : sizeof(plain);
        stream.next_out = plain;
        stream.avail_out = capacity;
        const int status = zng_inflate(&stream, Z_NO_FLUSH);
        if (status != Z_OK && status != Z_STREAM_END)
            break;
        const size_t decoded = capacity - stream.avail_out;
        if (decoded > remaining || fwrite(plain, 1, decoded, output) != decoded)
            break;
        remaining -= decoded;
        at_member_end = status == Z_STREAM_END;
        if (!at_member_end && decoded == 0 && before == stream.avail_in)
            break;
    }
    return zng_inflateEnd(&stream) == Z_OK && complete;
}

static bool parse_number(const char *argument, uint64_t *number) {
    if (*argument < '0' || *argument > '9')
        return false;
    char *end;
    errno = 0;
    const uintmax_t value = strtoumax(argument, &end, 10);
    if (errno || *end || value > UINT64_MAX)
        return false;
    *number = (uint64_t)value;
    return true;
}

static FILE *open_stage(char *path) {
    const int fd = mkstemp(path);
    if (fd < 0)
        return NULL;
    FILE *file = fdopen(fd, "wb");
    if (!file) {
        const int error = errno;
        close(fd);
        unlink(path);
        errno = error;
    }
    return file;
}

int main(int argc, char **argv) {
    if (argc == 2 && strcmp(argv[1], "--version") == 0) {
        puts(zlibng_version());
        return 0;
    }
    const bool decompress = argc > 1 && strcmp(argv[1], "-d") == 0;
    const int first = decompress ? 2 : 1;
    uint64_t option;
    if (argc != first + 3 || !parse_number(argv[first + 2], &option) || (!decompress && (option < 1 || option > 9))) {
        fputs("usage: zlib-ng INPUT OUTPUT LEVEL or zlib-ng -d INPUT OUTPUT MAX_BYTES\n", stderr);
        return 2;
    }
    FILE *input = fopen(argv[first], "rb");
    if (!input) {
        perror("zlib-ng input");
        return 1;
    }
    const char *target = argv[first + 1];
    struct stat input_stat, output_stat;
    if (fstat(fileno(input), &input_stat) != 0 ||
        (stat(target, &output_stat) == 0 && input_stat.st_dev == output_stat.st_dev &&
         input_stat.st_ino == output_stat.st_ino)) {
        fputs("zlib-ng: cannot stat input or output aliases input\n", stderr);
        fclose(input);
        return 1;
    }
    const size_t stage_size = strlen(target) + sizeof(".XXXXXX");
    char *stage = malloc(stage_size);
    if (!stage) {
        perror("zlib-ng staging path");
        fclose(input);
        return 1;
    }
    snprintf(stage, stage_size, "%s.XXXXXX", target);
    FILE *output = open_stage(stage);
    if (!output) {
        perror("zlib-ng staging file");
        fclose(input);
        free(stage);
        return 1;
    }
    bool complete = decompress ? decode(input, output, option) : encode(input, output, (int)option);
    if (fclose(output) != 0)
        complete = false;
    if (fclose(input) != 0)
        complete = false;
    if (complete && rename(stage, target) != 0)
        complete = false;
    if (!complete) {
        unlink(stage);
        fputs(decompress ? "zlib-ng: decode or publication failed\n"
                         : "zlib-ng: encode or publication failed\n", stderr);
    }
    free(stage);
    return complete ? 0 : 1;
}
