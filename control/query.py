import argparse
import csv
import ipaddress
import json
import zlib
from pathlib import Path


def indices(source, destination, width):
    key = ipaddress.IPv4Address(source).packed + ipaddress.IPv4Address(destination).packed
    return zlib.crc32(key) % width, zlib.crc32(key + b"\x01") % width


def estimate(source, destination, physical, virtual):
    if not physical or len(physical) != len(virtual):
        raise ValueError("physical and virtual arrays must have the same nonzero width")
    first, second = indices(source, destination, len(physical))
    return min(physical[first], virtual[second])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("physical")
    parser.add_argument("virtual")
    parser.add_argument("source")
    parser.add_argument("destination")
    args = parser.parse_args()
    physical_input = json.loads(Path(args.physical).read_text())
    physical = physical_input["values"]
    with open(args.virtual, newline="") as stream:
        rows = list(csv.DictReader(stream))
    if not rows:
        raise ValueError("empty virtual snapshot")
    last = max(int(row["epoch_end"]) for row in rows)
    if physical_input["epoch_end"] != last:
        raise ValueError("physical and virtual epochs differ")
    selected = {int(row["index"]): int(row["value"]) for row in rows
                if int(row["epoch_end"]) == last and int(row["array"]) == 1}
    if set(selected) != set(range(len(physical))):
        raise ValueError("incomplete virtual snapshot")
    virtual = [selected[index] for index in range(len(physical))]
    print(estimate(args.source, args.destination, physical, virtual))


if __name__ == "__main__":
    main()
