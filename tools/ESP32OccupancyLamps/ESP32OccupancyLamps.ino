// ESP32 Dev Module, 4 MB flash, PSRAM disabled. Copy Config.h.example to Config.h.
#include <Arduino.h>
#include <WiFi.h>
#include <esp_timer.h>
#include <esp32-hal-rmt.h>
#include <mqtt_client.h>

#include <atomic>
#include <mutex>
#include "Config.h"
#include "Occupancy.h"

using namespace lamps;

constexpr size_t LampCount = sizeof(LAMP_NAMES) / sizeof(LAMP_NAMES[0]);
static_assert(LampCount > 0 && LEDS_PER_LAMP > 0 && LED_SKIP >= 0, "Invalid strip layout");
static_assert(LED_BRIGHTNESS_CAP >= 0 && LED_BRIGHTNESS_CAP <= 255, "Brightness must be 0..255");
constexpr size_t LedCount = LED_SKIP + LampCount * LEDS_PER_LAMP;

static Signal signals[LampCount];
static Occupancy occupancy(LAMP_NAMES, signals, LampCount);
static std::mutex stateLock;  // MQTT callbacks run on a separate task.
static bool dirty = true;
static Message incoming;
static esp_mqtt_client_handle_t client;
static char statusTopic[sizeof(MQTT_STATUS_PREFIX) + 18];
static std::atomic<bool> mqttConnected{false};
static std::atomic<bool> reportDue{false};
static uint64_t nextReport;
static uint64_t nextDecay;
static bool stripReady;
static rmt_data_t frame[LedCount * 24 + 1];

static uint64_t uptimeMs() {
    return esp_timer_get_time() / 1000;
}

// WS2812B uses GRB, MSB first. One 20 MHz RMT tick is 50 ns.
static void encodePixel(size_t pixel, uint32_t rgb) {
    const uint32_t grb = ((rgb & 0xff00) << 8) | ((rgb & 0xff0000) >> 8) | (rgb & 0xff);
    for (size_t bit = 0; bit < 24; ++bit) {
        const unsigned high = (grb & (0x800000u >> bit)) ? 16 : 7;
        rmt_data_t &symbol = frame[pixel * 24 + bit];
        symbol.level0 = 1;
        symbol.duration0 = high;
        symbol.level1 = 0;
        symbol.duration1 = 25 - high;
    }
}

static void renderStrip(uint64_t now, bool wifi) {
    static Connection previous = Connection::Online;
    static uint64_t since;
    static uint32_t lastFlash;
    const Connection current = !wifi ? Connection::WifiDown :
        mqttConnected.load() ? Connection::Online : Connection::MqttDown;
    if (current != previous) {
        previous = current;
        since = now;
    }
    const uint32_t flash = flashColor(current, now - since);
    Signal snapshot[LampCount];
    {
        std::lock_guard<std::mutex> lock(stateLock);
        if (now >= nextDecay) {
            dirty |= occupancy.decay(now);
            nextDecay = now + DecayMs;
        }
        if (!stripReady || (!dirty && lastFlash == flash)) return;
        if (!rmtTransmitCompleted(LED_DATA_PIN)) return;
        memcpy(snapshot, signals, sizeof(snapshot));
        dirty = false;
    }
    lastFlash = flash;
    for (size_t i = 0; i < LampCount; ++i) {
        for (size_t j = 0; j < LEDS_PER_LAMP; ++j) {
            encodePixel(LED_SKIP + i * LEDS_PER_LAMP + j,
                        pixelColor(snapshot[i], flash, j, LED_BRIGHTNESS_CAP));
        }
    }
    if (!rmtWriteAsync(LED_DATA_PIN, frame, RMT_SYMBOLS_OF(frame))) {
        log_e("LED transmission failed");
        std::lock_guard<std::mutex> lock(stateLock);
        dirty = true;
    }
}

static void receiveReading(esp_mqtt_event_handle_t event) {
    if (!incoming.append(event->topic, event->topic_len, event->data, event->data_len,
                         event->current_data_offset, event->total_data_len)) return;

    Update update;
    {
        std::lock_guard<std::mutex> lock(stateLock);
        update = occupancy.receive(incoming, uptimeMs());
        if (update.result == Result::Changed) dirty = true;
    }
    if (update.result == Result::Changed) {
        log_i("%s -> lamp %u (%s) #%06lx %.2f%%", incoming.topic, unsigned(update.lamp + 1),
              LAMP_NAMES[update.lamp], (unsigned long)update.value.rgb, update.value.percent);
    } else if (update.result == Result::Full) {
        log_e("All %u sensor slots are active, ignoring new topic", unsigned(MaxReadings));
    } else if (update.result == Result::Invalid) {
        log_e("Invalid or oversized occupancy message");
    }
}

static void mqttEvent(void *, esp_event_base_t, int32_t id, void *data) {
    auto event = static_cast<esp_mqtt_event_handle_t>(data);
    switch (id) {
        case MQTT_EVENT_CONNECTED:
            log_e("MQTT connected, reporting to %s", statusTopic);
            incoming.reset();
            mqttConnected = true;
            reportDue = true;
            for (const char *filter : {"floorplan/#", "/floorplan/#"}) {
                if (esp_mqtt_client_subscribe_single(event->client, filter, 2) < 0)
                    log_e("MQTT subscribe failed for %s", filter);
            }
            break;
        case MQTT_EVENT_DISCONNECTED:
            mqttConnected = false;
            incoming.reset();
            log_e("MQTT disconnected, automatic reconnect enabled");
            break;
        case MQTT_EVENT_SUBSCRIBED:
            if ((event->error_handle && event->error_handle->error_type == MQTT_ERROR_TYPE_SUBSCRIBE_FAILED) ||
                (event->data_len && event->data && (uint8_t)event->data[0] >= 0x80))
                log_e("Broker rejected subscription %d", event->msg_id);
            break;
        case MQTT_EVENT_DATA:
            receiveReading(event);
            break;
        case MQTT_EVENT_ERROR:
            if (const auto err = event->error_handle) {
                log_e("MQTT error type=%d connection=%d TLS=0x%x certificate flags=0x%x socket=%d",
                      int(err->error_type), int(err->connect_return_code), unsigned(err->esp_tls_last_esp_err),
                      unsigned(err->esp_tls_cert_verify_flags), err->esp_transport_sock_errno);
            } else {
                log_e("MQTT connection error");
            }
            break;
    }
}

