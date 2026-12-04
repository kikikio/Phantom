import argparse
import json
import re
import subprocess
from pathlib import Path
from budget import allocation


def load_config(path):
    config = json.loads(Path(path).read_text())
    bounds = {
        "width": (1, 32), "threshold": (0, 4294967295),
        "input_port": (0, 510), "forward_port": (0, 510),
        "export_port": (0, 510), "recirculation_port": (0, 510),
        "epoch_us": (1, 1000000000), "input_packets_per_second": (1, 1000000000),
        "maximum_frame_bytes": (27, 65535), "recirculation_bandwidth_bps": (1, 10**12),
        "recirculation_buffer_bytes": (1, 10**12), "export_bandwidth_bps": (1, 10**12),
    }
    for name, (low, high) in bounds.items():
        if type(config.get(name)) is not int or not low <= config[name] <= high:
            raise ValueError(f"invalid {name}")
    ports = [config[name] for name in ("input_port", "forward_port", "export_port", "recirculation_port")]
    if len(set(ports)) != len(ports):
        raise ValueError("ports must be distinct")
    if config.get("operation") not in ("add", "conditional_reset"):
        raise ValueError("unsupported operation")
    allocation(config)
    return config


def settings_command(config, enabled):
    operation = 0 if config["operation"] == "add" else 1
    values = [config["width"], operation, config["threshold"], config["export_port"],
              config["recirculation_port"], int(enabled), allocation(config)["export_interval_us"]]
    return "table_set_default PhantomIngress.settings PhantomIngress.configure " + " ".join(map(str, values))


def run_cli(commands, port, executable="simple_switch_CLI"):
    result = subprocess.run([executable, "--thrift-port", str(port)],
                            input="\n".join(commands) + "\n", text=True,
                            capture_output=True, timeout=30)
    if result.returncode or re.search(r"Error|Invalid|Traceback|Exception", result.stdout + result.stderr):
        raise RuntimeError(result.stdout + result.stderr)
    return result.stdout


def configure(config, port, executable="simple_switch_CLI"):
    plan = allocation(config)
    commands = [settings_command(config, False),
                f"set_queue_depth {plan['clone_queue_packets']} {config['recirculation_port']}",
                f"set_queue_rate {plan['clone_passes_per_second']} {config['recirculation_port']}",
                f"set_queue_depth {plan['loop_queue_packets']} {config['export_port']}",
                f"set_queue_rate {plan['loop_passes_per_second']} {config['export_port']}",
                f"mirroring_add 100 {config['recirculation_port']}",
                f"table_add PhantomIngress.forwarding PhantomIngress.forward {config['input_port']} => {config['forward_port']}"]
    return run_cli(commands, port, executable)


def register_values(text, name, index=None):
    suffix = "" if index is None else r"\[" + str(index) + r"\]"
    match = re.search(re.escape(name) + suffix + r"\s*=\s*([\d,\s]+)", text)
    if not match:
        raise RuntimeError("register missing: " + name)
    return [int(value.strip()) for value in match.group(1).strip().split(",")]


def snapshot(config, port, executable="simple_switch_CLI", previous_end=0):
    text = run_cli(["counter_read PhantomIngress.records 0",
                    "register_read PhantomIngress.generation_clock 0",
                    "register_read PhantomIngress.physical",
                    "counter_read PhantomIngress.records 0"], port, executable)
    counts = [int(value) for value in re.findall(r"(\d+) packets", text)]
    if len(counts) != 2 or counts[0] != counts[1]:
        raise RuntimeError("traffic crossed the snapshot boundary")
    end = max(register_values(text, "PhantomIngress.generation_clock", 0)[0] + 1, previous_end + 1)
    physical = register_values(text, "PhantomIngress.physical")[:config["width"]]
    if len(physical) != config["width"]:
        raise RuntimeError("incomplete physical snapshot")
    return {"epoch_end": end, "total_updates": counts[0], "values": physical}


def reset_physical(expected_updates, port, executable="simple_switch_CLI"):
    before = run_cli(["counter_read PhantomIngress.records 0"], port, executable)
    counts = [int(value) for value in re.findall(r"(\d+) packets", before)]
    if counts != [expected_updates]:
        raise RuntimeError("traffic crossed the reset boundary")
    text = run_cli(["register_reset PhantomIngress.physical",
                    "register_read PhantomIngress.physical",
                    "counter_read PhantomIngress.records 0"], port, executable)
    counts = [int(value) for value in re.findall(r"(\d+) packets", text)]
    if counts != [expected_updates] or any(register_values(text, "PhantomIngress.physical")):
        raise RuntimeError("physical reset failed or traffic crossed the reset boundary")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("config")
    parser.add_argument("action", choices=["configure", "enable", "pause", "snapshot", "reset", "stats", "arrays", "budget"])
    parser.add_argument("--previous-end", type=int, default=0)
    parser.add_argument("--expected-updates", type=int)
    parser.add_argument("--thrift-port", type=int, default=9090)
    parser.add_argument("--cli", default="simple_switch_CLI")
    args = parser.parse_args()
    config = load_config(args.config)
    if args.action == "budget":
        print(json.dumps(allocation(config)))
    elif args.action == "arrays":
        print(f"1 {config['width']} {config['operation']}")
    elif args.action == "configure":
        print(configure(config, args.thrift_port, args.cli), end="")
    elif args.action in ("enable", "pause"):
        print(run_cli([settings_command(config, args.action == "enable")], args.thrift_port, args.cli), end="")
    elif args.action == "stats":
        print(run_cli(["counter_read PhantomIngress.records 0", "counter_read PhantomEgress.records 0", "counter_read PhantomEgress.records 1"], args.thrift_port, args.cli), end="")
    elif args.action == "reset":
        if args.expected_updates is None:
            parser.error("reset needs --expected-updates")
        reset_physical(args.expected_updates, args.thrift_port, args.cli)
    else:
        print(json.dumps(snapshot(config, args.thrift_port, args.cli, args.previous_end)))


if __name__ == "__main__":
    main()
