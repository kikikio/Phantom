import math


def allocation(config):
    required = math.ceil(config["input_packets_per_second"] * config["epoch_us"] / 1000000)
    slots = config["recirculation_buffer_bytes"] // config["maximum_frame_bytes"]
    recirculation_rate = config["recirculation_bandwidth_bps"] // (8 * config["maximum_frame_bytes"])
    interval = math.ceil(27 * 8 * 1000000 / config["export_bandwidth_bps"])
    export_capacity = config["epoch_us"] // interval
    if required >= slots:
        raise ValueError("buffer budget cannot retain one epoch of updates")
    if required > export_capacity:
        raise ValueError("export budget cannot drain one epoch of updates")
    clone_rate = 2 * config["input_packets_per_second"]
    loop_rate = recirculation_rate - clone_rate
    if loop_rate < config["input_packets_per_second"]:
        raise ValueError("recirculation budget has insufficient headroom")
    if not 1 <= interval <= 4294967295:
        raise ValueError("export interval is out of range")
    if not 1 <= slots <= 65536:
        raise ValueError("recirculation queue size is out of range")
    clone_slots = min(max(1, slots // 8), slots - required)
    return {"updates_per_epoch": required, "queue_packets": slots,
            "clone_queue_packets": clone_slots, "loop_queue_packets": slots - clone_slots,
            "clone_passes_per_second": clone_rate, "loop_passes_per_second": loop_rate,
            "allocated_buffer_bytes": slots * config["maximum_frame_bytes"],
            "allocated_recirculation_bps": (clone_rate + loop_rate) * 8 * config["maximum_frame_bytes"],
            "recirculation_passes_per_second": recirculation_rate,
            "export_interval_us": interval, "export_capacity_per_epoch": export_capacity}
