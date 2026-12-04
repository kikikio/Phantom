#include "handler.hpp"
#include <iostream>
#include <numeric>
#include <random>
#include <string>

void check(bool condition, const char* message) {
    if (!condition) throw std::runtime_error(message);
}

template<class F> void rejects(F function) {
    bool rejected = false;
    try { function(); } catch (const std::exception&) { rejected = true; }
    check(rejected, "invalid operation was accepted");
}

int main() {
    const phantom::Wire expected{3, 0x12, 0x34, 0x56, 0x78, 0x90, 0xab, 0xcd, 0xef, 0x10, 0x20, 0x30, 0x40};
    auto decoded = phantom::decode(expected);
    check(decoded.array == 3 && decoded.index == 0x12345678 &&
          decoded.operand == 0x90abcdef && decoded.timestamp == 0x10203040, "wire layout");
    check(phantom::encode(decoded) == expected, "wire round trip");

    phantom::Handler handler;
    handler.add_array(3, 16, phantom::Operation::Add);
    handler.add_array(4, 16, phantom::Operation::ConditionalReset);
    handler.ingest({3, 15, 1, 20});
    handler.ingest({3, 15, 96, 10});
    for (std::uint32_t i = 102; i != 0; --i) handler.ingest({4, 8, 100, i});
    check(handler.close_until(102) == 103, "epoch boundary");
    check(handler.snapshot(3)[15] == 97, "increment example");
    check(handler.snapshot(4)[8] == 101 && handler.pending() == 1, "conditional state before reset");
    check(handler.close_until(103) == 1 && handler.snapshot(4)[8] == 0, "conditional reset example");
    rejects([&] { handler.ingest({3, 15, 1, 102}); });
    rejects([&] { handler.ingest({3, 16, 1, 103}); });
    rejects([&] { handler.ingest({2, 0, 1, 103}); });
    rejects([&] { handler.close_until(102); });
    rejects([&] { handler.add_array(3, 16, phantom::Operation::Add); });
    rejects([&] { handler.add_array(5, 0, phantom::Operation::Add); });

    phantom::Handler ordered;
    ordered.add_array(0, 1, phantom::Operation::ConditionalReset);
    ordered.ingest({0, 0, 0, 2});
    ordered.ingest({0, 0, 100, 3});
    ordered.ingest({0, 0, 100, 1});
    ordered.close_until(4);
    check(ordered.snapshot(0)[0] == 1, "timestamp sorting changes conditional result");

    phantom::Handler bulk;
    bulk.add_array(0, 1024, phantom::Operation::Add);
    std::vector<std::uint32_t> reference(1024);
    std::vector<phantom::Update> updates;
    std::mt19937 generator(42);
    for (std::uint32_t i = 0; i < 100000; ++i) {
        auto index = static_cast<std::uint32_t>(generator() % 1024);
        auto operand = static_cast<std::uint32_t>(1 + generator() % 10);
        updates.push_back({0, index, operand, i});
        reference[index] += operand;
    }
    std::shuffle(updates.begin(), updates.end(), generator);
    for (const auto& update : updates) bulk.ingest(phantom::decode(phantom::encode(update)));
    for (std::uint64_t end = 1000; end <= 100000; end += 1000) bulk.close_until(end);
    check(bulk.snapshot(0) == reference && bulk.applied() == 100000 && bulk.pending() == 0,
          "shuffled update reconstruction");

    phantom::Handler wrap(0xffffff00);
    wrap.add_array(0, 1, phantom::Operation::Add);
    wrap.ingest({0, 0, 0xffffffff, 0xfffffffe});
    wrap.ingest({0, 0, 2, 0xffffffff});
    wrap.close_until(std::uint64_t{1} << 32);
    check(wrap.snapshot(0)[0] == 1, "32-bit counter wrap");
    wrap.ingest({0, 0, 1, 0});
    wrap.close_until((std::uint64_t{1} << 32) + 1);
    check(wrap.snapshot(0)[0] == 2, "timestamp wrap");
    phantom::Handler ordering(0xffffff00);
    ordering.add_array(1, 1, phantom::Operation::ConditionalReset);
    ordering.ingest({1, 0, 100, 0});
    ordering.ingest({1, 0, 0, 0xffffffff});
    ordering.close_until((std::uint64_t{1} << 32) + 1);
    check(ordering.snapshot(1)[0] == 2, "out-of-order timestamp wrap");
    phantom::Handler duplicate;
    duplicate.add_array(1, 1, phantom::Operation::ConditionalReset);
    duplicate.ingest({1, 0, 0, 10});
    rejects([&] { duplicate.ingest({1, 0, 100, 10}); });
    phantom::Handler epochs;
    epochs.add_array(1, 1, phantom::Operation::Add);
    epochs.add_array(2, 1, phantom::Operation::ConditionalReset);
    epochs.ingest({1, 0, 120, 10});
    epochs.ingest({1, 0, 65, 30});
    epochs.ingest({2, 0, 0, 10});
    epochs.close_until(20);
    check(epochs.snapshot(1)[0] == 120 && epochs.snapshot(2)[0] == 1, "first epoch");
    epochs.reset_values();
    check(epochs.snapshot(1)[0] == 0 && epochs.snapshot(2)[0] == 0, "reset all arrays");
    epochs.close_until(21);
    check(epochs.snapshot(1)[0] == 0 && epochs.snapshot(2)[0] == 0, "empty epoch");
    epochs.reset_values();
    epochs.ingest({2, 0, 0, 30});
    epochs.close_until(31);
    check(epochs.snapshot(1)[0] == 65 && epochs.snapshot(2)[0] == 1 && epochs.applied() == 4,
          "reset preserves future updates and cumulative accounting");
    std::cout << "PASS: wire layout, epoch boundaries, timestamp ordering, register operations, invalid inputs, timestamp wrap, duplicate timestamps, epoch reset, empty epoch, 100000 shuffled updates\n";
}
