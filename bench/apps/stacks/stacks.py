import sys


def main():
    own = {}
    with open(sys.argv[1], "rb") as profile:
        for line in profile:
            path, count = line.rsplit(b" ", 1)
            own[path] = own.get(path, 0) + int(count)

    # Expand each distinct stack once, regardless of how often it was sampled.
    total = own.copy()
    for path, samples in own.items():
        while (end := path.rfind(b";")) >= 0:
            path = path[:end]
            total[path] = total.get(path, 0) + samples

    sys.stdout.buffer.writelines(
        b"%s\t%d\t%d\n" % (path, total[path], own.get(path, 0)) for path in sorted(total)
    )


if __name__ == "__main__":
    main()
