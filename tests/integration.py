import argparse
import collections
import csv
import json
import os
import re
import selectors
import select
import socket
import struct
import subprocess
import sys
import time
import random
import copy
from pathlib import Path

from scapy.all import Ether, IP, UDP, Raw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "control"))
from agent import configure, load_config, run_cli, settings_command, register_values, snapshot, reset_physical
from query import estimate, indices
from budget import allocation


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def run(*command):
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout


def counter(port, index):
    name, slot = ("PhantomIngress.records", 0) if index == 0 else ("PhantomEgress.records", index - 1)
    text = run_cli([f"counter_read {name} {slot}"], port)
    match = re.search(r"(\d+) packets", text)
    require(match is not None, "counter missing: " + text)
    return int(match.group(1))


def receive(selector, packets, duration):
    deadline = time.monotonic() + duration
    while time.monotonic() < deadline:
        for key, _ in selector.select(min(0.01, max(0, deadline - time.monotonic()))):
            while True:
                try:
                    frame, address = key.fileobj.recvfrom(65536)
                    expected_type = b"\x08\x00" if key.data == 1 else b"\x88\xb5"
                    if address[2] != socket.PACKET_OUTGOING and frame[12:14] == expected_type:
                        packets[key.data].append((time.monotonic(), frame))
                except BlockingIOError:
                    break


