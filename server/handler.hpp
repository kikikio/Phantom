#pragma once

#include <algorithm>
#include <array>
#include <cstdint>
#include <map>
#include <set>
#include <tuple>
#include <stdexcept>
#include <vector>

namespace phantom {

struct Update {
    std::uint8_t array;
    std::uint32_t index;
    std::uint32_t operand;
    std::uint32_t timestamp;
};

using Wire = std::array<std::uint8_t, 13>;

enum class Operation { Add, ConditionalReset };

inline std::uint32_t read32(const std::uint8_t* p) {
    return (std::uint32_t(p[0]) << 24) | (std::uint32_t(p[1]) << 16) |
           (std::uint32_t(p[2]) << 8) | std::uint32_t(p[3]);
}

inline void write32(std::uint8_t* p, std::uint32_t value) {
    for (unsigned i = 0; i != 4; ++i) {
        p[i] = static_cast<std::uint8_t>(value >> (24 - 8 * i));
    }
}

inline Update decode(const Wire& wire) {
    return {wire[0], read32(wire.data() + 1), read32(wire.data() + 5),
            read32(wire.data() + 9)};
}

inline Wire encode(const Update& update) {
    Wire wire{};
    wire[0] = update.array;
    write32(wire.data() + 1, update.index);
    write32(wire.data() + 5, update.operand);
    write32(wire.data() + 9, update.timestamp);
    return wire;
}

class Handler {
    struct Array {
        Operation operation;
        std::vector<std::uint32_t> values;
    };

    std::map<std::uint8_t, Array> arrays_;
    struct Pending {
        Update update;
        std::uint64_t time;
    };
    std::vector<Pending> pending_;
    std::set<std::tuple<std::uint8_t, std::uint32_t, std::uint64_t>> addresses_;
    std::uint64_t closed_until_ = 0;
    std::uint64_t applied_ = 0;

public:
    explicit Handler(std::uint64_t start = 0) : closed_until_(start) {}

    void add_array(std::uint8_t id, std::uint32_t size, Operation operation) {
        if (!size || arrays_.count(id)) {
            throw std::invalid_argument("invalid or duplicate register array");
        }
        arrays_.emplace(id, Array{operation, std::vector<std::uint32_t>(size)});
    }

    void ingest(const Update& update) {
        auto array = arrays_.find(update.array);
        if (array == arrays_.end() || update.index >= array->second.values.size()) {
            throw std::out_of_range("register address");
        }
        std::uint32_t offset = update.timestamp - static_cast<std::uint32_t>(closed_until_);
        if (offset >= (std::uint32_t{1} << 31)) {
            throw std::invalid_argument("late or ambiguous timestamp");
        }
        auto time = closed_until_ + offset;
        if (!addresses_.emplace(update.array, update.index, time).second) {
            throw std::invalid_argument("duplicate timestamp for register");
        }
        pending_.push_back({update, time});
    }

    std::uint64_t close_until(std::uint64_t exclusive_end) {
        if (exclusive_end < closed_until_ || exclusive_end - closed_until_ >= (std::uint64_t{1} << 31)) {
            throw std::invalid_argument("invalid epoch boundary");
        }
        std::stable_sort(pending_.begin(), pending_.end(), [](const Pending& a, const Pending& b) {
            return a.time < b.time;
        });
        auto end = std::lower_bound(pending_.begin(), pending_.end(), exclusive_end,
            [](const Pending& pending, std::uint64_t boundary) {
                return pending.time < boundary;
            });
        std::uint64_t count = 0;
        for (auto current = pending_.begin(); current != end; ++current) {
            const auto& update = current->update;
            auto& array = arrays_.at(update.array);
            auto& value = array.values[update.index];
            if (array.operation == Operation::Add) {
                value += update.operand;
            } else {
                value = value > update.operand ? 0 : value + std::uint32_t{1};
            }
            addresses_.erase({update.array, update.index, current->time});
            ++count;
        }
        pending_.erase(pending_.begin(), end);
        closed_until_ = exclusive_end;
        applied_ += count;
        return count;
    }

    std::uint64_t count_until(std::uint64_t end) const {
        return applied_ + static_cast<std::uint64_t>(std::count_if(pending_.begin(), pending_.end(),
            [end](const Pending& pending) { return pending.time < end; }));
    }

    const std::vector<std::uint32_t>& snapshot(std::uint8_t id) const {
        return arrays_.at(id).values;
    }

    void reset_values() {
        for (auto& entry : arrays_) {
            std::fill(entry.second.values.begin(), entry.second.values.end(), 0);
        }
    }

    std::uint64_t applied() const { return applied_; }
    std::size_t pending() const { return pending_.size(); }
};

}
