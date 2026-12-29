#pragma once

#include <stddef.h>
#include <stdint.h>

namespace lamps {

// Fixed storage on the ESP32. Never treat a truncated message as a reading.
constexpr size_t MaxTopic = 128;
constexpr size_t MaxPayload = 64;
constexpr size_t MaxReadings = 64;
constexpr uint64_t DecayMs = 60000;
constexpr uint64_t StatusMs = 17 * 60 * 1000;

struct Signal {
    uint32_t rgb = 0;
    float percent = 0;

    bool operator==(const Signal &other) const {
        return rgb == other.rgb && percent == other.percent;
    }
};

struct Counters {
    uint64_t received = 0;
    uint64_t parsed = 0;
};

enum class Result { Unmatched, Invalid, Full, Unchanged, Changed };

struct Update {
    Result result;
    size_t lamp = 0;
    Signal value = {};
};

// ESP-MQTT can split a publication. Only the first fragment carries the topic.
struct Message {
    char topic[MaxTopic + 1];
    char payload[MaxPayload + 1];
    bool rejected = false;

    bool append(const char *name, size_t nameLength, const char *data,
                size_t length, size_t offset, size_t total);
    void reset() { expected = next = 0; }

private:
    size_t expected = 0;
    size_t next = 0;
};

// The caller owns the immutable array of names and the output values.
class Occupancy {
public:
    Occupancy(const char *const *names, Signal *values, size_t count)
        : names(names), values(values), count(count) {}

    Update receive(const Message &message, uint64_t now);
    bool decay(uint64_t now);
    Counters counters() const { return totals; }

private:
    struct Reading {
        char topic[MaxTopic + 1] = {};  // Empty marks a free slot.
        size_t lamp = 0;
        Signal value;
        uint64_t updated = 0;
        uint64_t order = 0;
    };

    const char *const *names;
    Signal *values;
    size_t count;
    Reading readings[MaxReadings];
    Counters totals;

    size_t match(const char *topic) const;
    bool refresh(size_t lamp);
};

enum class Connection { WifiDown, MqttDown, Online };

uint32_t flashColor(Connection connection, uint64_t elapsedMs);
uint32_t pixelColor(Signal signal, uint32_t flash, size_t withinLamp, uint8_t cap);

}  // namespace lamps
