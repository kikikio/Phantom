#include <core.p4>
#include <v1model.p4>

const bit<16> TYPE_IPV4 = 0x0800;
const bit<16> TYPE_UPDATE = 0x88b5;
const bit<32> CLONE_SESSION = 100;
const bit<32> INGRESS_CLONE = 1;
const bit<32> RECIRCULATED = 4;
const bit<32> MAX_REGISTERS = 32;

header ethernet_t {
    bit<48> dst;
    bit<48> src;
    bit<16> ether_type;
}

header ipv4_t {
    bit<4> version;
    bit<4> ihl;
    bit<8> diffserv;
    bit<16> total_length;
    bit<16> identification;
    bit<3> flags;
    bit<13> fragment_offset;
    bit<8> ttl;
    bit<8> protocol;
    bit<16> checksum;
    bit<32> src;
    bit<32> dst;
}

header update_t {
    bit<8> array;
    bit<32> index;
    bit<32> operand;
    bit<32> timestamp;
}

struct headers_t {
    ethernet_t ethernet;
    ipv4_t ipv4;
    update_t update;
}

struct metadata_t {
    @field_list(1) bit<32> index;
    @field_list(1) bit<32> operand;
    @field_list(1) bit<32> timestamp;
    bit<32> width;
    bit<32> physical_index;
    bit<32> value;
    bit<32> threshold;
    bit<2> operation;
    bit<32> export_interval_us;
    bit<48> clock;
    bit<48> previous;
    bit<48> gap;
    bit<48> minimum_gap;
    bit<1> export_ready;
    bit<9> export_port;
    bit<9> recirculation_port;
    bit<1> export_enabled;
    @field_list(0) bit<1> recirculate_record;
}

parser PhantomParser(packet_in packet, out headers_t hdr, inout metadata_t meta,
              inout standard_metadata_t standard_metadata) {
    state start {
        packet.extract(hdr.ethernet);
        transition select(hdr.ethernet.ether_type) {
            TYPE_IPV4: ipv4;
            TYPE_UPDATE: update;
            default: accept;
        }
    }
    state ipv4 {
        packet.extract(hdr.ipv4);
        transition accept;
    }
    state update {
        packet.extract(hdr.update);
        transition accept;
    }
}

control PhantomVerifyChecksum(inout headers_t hdr, inout metadata_t meta) {
    apply { }
}

control PhantomIngress(inout headers_t hdr, inout metadata_t meta,
                inout standard_metadata_t standard_metadata) {
    register<bit<32>>(MAX_REGISTERS) physical;
    register<bit<48>>(1) generation_clock;
    counter(1, CounterType.packets) records;

    action configure(bit<32> width, bit<2> operation, bit<32> threshold,
                     bit<9> export_port, bit<9> recirculation_port,
                     bit<1> export_enabled, bit<32> export_interval_us) {
        meta.width = width;
        meta.operation = operation;
        meta.threshold = threshold;
        meta.export_port = export_port;
        meta.recirculation_port = recirculation_port;
        meta.export_enabled = export_enabled;
        meta.export_interval_us = export_interval_us;
    }

    action forward(bit<9> port) {
        standard_metadata.egress_spec = port;
    }

    action drop() {
        mark_to_drop(standard_metadata);
    }

    table settings {
        actions = { configure; }
        default_action = configure(32, 0, 100, 2, 3, 0, 2000);
        size = 1;
    }

    table forwarding {
        key = { standard_metadata.ingress_port: exact; }
        actions = { forward; drop; }
        default_action = drop();
        size = 16;
    }

    apply {
        meta.recirculate_record = 0;
        settings.apply();
        if (standard_metadata.parser_error != error.NoError ||
            meta.width == 0 || meta.width > MAX_REGISTERS || meta.operation > 1) {
            mark_to_drop(standard_metadata);
        } else if (hdr.update.isValid()) {
            if (standard_metadata.instance_type != RECIRCULATED) {
                mark_to_drop(standard_metadata);
            } else {
                standard_metadata.egress_spec = meta.export_port;
            }
        } else if (hdr.ipv4.isValid() && hdr.ipv4.version == 4 && hdr.ipv4.ihl == 5) {
            forwarding.apply();
            if (standard_metadata.egress_spec != 511) {
                hash(meta.physical_index, HashAlgorithm.crc32, 32w0,
                     {hdr.ipv4.src, hdr.ipv4.dst}, meta.width);
                hash(meta.index, HashAlgorithm.crc32, 32w0,
                     {hdr.ipv4.src, hdr.ipv4.dst, 8w1}, meta.width);
                @atomic {
                    physical.read(meta.value, meta.physical_index);
                    if (meta.operation == 0) {
                        meta.value = meta.value + 1;
                    } else if (meta.value > meta.threshold) {
                        meta.value = 0;
                    } else {
                        meta.value = meta.value + 1;
                    }
                    physical.write(meta.physical_index, meta.value);
                }
                meta.operand = meta.operation == 0 ? 32w1 : meta.threshold;
                @atomic {
                    generation_clock.read(meta.previous, 0);
                    meta.clock = standard_metadata.ingress_global_timestamp;
                    if (meta.clock <= meta.previous) {
                        meta.clock = meta.previous + 1;
                    }
                    generation_clock.write(0, meta.clock);
                    meta.timestamp = (bit<32>) meta.clock;
                }
                records.count(0);
                clone_preserving_field_list(CloneType.I2E, CLONE_SESSION, 1);
            }
        } else {
            mark_to_drop(standard_metadata);
        }
    }
}

control PhantomEgress(inout headers_t hdr, inout metadata_t meta,
               inout standard_metadata_t standard_metadata) {
    register<bit<48>>(2) export_timer;
    counter(2, CounterType.packets) records;
    apply {
        if (standard_metadata.instance_type == INGRESS_CLONE) {
            hdr.ipv4.setInvalid();
            hdr.update.setValid();
            hdr.ethernet.ether_type = TYPE_UPDATE;
            hdr.update.array = 1;
            hdr.update.index = meta.index;
            hdr.update.operand = meta.operand;
            hdr.update.timestamp = meta.timestamp;
            recirculate_preserving_field_list(0);
        } else if (hdr.update.isValid()) {
            meta.export_ready = 0;
            if (meta.export_enabled == 1) {
                @atomic {
                    export_timer.read(meta.previous, 0);
                    meta.clock = standard_metadata.egress_global_timestamp;
                    meta.gap = meta.clock - meta.previous;
                    if (meta.gap >= (bit<48>) meta.export_interval_us) {
                        meta.export_ready = 1;
                        export_timer.write(0, meta.clock);
                        if (meta.previous != 0) {
                            export_timer.read(meta.minimum_gap, 1);
                            if (meta.minimum_gap == 0 || meta.gap < meta.minimum_gap) {
                                export_timer.write(1, meta.gap);
                            }
                        }
                    }
                }
            }
            if (meta.export_ready == 1) {
                records.count(1);
            } else {
                records.count(0);
                recirculate_preserving_field_list(0);
            }
        }
        if (hdr.update.isValid()) {
            truncate(27);
        }
    }
}

control PhantomComputeChecksum(inout headers_t hdr, inout metadata_t meta) {
    apply { }
}

control PhantomDeparser(packet_out packet, in headers_t hdr) {
    apply {
        packet.emit(hdr.ethernet);
        packet.emit(hdr.ipv4);
        packet.emit(hdr.update);
    }
}

V1Switch(PhantomParser(), PhantomVerifyChecksum(), PhantomIngress(), PhantomEgress(), PhantomComputeChecksum(), PhantomDeparser()) main;
