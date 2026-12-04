#include "handler.hpp"
#include <arpa/inet.h>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <linux/if_packet.h>
#include <net/if.h>
#include <poll.h>
#include <sstream>
#include <sys/socket.h>
#include <unistd.h>

class Socket {
    int fd_;
public:
    explicit Socket(int fd) : fd_(fd) {
        if (fd < 0) throw std::runtime_error("cannot create raw socket");
    }
    ~Socket() { close(fd_); }
    int get() const { return fd_; }
    Socket(const Socket&) = delete;
    Socket& operator=(const Socket&) = delete;
};

int main(int argc, char** argv) {
    try {
        if (argc != 5) throw std::invalid_argument("usage: live_handler INTERFACE WIDTH OPERATION OUTPUT_DIRECTORY");
        auto width = std::stoul(argv[2]);
        if (!width || width > 65536) throw std::invalid_argument("invalid width");
        std::string operation = argv[3];
        if (operation != "add" && operation != "conditional_reset") throw std::invalid_argument("invalid operation");
        auto index = if_nametoindex(argv[1]);
        if (!index) throw std::invalid_argument("unknown interface");
        std::filesystem::path directory(argv[4]);
        std::filesystem::create_directories(directory);
        std::ofstream raw(directory / "updates.bin", std::ios::binary);
        if (!raw) throw std::runtime_error("cannot open updates file");
        Socket input(socket(AF_PACKET, SOCK_RAW, htons(0x88b5)));
        sockaddr_ll address{};
        address.sll_family = AF_PACKET;
        address.sll_protocol = htons(0x88b5);
        address.sll_ifindex = static_cast<int>(index);
        if (bind(input.get(), reinterpret_cast<sockaddr*>(&address), sizeof(address))) throw std::runtime_error("bind failed");
        phantom::Handler handler;
        handler.add_array(1, static_cast<std::uint32_t>(width), operation == "add" ? phantom::Operation::Add : phantom::Operation::ConditionalReset);
        bool closing = false;
        std::uint64_t boundary = 0, expected = 0, received = 0;
        auto deadline = std::chrono::steady_clock::now();
        std::cout << "ready\n" << std::flush;
        while (true) {
            pollfd descriptors[2]{{input.get(), POLLIN, 0}, {STDIN_FILENO, POLLIN, 0}};
            if (poll(descriptors, 2, 100) < 0) throw std::runtime_error("poll failed");
            if (descriptors[0].revents & POLLIN) {
                std::array<std::uint8_t, 65536> frame{};
                sockaddr_ll sender{};
                socklen_t length = sizeof(sender);
                auto size = recvfrom(input.get(), frame.data(), frame.size(), 0,
                    reinterpret_cast<sockaddr*>(&sender), &length);
                if (size < 0) throw std::runtime_error("receive failed");
                if (sender.sll_pkttype != PACKET_OUTGOING) {
                    if (size < 27 || frame[12] != 0x88 || frame[13] != 0xb5) throw std::runtime_error("invalid update frame");
                    phantom::Wire wire{};
                    std::copy_n(frame.begin() + 14, wire.size(), wire.begin());
                    handler.ingest(phantom::decode(wire));
                    raw.write(reinterpret_cast<const char*>(wire.data()), wire.size());
                    ++received;
                }
            }
            if (descriptors[1].revents & (POLLIN | POLLHUP)) {
                std::string line;
                if (!std::getline(std::cin, line)) throw std::runtime_error("control input closed");
                if (line == "quit") {
                    if (closing || handler.pending()) throw std::runtime_error("unclosed epoch");
                    raw.flush();
                    if (!raw) throw std::runtime_error("update output failed");
                    std::cout << "received=" << received << " applied=" << handler.applied() << '\n';
                    return 0;
                }
                std::istringstream command(line);
                std::string verb, extra;
                if (closing || !(command >> verb >> boundary >> expected) || verb != "close" || command >> extra) {
                    throw std::invalid_argument("expected close END_TIMESTAMP TOTAL_UPDATES");
                }
                if (expected < handler.applied()) throw std::invalid_argument("decreasing update count");
                closing = true;
                deadline = std::chrono::steady_clock::now() + std::chrono::seconds(10);
            }
            if (closing) {
                auto available = handler.count_until(boundary);
                if (available > expected) throw std::runtime_error("epoch count mismatch");
                if (available == expected) {
                    handler.close_until(boundary);
                    std::ofstream snapshot(directory / ("epoch-" + std::to_string(boundary) + ".csv"));
                    snapshot << "epoch_end,array,index,value\n";
                    const auto& values = handler.snapshot(1);
                    for (std::size_t i = 0; i < values.size(); ++i) snapshot << boundary << ",1," << i << ',' << values[i] << '\n';
                    snapshot.flush();
                    if (!snapshot) throw std::runtime_error("snapshot output failed");
                    handler.reset_values();
                    std::cout << "closed " << boundary << ' ' << handler.applied() << '\n' << std::flush;
                    closing = false;
                } else if (std::chrono::steady_clock::now() >= deadline) {
                    throw std::runtime_error("incomplete epoch: received=" + std::to_string(received) + " available=" + std::to_string(available) + " expected=" + std::to_string(expected) + " end=" + std::to_string(boundary));
                }
            }
        }
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
