#include "Occupancy.h"
#include "ColorNames.h"

#include <cmath>
#include <cstdlib>
#include <cstring>
#include <strings.h>
#include <string_view>

namespace lamps {
namespace {

using Text = std::string_view;

// WelcomePi's matching priority is independent of physical strip order.
constexpr struct {
    const char *name;
    const char *aliases;
} Shops[] = {
    {"Vestibule", "front|hamshack"},
    {"Lobby", "lobby|kitchen|library"},
    {"Classroom", "class"},
    {"Electronics", "electronics"},
    {"Lockers", "lockers"},
    {"Metalshop", "metal|weld|grind|machineshop"},
    {"Backlot", "backlot|general"},
    {"Paint", "paint"},
    {"Podcast", "podcast"},
    {"Pool", "pool"},
    {"Textiles", "textile|leather"},
    {"Autobay", "garage|auto"},
    {"Woodshop", "wood"},
    {"Laser", "laser"},
    {"Hall", "hall"},
    {"Ramp", "ramp"},
};
constexpr size_t ShopCount = sizeof(Shops) / sizeof(Shops[0]);

Text trim(Text input) {
    constexpr char space[] = " \t\n\r\f\v";
    const size_t start = input.find_first_not_of(space);
    if (start == Text::npos) return {};
    return input.substr(start, input.find_last_not_of(space) - start + 1);
}

bool same(Text a, Text b) {
    return a.size() == b.size() && strncasecmp(a.data(), b.data(), a.size()) == 0;
}

bool matches(Text topic, Text aliases) {
    while (!aliases.empty()) {
        const size_t pipe = aliases.find('|');
        const Text word = trim(aliases.substr(0, pipe));
        if (!word.empty()) {
            for (size_t i = 0; i + word.size() <= topic.size(); ++i) {
                if (same(topic.substr(i, word.size()), word)) return true;
            }
        }
        if (pipe == Text::npos) break;
        aliases.remove_prefix(pipe + 1);
    }
    return false;
}

bool parse(const char *payload, Signal &value) {
    const Text word = trim(payload);
    if (word.empty()) return false;
    if (same(word, "off") || same(word, "snow")) {
        value = {};
        return true;
    }
    if (same(word, "on")) {
        value = {0x008000, 100};
        return true;
    }
    if (word.find_first_not_of("0123456789+-.eE") == Text::npos) {
        char *end;
        const double number = std::strtod(word.data(), &end);
        if (end != word.data() + word.size()) return false;
        if (number == 0) {
            value = {};
            return true;
        }
        if (!(number >= 1 && number <= 100)) return false;
        value = {0x008000, static_cast<float>(number)};
        return true;
    }
    for (const auto &color : Colors) {
        if (same(word, color.name)) {
            value = {color.rgb, 100};
            return true;
        }
    }
    return false;
}

bool redShade(uint32_t rgb) {
    switch (rgb) {
        case 0xff0000:  // red
        case 0x8b0000:  // darkred
        case 0xb22222:  // firebrick
        case 0xdc143c:  // crimson
        case 0xcd5c5c:  // indianred
        case 0xf08080:  // lightcoral
        case 0xfa8072:  // salmon
        case 0xe9967a:  // darksalmon
        case 0xffa07a:  // lightsalmon
        case 0xff6347:  // tomato
        case 0xff4500:  // orangered
        case 0x800000:  // maroon
            return true;
        default:
            return false;
    }
}

}  // namespace

bool Message::append(const char *name, size_t nameLength, const char *data,
                     size_t length, size_t offset, size_t total) {
    if (offset == 0) {
        reset();
        if (!total) return false;
        expected = total;
        rejected = !name || !nameLength || nameLength > MaxTopic || total > MaxPayload ||
                   std::memchr(name, 0, nameLength);
        if (!rejected) {
            std::memcpy(topic, name, nameLength);
            topic[nameLength] = 0;
        }
    }
    if (!expected || total != expected || offset != next || length > expected - next) {
        reset();
        return false;
    }
    if (length && !rejected) {
        if (!data || std::memchr(data, 0, length)) rejected = true;
        else std::memcpy(payload + offset, data, length);
    }
    next += length;
    if (next < expected) return false;
    if (!rejected) payload[total] = 0;
    reset();
    return true;
}

size_t Occupancy::match(const char *topic) const {
    size_t best = count;
    size_t priority = ShopCount + count;
    for (size_t i = 0; i < count; ++i) {
        Text aliases = trim(names[i]);
        size_t rank = ShopCount + i;
        for (size_t j = 0; j < ShopCount; ++j) {
            if (same(aliases, Shops[j].name)) {
                aliases = Shops[j].aliases;
                rank = j;
                break;
            }
        }
        if (rank < priority && matches(topic, aliases)) {
            best = i;
            priority = rank;
        }
    }
    return best;
}

Update Occupancy::receive(const Message &message, uint64_t now) {
    ++totals.received;
    if (message.rejected) return {Result::Invalid};
    const size_t lamp = match(message.topic);
    if (lamp == count) return {Result::Unmatched};
    Signal value;
    if (!parse(message.payload, value)) return {Result::Invalid};

    Reading *found = nullptr;
    Reading *available = nullptr;
    for (auto &r : readings) {
        if (!r.topic[0]) available = &r;
        else if (std::strcmp(message.topic, r.topic) == 0) {
            found = &r;
            break;
        }
    }
    if (!value.percent) {
        if (!found) return {Result::Unchanged};
        found->topic[0] = 0;
    } else {
        Reading *r = found ? found : available;
        if (!r) return {Result::Full};
        if (!found) std::strcpy(r->topic, message.topic);  // Same bounded buffer size.
        r->lamp = lamp;
        r->value = value;
        r->updated = now;
        r->order = totals.received;
    }

    if (!refresh(lamp)) return {Result::Unchanged};
    ++totals.parsed;
    return {Result::Changed, lamp, values[lamp]};
}

bool Occupancy::refresh(size_t lamp) {
    const Reading *winner = nullptr;
    Signal next;
    for (const auto &r : readings) {
        if (!r.topic[0] || r.lamp != lamp) continue;
        if (r.value.percent > next.percent) next.percent = r.value.percent;
        // Choose hue independently of brightness. A weak red still beats green.
        if (winner) {
            const bool red = redShade(r.value.rgb);
            const bool priorRed = redShade(winner->value.rgb);
            if (red != priorRed) {
                if (priorRed) continue;
            } else if (r.value.percent < winner->value.percent ||
                       (r.value.percent == winner->value.percent && r.order < winner->order)) {
                continue;
            }
        }
        winner = &r;
    }
    if (winner) next.rgb = winner->value.rgb;
    if (values[lamp] == next) return false;
    values[lamp] = next;
    return true;
}

bool Occupancy::decay(uint64_t now) {
    bool expired = false;
    for (auto &r : readings) {
        if (!r.topic[0] || now < r.updated + DecayMs) continue;
        r.value.percent -= 30;
        if (r.value.percent <= 0) r.topic[0] = 0;
        expired = true;
    }
    bool changed = false;
    if (expired) {
        for (size_t i = 0; i < count; ++i) changed |= refresh(i);
    }
    return changed;
}

uint32_t flashColor(Connection connection, uint64_t elapsedMs) {
    const unsigned phase = elapsedMs % 10000;
    if (connection == Connection::WifiDown && phase < 200) return 0x0000ff;
    if (connection == Connection::MqttDown && (phase < 200 || (phase >= 400 && phase < 600)))
        return 0xffbf00;
    return 0;
}

uint32_t pixelColor(Signal signal, uint32_t flash, size_t withinLamp, uint8_t cap) {
    if (withinLamp == 0 && flash) signal = {flash, 100};
    const float scale = (signal.percent * cap) / 25500.0f;
    uint32_t result = 0;
    for (int shift = 0; shift <= 16; shift += 8) {
        const uint32_t component = (signal.rgb >> shift) & 0xff;
        result |= static_cast<uint32_t>(std::lround(component * scale)) << shift;
    }
    return result;
}

}  // namespace lamps
