# ESP32 occupancy lamps

[ESP32OccupancyLamps.ino](ESP32OccupancyLamps.ino) turns the same MQTT readings as
[WelcomePi](../WelcomePi/MQTT.MD#what-crosses-the-broker) into a row of WS2812B
lamps. The ESP32 subscribes directly to the broker. It needs no running kiosk,
Rails server or PSRAM.

## Build in Arduino IDE

1. Install **esp32 by Espressif Systems** in Boards Manager using the
   [Espressif installation instructions](https://docs.espressif.com/projects/arduino-esp32/en/latest/installing.html).
   The sketch builds with 3.3.12 and 4.0.0. Both packages include the native
   [ESP-MQTT client](https://docs.espressif.com/projects/esp-idf/en/v5.5.4/esp32/api-reference/protocols/mqtt.html)
   (`mqtt_client.h`) and the [RMT driver](https://docs.espressif.com/projects/arduino-esp32/en/latest/api/rmt.html)
   that sends the LED data. No extra Arduino libraries are needed.
2. Copy [Config.h.example](Config.h.example) to `Config.h` beside the sketch.
   Set `WIFI_SSID` and `WIFI_PASSWORD` and the broker options below. Keep
   `Config.h` private. Git ignores it in this directory. Firmware also contains
   the credentials.
3. Open `ESP32OccupancyLamps.ino`. Under **Tools**, select **ESP32 Dev Module**,
   **Flash Size → 4MB (32Mb)**, **PSRAM → Disabled**, and the default 4 MB
   partition scheme with a 1.2 MB application. Select **Core Debug Level → Info**
   to see lamp changes and errors.
4. Choose **Verify**. With the strip wired and the correct USB port selected,
   choose **Upload**. Open Serial Monitor at **115200 baud**. Rebuild and upload
   after changing any setting.

### Broker settings

Use a separate broker account with read access to `floorplan/#` and `/floorplan/#`
and write access to the device's health topic. The client requests QoS 2 on
both filters at every connection. Set `MQTT_USERNAME` and `MQTT_PASSWORD`
to empty strings for anonymous access.

For **verified TLS**, use the broker's certificate hostname and supply the issuing
CA in PEM format. Replace the sample lines below with the complete certificate.
Keep the backslashes at line ends and the `\n` inside each quoted string.

```cpp
#define MQTT_BROKER_URI "mqtts://broker.example.org:8883"
#define MQTT_CA_CERT \
    "-----BEGIN CERTIFICATE-----\n" \
    "REPLACE_WITH_THE_BASE64_LINES_OF_YOUR_CA\n" \
    "-----END CERTIFICATE-----\n"
```

A missing CA produces `mqtts:// requires MQTT_CA_CERT`. For a TLS error in
the serial log, check that the broker sends the required intermediate
certificates, the CA is correct, and the hostname in the URI matches the
certificate. The device stays disconnected while verification fails.

For a broker that explicitly uses **cleartext MQTT**, set
`MQTT_BROKER_URI` to its `mqtt://` URI and leave `MQTT_CA_CERT` empty.
Traffic and credentials on that connection are unencrypted. The sketch
never changes protocols automatically.

## Wire and configure the strip

With power disconnected, connect the ESP32 data output through a 3.3 V to
5 V logic level shifter such as a 74AHCT125 to the strip's **DIN** end.
Use a 300–500 Ω series resistor near DIN. Use a 5 V supply sized for the
strip and join the supply, strip and ESP32 grounds. See
[Adafruit's wiring and power guidance](https://learn.adafruit.com/adafruit-neopixel-uberguide/best-practices).

| Setting in `Config.h` | Default | Effect |
| --- | --- | --- |
| `LED_DATA_PIN` | 18 | GPIO connected to the data line |
| `LED_BRIGHTNESS_CAP` | 64 | Master scale from 0 to 255 for readings and flashes. Zero blanks the strip. |
| `LED_SKIP` | 0 | Leading pixels to leave dark. The strip receives black for each of these. |
| `LEDS_PER_LAMP` | 3 | Consecutive pixels for each entry, at least one |
| `LAMP_NAMES` | 13 shop names | Editable array in physical order, starting at DIN after the skipped pixels |

Allow `LED_SKIP + number of lamps × LEDS_PER_LAMP` pixels. With two skipped
pixels and the default 13 shops, use 41 pixels. Pixels 1–2 stay dark,
Vestibule uses 3–5, Lobby uses 6–8, and Autobay uses 39–41.

### Default order and aliases

The array follows [WelcomePi's original strip](../WelcomePi/welcomepi/shop_indicators_strip_named.svg).
A single recognized shop name selects the sensor aliases in the table.

| Lamp | Shop | Sensor aliases |
| --- | --- | --- |
| 1 | Vestibule | front, hamshack |
| 2 | Lobby | lobby, kitchen, library |
| 3 | Classroom | class |
| 4 | Electronics | electronics |
| 5 | Lockers | lockers |
| 6 | Metalshop | metal, weld, grind, machineshop |
| 7 | Woodshop | wood |
| 8 | Backlot | backlot, general |
| 9 | Paint | paint |
| 10 | Podcast | podcast |
| 11 | Pool | pool |
| 12 | Textiles | textile, leather |
| 13 | Autobay | garage, auto |

The built-in list also recognizes Laser, Hall and Ramp by their own names.

### How the lamp array is parsed

Each string represents one lamp. To try this shorter layout, replace the
`LAMP_NAMES` array in `Config.h` and rebuild.

```cpp
static constexpr const char *LAMP_NAMES[] = {
    "Vestibule", "lobby|kitchen", "Woodshop", "northbench"
};
```

- **Shop name.** `"Vestibule"` matches `floorplan/front` and
  `floorplan/hamshack`. A shop name selects its aliases. It does not
  automatically add the display name to the topic search.
- **Explicit list.** A pipe separates literal sensor names and replaces the
  built-in lookup for that entry. `"Lobby"` accepts `floorplan/library`.
  Changing it to `"lobby|kitchen"` excludes that topic. With the new entry,
  `/floorplan/KITCHEN/motion` carrying `45` lights lamp 2 green at 45%
  when no other sensor is active.
- **Custom sensor.** A single name outside the catalog acts as a literal
  sensor name. `"northbench"` matches `floorplan/NorthBench2`.
- **Matching.** Spaces around names and letter case are ignored. A sensor
  name can occur anywhere in the topic. MQTT subscription filters themselves
  are case-sensitive. Use specific aliases to avoid unintended substring matches.

Each message goes to one lamp. Built-in shops take priority in
[WelcomePi's sensor order](../WelcomePi/welcomepi/shop_strip.py), independent
of wire order. For example, `floorplan/WELD/WOOD` goes to Metalshop when both
shops are configured. After those shops, explicit and custom entries compete
in array order. If two entries have the same priority the first wins.

## Readings and decay

Leading and trailing whitespace and case are ignored in the payload.

| Payload | Contribution of this exact topic |
| --- | --- |
| `on` or `100` | Green at 100% |
| Numeric value from 1 through 100, including decimals | Green at that percentage |
| `0`, `off` or `snow` | Clear this sensor |
| Other [CSS color names](ColorNames.h) | Named color at 100% |
| Unrecognized value | Leave the sensor and its last valid update time unchanged |

The strongest active reading sets the brightness percentage. Any active
[red shade](../WelcomePi/MQTT.MD#what-crosses-the-broker) wins the hue.
Within a priority group the strongest reading wins, with the most recent
breaking a tie. Red at 40% and green at 90% produce red at 90%. The master
cap scales each RGB channel. CSS `green` is `#008000` and `lime` is `#00ff00`.

Each exact topic has its own clock, including topics differing only in case
or a leading slash. Retained readings count on arrival. Every 60 seconds
the device subtracts 30 percentage points from each reading that has gone
at least 60 seconds without a valid update. At zero it frees that topic.
A lamp with no active readings goes dark.

### Two sensors on one lamp

Suppose the first decay check occurs at 60 seconds. Both topics below match
`"Woodshop"` through `wood`. The weaker reading is saved and can take over
even though it initially makes no visible change.

| Time | Incoming message or timer | Lamp | `mqttReceived` | `mqttParsed` |
| --- | --- | --- | --- | --- |
| 0 s | `floorplan/woodshop` sends `95` | Green 95% | 1 | 1 |
| 59 s | `floorplan/woodshop2` sends `80` | Green 95% | 2 | 1 |
| 60 s | The first reading decays to 65% | Green 80% | 2 | 1 |
| 61 s | `floorplan/woodshop2` sends `off` | Green 65% | 3 | 2 |

Storage is bounded to 64 active topics, 128 bytes per topic name and
64 bytes per payload. An oversized message is rejected as a whole. If the
table fills, new topics are rejected until a reading clears or expires.
Existing sensors continue to update.

## Outages and diagnostics

The first LED of **every** lamp flashes in sync every 10 seconds. Wi-Fi
loss takes precedence. Each flash lasts 200 ms with 200 ms between flashes.

| Signal | Meaning |
| --- | --- |
| One blue flash | Wi-Fi unavailable |
| Two amber flashes | Wi-Fi connected, MQTT disconnected |
| No flash | Both connected |

Decay continues during an outage, and the other LEDs show the current reading.
Flashes stop when connected. Check the serial log for connection changes,
subscription failures and runtime errors (`log_e`). A message that changes
a lamp's combined color or brightness generates one `log_i` entry.

### Device health

The default `MQTT_STATUS_PREFIX` is `health/ESP32OccupancyLamps`. The station
MAC completes the topic, for example `health/ESP32OccupancyLamps/00:C9:32:32:44:55`.
Subscribe before powering up to see the first report. Status and the last
will use **QoS 1 with retention disabled**.

An example report after 17 minutes follows. The heap fields give free bytes
and the largest available allocation in bytes.

```json
{"status":"online","uptimeSeconds":1020,"getFreeHeap":184320,"getMaxAllocHeap":110592,"mqttReceived":245,"mqttParsed":238}
```

The device reports on each MQTT connection and every 17 minutes thereafter.
The broker sends `{"status":"offline"}` when it detects an unexpected disconnect.
A new subscriber waits for the next event.

Both counters accumulate since boot. `mqttReceived` counts complete nonempty
incoming messages once, including unmatched and invalid messages.
`mqttParsed` counts only accepted messages that change a lamp. Valid repeats
refresh the sensor timestamp. Decay, outage flashes, connection events and
outgoing reports increment neither counter.

## Check the sketch

From this directory, with `Config.h` prepared, use Arduino IDE **Verify** or
the equivalent Arduino CLI command.

```sh
arduino-cli compile --fqbn esp32:esp32:esp32:FlashSize=4M,PSRAM=disabled,PartitionScheme=default,DebugLevel=info .
```

Run the portable C++ tests from the same directory on a development machine.

```sh
g++ -std=c++17 -Wall -Wextra -Werror -pedantic Occupancy.cpp tests/occupancy_test.cpp -o /tmp/occupancy-test
/tmp/occupancy-test
```

On a test broker, monitor the device topic and replay the two-sensor example.
Check LED order, the brightness cap and skipped pixels. Interrupt the broker
connection with Wi-Fi still up, then interrupt Wi-Fi. Verify both patterns,
reconnection, a fresh status report and a later 17-minute report. Check the
two heap values across repeated TLS reconnects.
