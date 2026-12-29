#include "../Occupancy.h"
#include "../ColorNames.h"

#include <cassert>
#include <cstdio>
#include <cstring>
#include <string>

using namespace lamps;

namespace {
constexpr const char *Names[] = {
    "Woodshop", "Metalshop", "Vestibule", "Lobby", "Textiles", "Autobay",
    "northbench", " filler | SideRoom "
};

struct Fixture {
    Signal lamps[sizeof(Names) / sizeof(Names[0])] = {};
    Occupancy state{Names, lamps, sizeof(Names) / sizeof(Names[0])};

    Update send(const char *topic, const char *data, uint64_t seconds) {
        Message message;
        assert(message.append(topic, strlen(topic), data, strlen(data), 0, strlen(data)));
        return state.receive(message, seconds * 1000);
    }

    void checkTotals(uint64_t received, uint64_t parsed) const {
        const auto totals = state.counters();
        assert(totals.received == received);
        assert(totals.parsed == parsed);
    }
};

void matching() {
    Fixture f;
    assert(f.send("floorplan/WELD/WOOD", "80", 0).lamp == 1);
    assert(f.send("floorplan/hamshack", "on", 0).lamp == 2);
    assert(f.send("floorplan/library", "on", 0).lamp == 3);
    assert(f.send("floorplan/leather", "on", 0).lamp == 4);
    assert(f.send("floorplan/garage", "on", 0).lamp == 5);
    assert(f.send("floorplan/NorthBench2", "on", 0).lamp == 6);
    assert(f.send("/floorplan/SideRoom/motion", "on", 0).lamp == 7);
    assert(f.send("floorplan/W", "on", 0).result == Result::Unmatched);
    assert(f.send("floorplan/Vestibule", "on", 0).result == Result::Unmatched);
    f.checkTotals(9, 7);

    const char *names[] = {"lobby|kitchen", "   Woodshop  "};
    Signal values[2];
    Occupancy custom(names, values, 2);
    Message message;
    auto send = [&](const char *name) {
        assert(message.append(name, strlen(name), "45", 2, 0, 2));
        return custom.receive(message, 0);
    };
    assert(send("floorplan/library").result == Result::Unmatched);
    assert(send("/floorplan/KITCHEN/motion").result == Result::Changed);
    assert(values[0].percent == 45);
    assert(send("floorplan/woodshop2").lamp == 1 && values[1].percent == 45);
}

void overlapAndCounters() {
    Fixture f;
    assert(f.send("floorplan/woodshop", "95", 0).result == Result::Changed);
    assert(f.send("floorplan/woodshop2", "80", 59).result == Result::Unchanged);
    assert(f.lamps[0].percent == 95);
    f.checkTotals(2, 1);
    assert(f.state.decay(60000) && f.lamps[0].percent == 80);
    f.checkTotals(2, 1);
    assert(f.send("floorplan/woodshop2", "off", 61).value.percent == 65);
    assert(f.send("floorplan/woodshop2", "0", 62).result == Result::Unchanged);
    f.checkTotals(4, 2);
    assert(f.send("floorplan/woodshop", "65", 65).result == Result::Unchanged);
    assert(!f.state.decay(120000));  // A valid repeat refreshed the timestamp.
    assert(f.send("floorplan/woodshop", "bad", 175).result == Result::Invalid);
    assert(f.state.decay(180000) && f.lamps[0].percent == 35);
    assert(f.state.decay(240000) && f.lamps[0].percent == 5);
    assert(f.state.decay(300000) && f.lamps[0].percent == 0);
    f.checkTotals(6, 2);
}

void colorsAndPayloads() {
    Fixture f;
    for (const auto &color : Colors) {
        f.send("floorplan/wood", color.name, 0);
        const bool clear = strcmp(color.name, "snow") == 0;
        assert(f.lamps[0].rgb == (clear ? 0 : color.rgb));
        assert(f.lamps[0].percent == (clear ? 0 : 100));
    }
    assert(sizeof(Colors) / sizeof(Colors[0]) == 148);
    f.send("floorplan/wood", " \tCrImSoN\r\n", 0);
    assert(f.lamps[0].rgb == 0xdc143c);
    f.send("floorplan/wood", "  50.5 ", 1);
    assert(f.lamps[0].rgb == 0x008000 && f.lamps[0].percent == 50.5f);
    for (const char *bad : {" ", "110", "0.6", "-1", "NaN", "inf", "12x", "0x64", "#00ff00"})
        assert(f.send("floorplan/wood", bad, 2).result == Result::Invalid);
    assert(f.lamps[0].percent == 50.5f);
    for (const char *clear : {"0", " Off ", "SNOW", "0.0"}) {
        f.send("floorplan/wood", "ON", 3);
        assert(f.lamps[0].percent == 100);
        assert(f.send("floorplan/wood", clear, 4).value.percent == 0);
        assert(f.lamps[0].percent == 0);
    }
}

void priorityAndExactTopics() {
    for (const char *shade : {"red", "darkred", "firebrick", "crimson", "indianred", "lightcoral",
                              "salmon", "darksalmon", "lightsalmon", "tomato", "orangered", "maroon"}) {
        Fixture f;
        const auto red = f.send("floorplan/Wood", shade, 0).value;
        f.state.decay(60000);
        f.state.decay(120000);
        f.send("floorplan/wood", "90", 121);
        assert(f.lamps[0].rgb == red.rgb && f.lamps[0].percent == 90);
        f.send("/floorplan/Wood", "lime", 122);
        assert(f.lamps[0].rgb == red.rgb && f.lamps[0].percent == 100);
        f.send("floorplan/Wood", "0", 123);
        assert(f.lamps[0].rgb == 0x00ff00);
    }
    Fixture f;
    f.send("wood/a", "red", 0);
    f.send("wood/b", "maroon", 0);
    assert(f.lamps[0].rgb == 0x800000);
    f.send("wood/a", "red", 0);
    assert(f.lamps[0].rgb == 0xff0000);
    f.send("wood/a", "snow", 0);
    f.send("wood/b", "blue", 0);
    f.send("wood/a", "purple", 0);
    assert(f.lamps[0].rgb == 0x800080);
}

void messageBounds() {
    Fixture f;
    Message m;
    assert(!m.append("wood", 4, nullptr, 0, 0, 0));
    assert(!m.append("wood", 4, "o", 1, 0, 2));
    assert(m.append(nullptr, 0, "n", 1, 1, 2));
    assert(f.state.receive(m, 0).result == Result::Changed);
    assert(!m.append(nullptr, 0, "n", 1, 1, 2));
    assert(!m.append("wood", 4, "of", 2, 0, 3));
    assert(!m.append(nullptr, 0, "f", 1, 1, 3));  // Overlaps previous fragment.
    assert(m.append("wood", 4, "off\0on", 6, 0, 6));
    assert(f.state.receive(m, 1).result == Result::Invalid);
    std::string oversized(MaxPayload + 1, ' ');
    assert(!m.append("wood", 4, "off", 3, 0, oversized.size()));
    assert(m.append(nullptr, 0, oversized.data(), oversized.size() - 3, 3, oversized.size()));
    assert(f.state.receive(m, 2).result == Result::Invalid);
    std::string topic = "wood" + std::string(MaxTopic, 'a');
    assert(f.send(topic.c_str(), "off", 4).result == Result::Invalid);
    f.checkTotals(4, 1);
    assert(f.lamps[0].percent == 100);
}

void capacityAndTiming() {
    Fixture f;
    for (size_t i = 0; i < MaxReadings; ++i) {
        const std::string name = "wood/" + std::to_string(i);
        f.send(name.c_str(), "80", 0);
    }
    assert(f.send("wood/extra", "red", 1).result == Result::Full);
    assert(f.send("wood/0", "0", 2).result == Result::Unchanged);
    assert(f.send("wood/extra", "red", 3).result == Result::Changed);
    assert(f.lamps[0].rgb == 0xff0000);
    for (int i = 1; i <= 5; ++i) f.state.decay(i * DecayMs);
    assert(f.send("wood/new", "on", 4294967).result == Result::Changed);
    assert(!f.state.decay(4294967000ULL + 59999));
    assert(f.state.decay(4294967000ULL + 60000) && f.lamps[0].percent == 70);
    assert(StatusMs == 1020000);
}

void flashes() {
    assert(flashColor(Connection::WifiDown, 199) == 0x0000ff);
    assert(flashColor(Connection::WifiDown, 200) == 0);
    assert(flashColor(Connection::WifiDown, 400) == 0);
    assert(flashColor(Connection::WifiDown, 10000) == 0x0000ff);
    for (uint64_t ms : {0, 199, 400, 599, 10400}) {
        const uint32_t amber = flashColor(Connection::MqttDown, ms);
        assert(amber == 0xffbf00);
        assert(pixelColor({0xff0000, 50}, amber, 0, 64) == 0x403000);
        assert(pixelColor({0xff0000, 50}, amber, 1, 64) == 0x200000);
        assert(flashColor(Connection::Online, ms) == 0);
    }
    for (uint64_t ms : {200, 399, 600, 9999}) assert(flashColor(Connection::MqttDown, ms) == 0);
    assert(pixelColor({}, 0xffbf00, 0, 0) == 0);
    assert(pixelColor({0xffffff, 100}, 0, 0, 255) == 0xffffff);
}
}  // namespace

int main() {
    matching();
    overlapAndCounters();
    colorsAndPayloads();
    priorityAndExactTopics();
    messageBounds();
    capacityAndTiming();
    flashes();
    std::puts("Occupancy tests passed.");
}