def budget_checks(config):
    plan = allocation(config)
    require(plan["clone_queue_packets"] + plan["loop_queue_packets"] == plan["queue_packets"], "queue allocation differs")
    require(plan["allocated_buffer_bytes"] <= config["recirculation_buffer_bytes"], "total buffer exceeds budget")
    require(plan["allocated_recirculation_bps"] <= config["recirculation_bandwidth_bps"], "total rate exceeds budget")
    rejected = []
    for name, value in [("export_bandwidth_bps", plan["updates_per_epoch"] * 27 * 8 * 1000000 // config["epoch_us"] - 1),
                        ("recirculation_buffer_bytes", plan["updates_per_epoch"] * config["maximum_frame_bytes"]),
                        ("recirculation_bandwidth_bps", 3 * config["input_packets_per_second"] * 8 * config["maximum_frame_bytes"] - 1)]:
        invalid = copy.deepcopy(config)
        invalid[name] = value
        try:
            allocation(invalid)
        except ValueError:
            rejected.append(name)
        else:
            raise RuntimeError("infeasible budget was accepted: " + name)
    return rejected


def exercise(config_path, build, output, near_budget=False):
    config = load_config(config_path)
    if near_budget:
        config["recirculation_buffer_bytes"] = 416 * config["maximum_frame_bytes"]
        config["recirculation_bandwidth_bps"] = 3200 * 8 * config["maximum_frame_bytes"]
    plan = allocation(config)
    rejected = budget_checks(config)
    case = output / (config["operation"] + ("_near_budget" if near_budget else ""))
    case.mkdir(parents=True, exist_ok=True)
    (case / "config.json").write_text(json.dumps(config, indent=2))
    port = 19090
    sockets = []
    process = None
    handler = None
    selector = selectors.DefaultSelector()
    packets = {1: [], 2: []}
    sent = []
    expected_records = collections.Counter()
    previous_end = 0
    epoch_results = []
    random_source = random.Random(7)
    addresses = random_source.sample(range(1, 65535), 48)
    flows = [(f"10.2.{number // 256}.{number % 256}", "10.1.0.1") for number in addresses]
    with (case / "switch.log").open("w") as log, (case / "handler.log").open("w") as handler_log:
        try:
            for number in range(3):
                run("ip", "link", "add", f"phs{number}", "type", "veth", "peer", "name", f"php{number}")
                run("ip", "link", "set", f"phs{number}", "up")
                run("ip", "link", "set", f"php{number}", "up")
                interface = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
                interface.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
                interface.bind((f"php{number}", 0))
                interface.setblocking(False)
                sockets.append(interface)
                if number:
                    selector.register(interface, selectors.EVENT_READ, number)
            process = subprocess.Popen([
                "simple_switch", "-i", "0@phs0", "-i", "1@phs1", "-i", "2@phs2",
                "--thrift-port", str(port), "--device-id", "76", "--notifications-addr",
                "ipc://" + str(case / "notifications.ipc"), "--log-console", "-L", "warn",
                str(build / "phantom.json")], stdout=log, stderr=subprocess.STDOUT)
            for _ in range(200):
                require(process.poll() is None, "switch terminated")
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                        break
                except OSError:
                    time.sleep(0.05)
            else:
                raise RuntimeError("switch did not start")
            configure(config, port)
            handler = subprocess.Popen([str(build / "live_handler"), "php2", str(config["width"]),
                                        config["operation"], str(case)], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=handler_log, text=True, bufsize=1)
            ready, _, _ = select.select([handler.stdout], [], [], 5)
            require(bool(ready) and handler.stdout.readline().strip() == "ready", "live handler did not start")
            for epoch in range(1, 5):
                started = time.monotonic()
                physical_reference = [0] * config["width"]
                virtual_reference = [0] * config["width"]
                truth = collections.Counter()
                if epoch == 2:
                    sequence = []
                elif epoch == 4:
                    sequence = [flows[index % len(flows)] for index in range(plan["updates_per_epoch"])]
                elif config["operation"] == "add":
                    if epoch == 1:
                        sequence = [flow for index, flow in enumerate(flows) for _ in range(1 + index % 3)] + [flows[0]] * 24
                    else:
                        sequence = [flow for index, flow in enumerate(flows) for _ in range(1 + (index + 1) % 4)] + [flows[1]] * 36
                    random.Random(epoch).shuffle(sequence)
                else:
                    sequence = [flows[0]] * 120 + [flows[1]] * 25 if epoch == 1 else [flows[1]] * 40 + [flows[2]] * 25
                require(len(sequence) <= plan["updates_per_epoch"], "epoch exceeds input budget")
                for number, (source, destination) in enumerate(sequence):
                    frame = bytes(Ether(src="02:00:00:00:00:01", dst="02:00:00:00:00:02") /
                                  IP(src=source, dst=destination, id=len(sent)) /
                                  UDP(sport=1000, dport=2000) / Raw(struct.pack(">I", len(sent)) + bytes(24)))
                    require(len(frame) <= config["maximum_frame_bytes"], "frame exceeds budget assumption")
                    sent.append(frame)
                    first, second = indices(source, destination, config["width"])
                    operand = 1 if config["operation"] == "add" else config["threshold"]
                    expected_records[(1, second, operand)] += 1
                    truth[(source, destination)] += 1
                    for array, index in [(physical_reference, first), (virtual_reference, second)]:
                        array[index] = array[index] + 1 if config["operation"] == "add" or array[index] <= operand else 0
                    sockets[0].send(frame)
                    receive(selector, packets, 1 / config["input_packets_per_second"])
                forwarding_deadline = time.monotonic() + 10
                while len(packets[1]) < len(sent) and time.monotonic() < forwarding_deadline:
                    receive(selector, packets, 0.02)
                require(collections.Counter(frame for _, frame in packets[1]) == collections.Counter(sent), "forwarded packets differ")
                if epoch == 1:
                    held = counter(port, 1)
                    require(held > 0 and counter(port, 2) == 0 and not packets[2], "export pause failed")
                    run_cli([settings_command(config, True)], port)
                remaining = config["epoch_us"] / 1000000 - (time.monotonic() - started)
                if remaining > 0:
                    receive(selector, packets, remaining)
                snapshot_data = snapshot(config, port, previous_end=previous_end)
                require(snapshot_data["total_updates"] == len(sent), "snapshot update count differs")
                end, physical = snapshot_data["epoch_end"], snapshot_data["values"]
                require(end > previous_end, "epoch boundary did not advance")
                previous_end = end
                require(physical == physical_reference, "physical epoch state differs")
                handler.stdin.write(f"close {end} {len(sent)}\n")
                handler.stdin.flush()
                deadline = time.monotonic() + 12
                while True:
                    require(handler.poll() is None, "live handler terminated; see handler.log")
                    ready, _, _ = select.select([handler.stdout], [], [], 0)
                    if ready:
                        reply = handler.stdout.readline().strip()
                        require(reply == f"closed {end} {len(sent)}", "unexpected handler reply: " + reply)
                        break
                    require(time.monotonic() < deadline, "epoch close timed out")
                    receive(selector, packets, 0.01)
                virtual_file = case / f"epoch-{end}.csv"
                with virtual_file.open(newline="") as stream:
                    rows = list(csv.DictReader(stream))
                restored = [int(row["value"]) for row in rows]
                require(restored == virtual_reference, "virtual epoch state differs")
                physical_file = case / f"physical-{end}.json"
                physical_file.write_text(json.dumps({"epoch_end": end, "values": physical}))
                result = {"epoch": epoch, "epoch_end": end, "packets_in_epoch": len(sequence),
                          "total_packets": len(sent), "virtual_register_mismatches": 0,
                          "physical_register_mismatches": 0, "closed_before_next_epoch": True,
                          "physical_sum": sum(physical), "virtual_sum": sum(restored),
                          "empty_epoch_zero": not any(physical + restored) if not sequence else None}
                if config["operation"] == "add" and sequence:
                    measurements = []
                    for flow, exact in truth.items():
                        first, second = indices(*flow, config["width"])
                        baseline = physical[first]
                        phantom = estimate(*flow, physical, restored)
                        optimal = min(physical_reference[first], virtual_reference[second])
                        require(phantom == optimal, "Phantom differs from Optimal")
                        measurements.append({"source": flow[0], "destination": flow[1], "true": exact,
                                             "without_phantom": baseline, "phantom": phantom, "optimal": optimal})
                    errors = {name: sum(abs(row[name] - row["true"]) / row["true"] for row in measurements) / len(measurements)
                              for name in ("without_phantom", "phantom", "optimal")}
                    require(errors["phantom"] < errors["without_phantom"], "no accuracy gain on collision workload")
                    (case / f"queries-{epoch}.json").write_text(json.dumps(measurements, indent=2))
                    result["are"] = errors
                    result["are_reduction_percent"] = 100 * (1 - errors["phantom"] / errors["without_phantom"])
                    cli_value = run(sys.executable, str(ROOT / "control/query.py"), str(physical_file), str(virtual_file), *flows[0])
                    require(int(cli_value) == next(row["phantom"] for row in measurements if row["source"] == flows[0][0] and row["destination"] == flows[0][1]), "query command differs")
                reset_physical(len(sent), port)
                result["physical_reset_verified"] = True
                epoch_results.append(result)
                print(json.dumps(result), flush=True)
            receive(selector, packets, 0.1)
            handler.stdin.write("quit\n")
            handler.stdin.flush()
            receiver_output, _ = handler.communicate(timeout=5)
            require(handler.returncode == 0, "live handler failed")
            require(len(packets[2]) == len(sent), "update export count differs")
            wire = b"".join(frame[14:27] for _, frame in packets[2])
            require((case / "updates.bin").read_bytes() == wire, "live receiver differs from capture")
            observed = collections.Counter()
            for offset in range(0, len(wire), 13):
                array, index, operand, timestamp = struct.unpack(">BIII", wire[offset:offset + 13])
                observed[(array, index, operand)] += 1
            require(observed == expected_records, "exported updates differ")
            minimum_gap = register_values(run_cli(["register_read PhantomEgress.export_timer 1"], port),
                                          "PhantomEgress.export_timer", 1)[0]
            require(minimum_gap >= plan["export_interval_us"], "export interval violated")
            report = {"operation": config["operation"], "case": case.name, "near_budget": near_budget, "packets": len(sent), "forwarded_unchanged": len(packets[1]),
                      "updates_exported": counter(port, 2), "epoch_count": len(epoch_results), "epochs": epoch_results,
                      "recirculation_passes_while_paused": held, "configured_interval_us": plan["export_interval_us"],
                      "minimum_export_interval_us": minimum_gap, "budget_plan": plan, "rejected_budgets": rejected,
                      "server_summary": receiver_output.strip(), "status": "PASS"}
            require(report["updates_exported"] == len(sent), "export counter differs")
            (case / "result.json").write_text(json.dumps(report, indent=2) + "\n")
            return report
        finally:
            for child in (handler, process):
                if child is not None and child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait()
            notification = case / "notifications.ipc"
            if notification.is_socket():
                notification.unlink()
            selector.close()
            for interface in sockets:
                interface.close()
            for number in range(3):
                subprocess.run(["ip", "link", "del", f"phs{number}"], capture_output=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--build", type=Path, default=ROOT / "build")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    require(os.geteuid() == 0, "run in an isolated network namespace with root permissions")
    require(os.readlink("/proc/self/ns/net") != os.readlink("/proc/1/ns/net"), "use unshare --net")
    run("ip", "link", "set", "lo", "up")
    args.output.mkdir(parents=True, exist_ok=True)
    reports = [exercise(ROOT / "config" / name, args.build.resolve(), args.output.resolve())
               for name in ("cm.json", "conditional.json")]
    reports.extend(exercise(ROOT / "config" / name, args.build.resolve(), args.output.resolve(), True)
                   for name in ("cm.json", "conditional.json"))
    (args.output / "results.json").write_text(json.dumps(reports, indent=2) + "\n")


if __name__ == "__main__":
    main()
