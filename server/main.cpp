#include "handler.hpp"
#include <fstream>
#include <iostream>
#include <limits>
#include <string>

int main(int argc, char** argv) {
    try {
        if (argc != 5) {
            throw std::invalid_argument("usage: server_handler ARRAYS UPDATES EPOCH_TICKS OUTPUT");
        }
        std::string period_arg = argv[3];
        std::size_t used = 0;
        std::uint64_t period = std::stoull(period_arg, &used);
        if (period_arg.empty() || period_arg[0] == '-' || used != period_arg.size() ||
            !period || period > (std::uint64_t{1} << 32)) {
            throw std::invalid_argument("invalid epoch length");
        }
        std::ifstream config(argv[1]);
        if (!config) throw std::runtime_error("cannot open array configuration");
        phantom::Handler handler;
        std::vector<std::uint8_t> ids;
        std::uint64_t id = 0, size = 0;
        std::string operation;
        while (config >> id) {
            if (!(config >> size >> operation) || id > 255 || !size ||
                size > std::numeric_limits<std::uint32_t>::max()) {
                throw std::invalid_argument("invalid array configuration");
            }
            phantom::Operation op;
            if (operation == "add") op = phantom::Operation::Add;
            else if (operation == "conditional_reset") op = phantom::Operation::ConditionalReset;
            else throw std::invalid_argument("unknown register operation");
            handler.add_array(static_cast<std::uint8_t>(id), static_cast<std::uint32_t>(size), op);
            ids.push_back(static_cast<std::uint8_t>(id));
        }
        if (!config.eof() || ids.empty()) throw std::invalid_argument("invalid array configuration");
        std::ifstream input(argv[2], std::ios::binary);
        if (!input) throw std::runtime_error("cannot open update input");
        phantom::Wire wire{};
        std::uint64_t latest = 0, received = 0;
        std::uint64_t earliest = std::uint64_t{1} << 32;
        while (input.read(reinterpret_cast<char*>(wire.data()), wire.size())) {
            auto update = phantom::decode(wire);
            handler.ingest(update);
            latest = std::max(latest, std::uint64_t(update.timestamp));
            earliest = std::min(earliest, std::uint64_t(update.timestamp));
            ++received;
        }
        if (input.gcount() || !input.eof()) throw std::invalid_argument("incomplete update input");
        std::ofstream output(argv[4]);
        if (!output) throw std::runtime_error("cannot open snapshot output");
        output << "epoch_end,array,index,value\n";
        for (std::uint64_t start = earliest / period * period; received && start <= latest; start += period) {
            auto end = std::min(start + period, std::uint64_t{1} << 32);
            handler.close_until(end);
            for (auto array : ids) {
                const auto& values = handler.snapshot(array);
                for (std::size_t index = 0; index < values.size(); ++index) {
                    output << end << ',' << unsigned(array) << ',' << index << ',' << values[index] << '\n';
                }
            }
        }
        output.flush();
        if (!output) throw std::runtime_error("snapshot output failed");
        if (handler.applied() != received || handler.pending()) {
            throw std::runtime_error("update accounting mismatch");
        }
        std::cout << "updates=" << received << " applied=" << handler.applied() << '\n';
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
