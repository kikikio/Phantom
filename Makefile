CXX ?= c++
CXXFLAGS ?= -std=c++17 -O2 -Wall -Wextra -Wpedantic -Werror
BUILD_DIR ?= build
P4C ?= p4c-bm2-ss

.PHONY: all test clean p4 receiver integration live

all: $(BUILD_DIR)/server_handler

live: $(BUILD_DIR)/live_handler

$(BUILD_DIR)/live_handler: server/live.cpp server/handler.hpp | $(BUILD_DIR)
	$(CXX) $(CXXFLAGS) -Iserver server/live.cpp -o "$@"

receiver: $(BUILD_DIR)/receiver

$(BUILD_DIR)/receiver: server/receiver.cpp server/handler.hpp | $(BUILD_DIR)
	$(CXX) $(CXXFLAGS) -Iserver server/receiver.cpp -o "$@"

integration: all p4 live
	sudo unshare --net python3 tests/integration.py --build "$(BUILD_DIR)" --output "$(BUILD_DIR)/integration"

p4: $(BUILD_DIR)/phantom.json

$(BUILD_DIR)/phantom.json: p4/phantom.p4 | $(BUILD_DIR)
	$(P4C) --std p4-16 -o "$@" "$<"

$(BUILD_DIR):
	mkdir -p "$@"

$(BUILD_DIR)/server_handler: server/main.cpp server/handler.hpp | $(BUILD_DIR)
	$(CXX) $(CXXFLAGS) -Iserver server/main.cpp -o "$@"

$(BUILD_DIR)/handler_test: tests/handler_test.cpp server/handler.hpp | $(BUILD_DIR)
	$(CXX) $(CXXFLAGS) -Iserver tests/handler_test.cpp -o "$@"

test: $(BUILD_DIR)/handler_test
	"$(BUILD_DIR)/handler_test"

clean:
	rm -f "$(BUILD_DIR)/server_handler" "$(BUILD_DIR)/handler_test" "$(BUILD_DIR)/receiver" "$(BUILD_DIR)/phantom.json" "$(BUILD_DIR)/live_handler"