static bool configureMqtt() {
    const bool tls = strncmp(MQTT_BROKER_URI, "mqtts://", 8) == 0;
    if (!tls && strncmp(MQTT_BROKER_URI, "mqtt://", 7) != 0) {
        log_e("Expected an mqtt:// or mqtts:// URI");
        return false;
    }
    if (tls && !MQTT_CA_CERT[0]) {
        log_e("mqtts:// requires MQTT_CA_CERT");
        return false;
    }

    const String mac = WiFi.macAddress();
    size_t length = strlen(MQTT_STATUS_PREFIX);
    while (length && MQTT_STATUS_PREFIX[length - 1] == '/') --length;
    if (mac.length() != 17 || mac == "00:00:00:00:00:00" ||
        !length || strpbrk(MQTT_STATUS_PREFIX, "+#")) {
        log_e("Invalid Wi-Fi MAC or MQTT_STATUS_PREFIX");
        return false;
    }
    snprintf(statusTopic, sizeof(statusTopic), "%.*s/%s", int(length), MQTT_STATUS_PREFIX, mac.c_str());

    esp_mqtt_client_config_t config = {};
    config.broker.address.uri = MQTT_BROKER_URI;
    if (tls) config.broker.verification.certificate = MQTT_CA_CERT;
    if (MQTT_USERNAME[0]) config.credentials.username = MQTT_USERNAME;
    if (MQTT_PASSWORD[0]) config.credentials.authentication.password = MQTT_PASSWORD;
    config.session.last_will.topic = statusTopic;
    config.session.last_will.msg = "{\"status\":\"offline\"}";
    config.session.last_will.qos = 1;
    config.session.last_will.retain = false;
    config.network.reconnect_timeout_ms = 5000;
    config.outbox.limit = 8192;
    client = esp_mqtt_client_init(&config);
    if (!client || esp_mqtt_client_register_event(client, MQTT_EVENT_ANY, mqttEvent, nullptr) != ESP_OK) {
        log_e("Cannot initialize ESP-MQTT");
        if (client) esp_mqtt_client_destroy(client);
        client = nullptr;
        return false;
    }
    return true;
}

static void publishHealth(uint64_t now) {
    Counters counters;
    {
        std::lock_guard<std::mutex> lock(stateLock);
        counters = occupancy.counters();
    }
    char json[256];
    const int length = snprintf(json, sizeof(json),
        "{\"status\":\"online\",\"uptimeSeconds\":%llu,\"getFreeHeap\":%u,"
        "\"getMaxAllocHeap\":%u,\"mqttReceived\":%llu,\"mqttParsed\":%llu}",
        (unsigned long long)(now / 1000), unsigned(ESP.getFreeHeap()), unsigned(ESP.getMaxAllocHeap()),
        (unsigned long long)counters.received, (unsigned long long)counters.parsed);
    if (length <= 0 || size_t(length) >= sizeof(json) ||
        esp_mqtt_client_enqueue(client, statusTopic, json, length, 1, false, true) < 0) {
        log_e("Could not queue MQTT status");
        nextReport = now + 5000;
    } else {
        nextReport = now + StatusMs;
    }
}

void setup() {
    Serial.begin(115200);
    delay(500);
    nextDecay = uptimeMs() + DecayMs;
    stripReady = rmtInit(LED_DATA_PIN, RMT_TX_MODE, RMT_MEM_NUM_BLOCKS_1, 20000000);
    if (!stripReady) log_e("Cannot initialize RMT on pin %d", LED_DATA_PIN);
    for (size_t remaining = LED_SKIP; remaining; --remaining) encodePixel(remaining - 1, 0);
    // Final symbol holds the line low for 300 us to latch the strip.
    frame[LedCount * 24].duration0 = 3000;
    frame[LedCount * 24].duration1 = 3000;

    if (!WiFi.mode(WIFI_STA)) log_e("Cannot initialize Wi-Fi station");
    WiFi.setAutoReconnect(true);
    WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    delay(500);
    configureMqtt();
}

void loop() {
    static bool wifiWasUp = false;
    static bool started = false;
    static uint64_t wifiRetry = 15000;
    static uint64_t mqttRetry = 0;
    const uint64_t now = uptimeMs();
    const bool wifi = WiFi.status() == WL_CONNECTED;
    if (wifi != wifiWasUp) {
        wifiWasUp = wifi;
        log_e("Wi-Fi %s", wifi ? "connected" : "disconnected");
        wifiRetry = now + 15000;
    }
    if (!wifi && now >= wifiRetry) {
        log_e("Wi-Fi unavailable, retrying");
        WiFi.reconnect();
        wifiRetry = now + 15000;
    }
    if (wifi && client && !started && now >= mqttRetry) {
        started = esp_mqtt_client_start(client) == ESP_OK;
        if (!started) log_e("ESP-MQTT start failed, retrying");
        mqttRetry = now + 5000;
    }
    if (wifi && mqttConnected && (reportDue.exchange(false) || now >= nextReport))
        publishHealth(now);
    renderStrip(now, wifi);
    delay(10);
}
