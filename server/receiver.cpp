#include "handler.hpp"
#include <arpa/inet.h>
#include <chrono>
#include <cstring>
#include <fstream>
#include <iostream>
#include <linux/if_packet.h>
#include <net/if.h>
#include <poll.h>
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

std::uint64_t number(const std::string& text) {
    std::size_t used = 0;
    auto value = std::stoull(text, &used);
    if (text.empty() || text[0] == '-' || used != text.size() || !value) {
        throw std::invalid_argument("invalid count or timeout");
    }
    return value;
}

int main(int argc, char** argv) {
    try {
        if (argc != 5) {
            throw std::invalid_argument("usage: receiver INTERFACE COUNT TIMEOUT_SECONDS OUTPUT");
        }
        auto expected = number(argv[2]);
        auto seconds = number(argv[3]);
        if (seconds > 86400) throw std::invalid_argument("timeout exceeds one day");
        auto index = if_nametoindex(argv[1]);
        if (!index) throw std::invalid_argument("unknown interface");
        Socket socket_fd(socket(AF_PACKET, SOCK_RAW, htons(0x88b5)));
        sockaddr_ll address{};
        address.sll_family = AF_PACKET;
        address.sll_protocol = htons(0x88b5);
        address.sll_ifindex = static_cast<int>(index);
        if (bind(socket_fd.get(), reinterpret_cast<sockaddr*>(&address), sizeof(address))) {
            throw std::runtime_error("cannot bind interface");
        }
        std::ofstream output(argv[4], std::ios::binary);
        if (!output) throw std::runtime_error("cannot open update output");
        std::cerr << "ready\n" << std::flush;
        const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(seconds);
        std::uint64_t received = 0;
        while (received < expected) {
            if (std::chrono::steady_clock::now() >= deadline) throw std::runtime_error("receive timeout");
            pollfd descriptor{socket_fd.get(), POLLIN, 0};
            auto status = poll(&descriptor, 1, 100);
            if (status < 0) throw std::runtime_error("poll failed");
            if (!status) continue;
            std::array<std::uint8_t, 65536> frame{};
            sockaddr_ll sender{};
            socklen_t length = sizeof(sender);
            auto size = recvfrom(socket_fd.get(), frame.data(), frame.size(), 0,
                                 reinterpret_cast<sockaddr*>(&sender), &length);
            if (size < 0) throw std::runtime_error("receive failed");
            if (sender.sll_pkttype == PACKET_OUTGOING) continue;
            if (size < 27 || frame[12] != 0x88 || frame[13] != 0xb5) {
                throw std::runtime_error("invalid update frame");
            }
            output.write(reinterpret_cast<const char*>(frame.data() + 14), phantom::Wire{}.size());
            ++received;
        }
        output.flush();
        if (!output) throw std::runtime_error("update output failed");
        std::cout << "received=" << received << '\n';
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
