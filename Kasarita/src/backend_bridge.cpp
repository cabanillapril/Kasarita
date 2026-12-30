#include "backend_bridge.h"
#include <WiFi.h>
#include <HTTPClient.h>
#include <WebSocketsClient.h>
#include <ArduinoJson.h>
#include <esp_heap_caps.h>
#include <esp_system.h>
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "hardware/speaker.h"
#include "../include/pins.h"
#include "kasarita_device_config.h"
#include <atomic>
#include <memory>
#include <string.h>

constexpr char WIFI_SSID[] = "esp32";
constexpr char WIFI_PASSWORD[] = "12345678";
constexpr char BACKEND_CHAT_URL[] = "http://192.168.137.1:8000/chat";
constexpr char BACKEND_AUDIO_URL[] = "http://192.168.137.1:8000/audio";
constexpr char BACKEND_TTS_URL[] = "http://192.168.137.1:8000/tts";
constexpr char BACKEND_WS_HOST[] = "192.168.137.1";
constexpr uint16_t BACKEND_WS_PORT = 8000;
constexpr char BACKEND_WS_PATH[] = "/ws/voice";
constexpr char BACKEND_CHIP_URL[] = "http://192.168.137.1:8000/auth/chip/verify";
constexpr char BACKEND_OPEN_TIMER_URL[] = "http://192.168.137.1:8000/study-sessions/open";
constexpr char BACKEND_STUDY_SESSIONS_URL[] = "http://192.168.137.1:8000/study-sessions";
constexpr char DEVICE_TOKEN[] = KASARITA_DEVICE_TOKEN;
constexpr uint32_t BACKEND_CHAT_TIMEOUT_MS = 60000;
constexpr uint16_t BACKEND_AUDIO_TIMEOUT_MS = 60000;
constexpr uint16_t BACKEND_TIMER_TIMEOUT_MS = 5000;
constexpr uint32_t SPEAKER_DMA_DRAIN_MS = (8UL * 1024UL * 1000UL) / 16000UL + 100UL;
constexpr uint32_t WEBSOCKET_CONNECT_TIMEOUT_MS = 5000;
constexpr uint32_t WEBSOCKET_REQUEST_TIMEOUT_MS = 120000;
constexpr size_t WEBSOCKET_AUDIO_CHUNK_BYTES = 4096;
constexpr UBaseType_t AUDIO_CHUNK_QUEUE_LENGTH = 16;
String chipAuthToken;

namespace {
struct AudioChunk
{
    size_t size;
};

struct VoiceStreamContext
{
    QueueHandle_t audioChunks = nullptr;
    SemaphoreHandle_t playbackDone = nullptr;
    std::atomic<bool> connected{false};
    std::atomic<bool> requestSent{false};
    std::atomic<bool> completed{false};
    std::atomic<bool> failed{false};
    std::atomic<bool> playbackFailed{false};
    std::atomic<bool> playbackStarted{false};
    bool hasAnswer = false;
    String status;
    String errorStep;
    void (*onPlaybackStarted)() = nullptr;
};

WebSocketsClient voiceSocket;
VoiceStreamContext* activeVoiceStream = nullptr;

void addDeviceTokenHeader(HTTPClient& http)
{
    if (DEVICE_TOKEN[0] != '\0') {
        http.addHeader("X-Device-Token", DEVICE_TOKEN);
    }
}

void freeAudioQueue(VoiceStreamContext& context)
{
    AudioChunk* chunk = nullptr;
    while (xQueueReceive(context.audioChunks, &chunk, 0) == pdTRUE) {
        heap_caps_free(chunk);
    }
}

void audioPlaybackWorker(void* parameter)
{
    VoiceStreamContext& context =
        *static_cast<VoiceStreamContext*>(parameter);
    bool speakerEnabled = false;

    while (!context.failed.load(std::memory_order_acquire) &&
           !context.playbackFailed.load(std::memory_order_acquire)) {
        AudioChunk* chunk = nullptr;
        if (xQueueReceive(
                context.audioChunks,
                &chunk,
                pdMS_TO_TICKS(100)
            ) != pdTRUE) {
            if (context.completed.load(std::memory_order_acquire)) {
                break;
            }
            continue;
        }
        if (chunk == nullptr) {
            continue;
        }

        if (!speakerEnabled) {
            digitalWrite(I2S_SD_SPK, HIGH);
            delay(10);
            speakerEnabled = true;
        }

        const uint8_t* audio = reinterpret_cast<const uint8_t*>(chunk + 1);
        size_t bytesWritten = 0;
        while (bytesWritten < chunk->size) {
            size_t written = 0;
            if (!writeSpeakerAudio(
                    reinterpret_cast<const int16_t*>(audio + bytesWritten),
                    chunk->size - bytesWritten,
                    written
                )) {
                context.playbackFailed.store(true, std::memory_order_release);
                break;
            }
            bytesWritten += written;
            if (!context.playbackStarted.exchange(true, std::memory_order_acq_rel)) {
                if (context.onPlaybackStarted != nullptr) {
                    context.onPlaybackStarted();
                }
            }
        }
        heap_caps_free(chunk);
    }

    freeAudioQueue(context);
    if (speakerEnabled && !context.playbackFailed.load(std::memory_order_acquire)) {
        delay(SPEAKER_DMA_DRAIN_MS);
    }
    digitalWrite(I2S_SD_SPK, LOW);
    xSemaphoreGive(context.playbackDone);
    vTaskDelete(nullptr);
}

bool enqueueAudioFrame(VoiceStreamContext& context, uint8_t* payload, size_t length)
{
    if (length == 0 || length % sizeof(int16_t) != 0 ||
        length > WEBSOCKET_AUDIO_CHUNK_BYTES) {
        context.errorStep = "audio_frame";
        context.failed.store(true, std::memory_order_release);
        return false;
    }

    auto* chunk = static_cast<AudioChunk*>(heap_caps_malloc(
        sizeof(AudioChunk) + length,
        MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT
    ));
    if (chunk == nullptr) {
        context.errorStep = "audio_buffer";
        context.failed.store(true, std::memory_order_release);
        return false;
    }
    chunk->size = length;
    memcpy(chunk + 1, payload, length);

    while (!context.failed.load(std::memory_order_acquire) &&
           !context.playbackFailed.load(std::memory_order_acquire)) {
        if (xQueueSend(
                context.audioChunks,
                &chunk,
                pdMS_TO_TICKS(100)
            ) == pdTRUE) {
            return true;
        }
    }
    heap_caps_free(chunk);
    context.errorStep = context.playbackFailed.load(std::memory_order_acquire)
        ? "playback"
        : "audio_buffer";
    context.failed.store(true, std::memory_order_release);
    return false;
}

void handleVoiceSocketEvent(WStype_t type, uint8_t* payload, size_t length)
{
    VoiceStreamContext* context = activeVoiceStream;
    if (context == nullptr) {
        return;
    }

    if (type == WStype_CONNECTED) {
        context->connected.store(true, std::memory_order_release);
        return;
    }
    if (type == WStype_DISCONNECTED || type == WStype_ERROR) {
        if (!context->completed.load(std::memory_order_acquire)) {
            context->errorStep = context->requestSent.load(std::memory_order_acquire)
                ? "stream"
                : "connect";
            context->failed.store(true, std::memory_order_release);
        }
        return;
    }
    if (type == WStype_BIN) {
        enqueueAudioFrame(*context, payload, length);
        return;
    }
    if (type != WStype_TEXT) {
        return;
    }

    DynamicJsonDocument event(768);
    if (deserializeJson(event, payload, length)) {
        context->errorStep = "protocol";
        context->failed.store(true, std::memory_order_release);
        return;
    }
    const char* eventType = event["type"] | "";
    if (strcmp(eventType, "tts_start") == 0) {
        if (event["sample_rate"] != 16000 ||
            event["channels"] != 1 ||
            String(event["encoding"] | "") != "pcm_s16le") {
            context->errorStep = "audio_format";
            context->failed.store(true, std::memory_order_release);
        }
    } else if (strcmp(eventType, "complete") == 0) {
        context->status = event["status"] | "error";
        context->hasAnswer = event["has_audio"] | false;
        context->completed.store(true, std::memory_order_release);
    } else if (strcmp(eventType, "error") == 0) {
        context->errorStep = event["step"] | "server";
        context->failed.store(true, std::memory_order_release);
    }
}
}

bool initNetwork()
{
    WiFi.mode(WIFI_STA);
    WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

    Serial.println("Connecting to WiFi...");
    unsigned long start = millis();
    while (WiFi.status() != WL_CONNECTED && millis() - start < 15000) {
        delay(500);
        Serial.print('.');
    }

    if (WiFi.status() == WL_CONNECTED) {
        Serial.println();
        Serial.print("WiFi connected: ");
        Serial.println(WiFi.localIP());
        return true;
    }

    Serial.println();
    Serial.println("WiFi connection timed out");
    return false;
}

bool sendCommandToBackend(const String& command, String& response)
{
    if (WiFi.status() != WL_CONNECTED) {
        response = "WiFi not connected";
        return false;
    }

    HTTPClient http;
    Serial.print("Sending to backend: ");
    Serial.println(BACKEND_CHAT_URL);

    http.begin(BACKEND_CHAT_URL);
    http.setTimeout(BACKEND_CHAT_TIMEOUT_MS);
    http.addHeader("Content-Type", "application/json");
    addDeviceTokenHeader(http);
    if (!chipAuthToken.isEmpty()) {
        http.addHeader("Authorization", String("Bearer ") + chipAuthToken);
    }

    DynamicJsonDocument doc(512);
    doc["text"] = command;
    doc["device_id"] = "esp32-s3";

    String payload;
    serializeJson(doc, payload);

    int httpCode = http.POST(payload);
    Serial.print("HTTP code: ");
    Serial.println(httpCode);

    if (httpCode > 0) {
        String body = http.getString();
        http.end();

        DynamicJsonDocument responseDoc(1024);
        DeserializationError error = deserializeJson(responseDoc, body);
        if (!error) {
            if (responseDoc.containsKey("reply")) {
                response = responseDoc["reply"].as<String>();
                return true;
            }
        }

        response = body;
        return false;
    }

    const String error = http.errorToString(httpCode);
    http.end();
    response = String("HTTP request failed: ") + error;
    Serial.print("HTTP error: ");
    Serial.println(error);
    return false;
}

bool readOpenStudyTimer(DeviceStudyTimer& timer, bool& hasTimer, String& error)
{
    hasTimer = false;
    error = "";
    if (WiFi.status() != WL_CONNECTED) {
        error = "WiFi not connected";
        return false;
    }

    HTTPClient http;
    http.begin(BACKEND_OPEN_TIMER_URL);
    http.setTimeout(BACKEND_TIMER_TIMEOUT_MS);
    addDeviceTokenHeader(http);
    if (!chipAuthToken.isEmpty()) {
        http.addHeader("Authorization", String("Bearer ") + chipAuthToken);
    }

    const int status = http.GET();
    const String body = http.getString();
    http.end();
    if (status != HTTP_CODE_OK) {
        DynamicJsonDocument errorDoc(512);
        if (!deserializeJson(errorDoc, body)) {
            error = errorDoc["detail"] | "Could not read the open study timer.";
        } else {
            error = String("Timer status request failed (HTTP ") + status + ").";
        }
        return false;
    }

    DynamicJsonDocument responseDoc(2048);
    const DeserializationError parseError = deserializeJson(responseDoc, body);
    if (parseError) {
        error = String("Invalid timer status response: ") + parseError.c_str();
        return false;
    }

    JsonObjectConst session = responseDoc["session"].as<JsonObjectConst>();
    if (session.isNull()) {
        return true;
    }
    if (!session["id"].is<const char*>() ||
        !session["remaining_seconds"].is<uint32_t>()) {
        error = "Timer status response is missing required fields.";
        return false;
    }

    timer.id = session["id"].as<String>();
    timer.subject = session["subject_name"] | "Study";
    timer.remainingSeconds = session["remaining_seconds"].as<uint32_t>();
    timer.paused = session["is_paused"] | false;
    hasTimer = true;
    return true;
}

bool controlStudyTimer(const String& sessionId, const char* action, String& error)
{
    error = "";
    if (WiFi.status() != WL_CONNECTED) {
        error = "WiFi not connected";
        return false;
    }
    if (sessionId.isEmpty() || action == nullptr ||
        (strcmp(action, "pause") != 0 &&
         strcmp(action, "resume") != 0 &&
         strcmp(action, "stop") != 0)) {
        error = "Invalid study timer action.";
        return false;
    }

    HTTPClient http;
    const String url = String(BACKEND_STUDY_SESSIONS_URL) + "/" +
                       sessionId + "/" + action;
    http.begin(url);
    http.setTimeout(BACKEND_TIMER_TIMEOUT_MS);
    http.addHeader("Content-Type", "application/json");
    addDeviceTokenHeader(http);
    if (!chipAuthToken.isEmpty()) {
        http.addHeader("Authorization", String("Bearer ") + chipAuthToken);
    }

    const int status = http.POST("");
    const String body = http.getString();
    http.end();
    if (status == HTTP_CODE_OK) {
        return true;
    }

    DynamicJsonDocument errorDoc(512);
    if (!deserializeJson(errorDoc, body)) {
        error = errorDoc["detail"] | "Could not control the study timer.";
    } else {
        error = String("Timer control request failed (HTTP ") + status + ").";
    }
    return false;
}

bool verifyChipWithBackend(const String& uid, String& response)
{
    if (WiFi.status() != WL_CONNECTED || uid.isEmpty()) {
        response = "RFID verification unavailable";
        Serial.println("RFID verification skipped: WiFi disconnected or UID empty.");
        return false;
    }

    chipAuthToken = "";
    HTTPClient http;
    Serial.print("Verifying RFID UID at: ");
    Serial.println(BACKEND_CHIP_URL);
    http.begin(BACKEND_CHIP_URL);
    http.setTimeout(10000);
    http.addHeader("Content-Type", "application/json");
    DynamicJsonDocument request(256);
    request["chip_uid"] = uid;
    String payload;
    serializeJson(request, payload);
    const int status = http.POST(payload);
    response = http.getString();
    Serial.print("RFID verification HTTP status: ");
    Serial.println(status);
    http.end();
    if (status == HTTP_CODE_OK) {
        DynamicJsonDocument responseDoc(512);
        if (!deserializeJson(responseDoc, response) &&
            responseDoc["access_token"].is<String>()) {
            chipAuthToken = responseDoc["access_token"].as<String>();
        } else {
            Serial.println("RFID verification did not return a session token.");
        }
    }
    return status == HTTP_CODE_OK;
}

String createVoiceRequestId()
{
    String requestId = String(esp_random(), HEX);
    requestId += String(millis(), HEX);
    return requestId;
}

VoiceStreamResult streamAudioToBackend(
    const int16_t* audio,
    size_t bytes,
    const String& requestId,
    String& response,
    bool& hasAnswer,
    String& errorStep,
    void (*onPlaybackStarted)())
{
    hasAnswer = false;
    errorStep = "";
    if (WiFi.status() != WL_CONNECTED ||
        audio == nullptr ||
        bytes == 0 ||
        bytes % sizeof(int16_t) != 0 ||
        bytes > 320000) {
        errorStep = "connect";
        return VoiceStreamResult::UNAVAILABLE;
    }

    VoiceStreamContext context;
    context.audioChunks = xQueueCreate(
        AUDIO_CHUNK_QUEUE_LENGTH,
        sizeof(AudioChunk*)
    );
    context.playbackDone = xSemaphoreCreateBinary();
    context.onPlaybackStarted = onPlaybackStarted;
    if (context.audioChunks == nullptr || context.playbackDone == nullptr) {
        if (context.audioChunks != nullptr) {
            vQueueDelete(context.audioChunks);
        }
        if (context.playbackDone != nullptr) {
            vSemaphoreDelete(context.playbackDone);
        }
        errorStep = "audio_buffer";
        return VoiceStreamResult::UNAVAILABLE;
    }

    TaskHandle_t playbackTask = nullptr;
    if (xTaskCreate(
            audioPlaybackWorker,
            "audio-playback",
            4096,
            &context,
            2,
            &playbackTask
        ) != pdPASS) {
        vQueueDelete(context.audioChunks);
        vSemaphoreDelete(context.playbackDone);
        errorStep = "audio_task";
        return VoiceStreamResult::UNAVAILABLE;
    }

    activeVoiceStream = &context;
    voiceSocket.onEvent(handleVoiceSocketEvent);
    voiceSocket.setReconnectInterval(0);

    String headers;
    if (DEVICE_TOKEN[0] != '\0') {
        headers += "X-Device-Token: ";
        headers += DEVICE_TOKEN;
        headers += "\r\n";
    }
    if (!chipAuthToken.isEmpty()) {
        headers += "Authorization: Bearer ";
        headers += chipAuthToken;
        headers += "\r\n";
    }
    headers += "X-Device-Id: esp32-s3\r\n";
    voiceSocket.setExtraHeaders(headers.c_str());
    voiceSocket.begin(BACKEND_WS_HOST, BACKEND_WS_PORT, BACKEND_WS_PATH);

    const uint32_t connectStartedAt = millis();
    while (!context.connected.load(std::memory_order_acquire) &&
           !context.failed.load(std::memory_order_acquire) &&
           millis() - connectStartedAt < WEBSOCKET_CONNECT_TIMEOUT_MS) {
        voiceSocket.loop();
        delay(2);
    }

    bool requestSent = false;
    if (context.connected.load(std::memory_order_acquire)) {
        DynamicJsonDocument startMessage(256);
        startMessage["type"] = "start";
        startMessage["request_id"] = requestId;
        String startPayload;
        serializeJson(startMessage, startPayload);

        bool sent = voiceSocket.sendTXT(startPayload);
        const uint8_t* audioBytes = reinterpret_cast<const uint8_t*>(audio);
        for (size_t offset = 0; sent && offset < bytes;) {
            const size_t chunkSize = min(
                WEBSOCKET_AUDIO_CHUNK_BYTES,
                bytes - offset
            ) & ~static_cast<size_t>(1);
            sent = voiceSocket.sendBIN(
                const_cast<uint8_t*>(audioBytes + offset),
                chunkSize
            );
            offset += chunkSize;
        }
        if (sent) {
            sent = voiceSocket.sendTXT("{\"type\":\"audio_end\"}");
        }
        requestSent = sent;
        context.requestSent.store(requestSent, std::memory_order_release);
        if (!sent) {
            context.errorStep = "audio_upload";
            context.failed.store(true, std::memory_order_release);
        }
    } else {
        context.errorStep = "connect";
        context.failed.store(true, std::memory_order_release);
    }

    const uint32_t responseStartedAt = millis();
    while (requestSent &&
           !context.completed.load(std::memory_order_acquire) &&
           !context.failed.load(std::memory_order_acquire) &&
           millis() - responseStartedAt < WEBSOCKET_REQUEST_TIMEOUT_MS) {
        voiceSocket.loop();
        if (context.playbackFailed.load(std::memory_order_acquire)) {
            context.errorStep = "playback";
            context.failed.store(true, std::memory_order_release);
            break;
        }
        delay(2);
    }
    if (requestSent &&
        !context.completed.load(std::memory_order_acquire) &&
        !context.failed.load(std::memory_order_acquire)) {
        context.errorStep = "timeout";
        context.failed.store(true, std::memory_order_release);
    }

    context.completed.store(true, std::memory_order_release);
    xSemaphoreTake(context.playbackDone, portMAX_DELAY);
    voiceSocket.disconnect();
    activeVoiceStream = nullptr;

    const bool playbackFailed =
        context.playbackFailed.load(std::memory_order_acquire);
    const bool streamFailed = context.failed.load(std::memory_order_acquire);
    const bool streamCompleted =
        context.completed.load(std::memory_order_acquire) &&
        !streamFailed &&
        !playbackFailed &&
        requestSent;

    if (!requestSent) {
        errorStep = context.errorStep.isEmpty() ? "connect" : context.errorStep;
        response = "Voice WebSocket unavailable";
    } else if (playbackFailed || streamFailed || !streamCompleted) {
        errorStep = context.errorStep.isEmpty() ? "stream" : context.errorStep;
        response = "Voice stream failed";
    } else {
        response = context.status;
        hasAnswer = context.hasAnswer;
        if (context.status == "no_speech") {
            response = "No speech was detected.";
        }
    }

    vQueueDelete(context.audioChunks);
    vSemaphoreDelete(context.playbackDone);
    if (!requestSent) {
        return VoiceStreamResult::UNAVAILABLE;
    }
    return streamCompleted
        ? VoiceStreamResult::COMPLETED
        : VoiceStreamResult::FAILED;
}

bool sendAudioToBackend(
    const int16_t* audio,
    size_t bytes,
    const String& requestId,
    String& response,
    bool& hasAnswer)
{
    hasAnswer = false;
    if (WiFi.status() != WL_CONNECTED) {
        response = "WiFi not connected";
        return false;
    }

    if (audio == nullptr || bytes == 0 || bytes % sizeof(int16_t) != 0) {
        response = "Invalid audio buffer";
        return false;
    }

    HTTPClient http;
    http.begin(BACKEND_AUDIO_URL);
    http.setTimeout(BACKEND_AUDIO_TIMEOUT_MS);
    http.addHeader("Content-Type", "audio/pcm");
    http.addHeader("X-Device-Id", "esp32-s3");
    http.addHeader("X-Request-Id", requestId);
    addDeviceTokenHeader(http);
    if (!chipAuthToken.isEmpty()) {
        http.addHeader("Authorization", String("Bearer ") + chipAuthToken);
    }

    uint8_t* payload = reinterpret_cast<uint8_t*>(const_cast<int16_t*>(audio));
    const uint32_t requestStartedAt = millis();
    Serial.printf("Audio/STT request started: uploading %u bytes to %s\n",
                  static_cast<unsigned int>(bytes),
                  BACKEND_AUDIO_URL);
    int httpCode = http.POST(payload, bytes);
    Serial.printf("Audio/STT response after %lu ms: HTTP %d\n",
                  static_cast<unsigned long>(millis() - requestStartedAt),
                  httpCode);
    Serial.print("Audio HTTP code: ");
    Serial.println(httpCode);
    if (httpCode <= 0) {
        const String error = http.errorToString(httpCode);
        response = String("Audio upload failed: ") + error;
        Serial.printf("Audio upload failed after sending %u bytes: %d (%s)\n",
                      static_cast<unsigned int>(bytes),
                      httpCode,
                      error.c_str());
        http.end();
        return false;
    }

    String body = http.getString();
    http.end();
    DynamicJsonDocument responseDoc(4096);
    DeserializationError error = deserializeJson(responseDoc, body);
    if (error) {
        response = body;
        return false;
    }

    if (responseDoc["answer"].is<String>() && !responseDoc["answer"].as<String>().isEmpty()) {
        response = responseDoc["answer"].as<String>();
        hasAnswer = true;
    } else if (responseDoc["transcript"].is<String>() &&
               !responseDoc["transcript"].as<String>().isEmpty()) {
        response = responseDoc["transcript"].as<String>();
    } else if (responseDoc["message"].is<String>()) {
        response = responseDoc["message"].as<String>();
    } else {
        response = "No speech was detected.";
    }

    String status = responseDoc["status"].as<String>();
    return status == "accepted" || status == "transcribed" ||
           status == "answered" || status == "action_completed" ||
           status == "note_saved";
}

bool speakTextWithBackend(
    const String& text,
    String& error,
    void (*onPlaybackStarted)(),
    const String& requestId)
{
    if (WiFi.status() != WL_CONNECTED) {
        error = "WiFi not connected";
        return false;
    }

    HTTPClient http;
    const char* responseHeaders[] = {"Content-Type", "X-Audio-Sample-Rate"};
    http.collectHeaders(responseHeaders, 2);
    http.begin(BACKEND_TTS_URL);
    http.setTimeout(60000);
    http.addHeader("Content-Type", "application/json");
    http.addHeader("X-Device-Id", "esp32-s3");
    if (!requestId.isEmpty()) {
        http.addHeader("X-Request-Id", requestId);
    }
    addDeviceTokenHeader(http);
    if (!chipAuthToken.isEmpty()) {
        http.addHeader("Authorization", String("Bearer ") + chipAuthToken);
    }

    DynamicJsonDocument requestDoc(2048);
    requestDoc["text"] = text;
    String payload;
    serializeJson(requestDoc, payload);

    const uint32_t requestStartedAt = millis();
    Serial.println("TTS request started.");
    const int httpCode = http.POST(payload);
    Serial.printf("TTS response received after %lu ms: HTTP %d\n",
                  static_cast<unsigned long>(millis() - requestStartedAt),
                  httpCode);
    if (httpCode != HTTP_CODE_OK) {
        Serial.printf("TTS HTTP request failed: %d\n", httpCode);
        error = "TTS request failed";
        http.end();
        return false;
    }

    const String contentType = http.header("Content-Type");
    const String sampleRate = http.header("X-Audio-Sample-Rate");
    const int contentLength = http.getSize();
    Serial.printf("TTS response: type=%s rate=%s bytes=%d\n",
                  contentType.c_str(), sampleRate.c_str(), contentLength);
    if (!contentType.startsWith("audio/pcm") || sampleRate != "16000" ||
        contentLength <= 0 || contentLength % 2 != 0) {
        error = "Invalid TTS audio response";
        http.end();
        return false;
    }

    WiFiClient* stream = http.getStreamPtr();
    stream->setTimeout(10000);
    const size_t audioLength = static_cast<size_t>(contentLength);
    struct PcmBufferDeleter {
        void operator()(uint8_t* buffer) const
        {
            heap_caps_free(buffer);
        }
    };
    std::unique_ptr<uint8_t, PcmBufferDeleter> pcmBuffer(
        static_cast<uint8_t*>(heap_caps_malloc(
            audioLength,
            MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT
        ))
    );
    if (!pcmBuffer) {
        error = "Could not allocate TTS buffer in PSRAM";
        http.end();
        return false;
    }

    size_t bytesReceived = 0;
    while (bytesReceived < audioLength) {
        if (stream->available() <= 0 && !http.connected()) {
            break;
        }
        const size_t count = stream->readBytes(
            pcmBuffer.get() + bytesReceived,
            audioLength - bytesReceived
        );
        if (count == 0) {
            break;
        }
        bytesReceived += count;
    }
    if (bytesReceived != audioLength) {
        Serial.printf(
            "TTS download interrupted after %u of %u bytes.\n",
            static_cast<unsigned int>(bytesReceived),
            static_cast<unsigned int>(audioLength)
        );
        error = "TTS audio download was interrupted";
        http.end();
        return false;
    }

    bool playbackOk = true;
    bool playbackStarted = false;
    digitalWrite(I2S_SD_SPK, HIGH);
    delay(10);
    const uint32_t playbackStartedAt = millis();
    size_t bytesPlayed = 0;
    while (bytesPlayed < audioLength) {
        const size_t chunkSize =
            min(static_cast<size_t>(4096), audioLength - bytesPlayed) &
            ~static_cast<size_t>(1);
        size_t bytesWritten = 0;
        while (bytesWritten < chunkSize) {
            size_t written = 0;
            const bool writeResult = writeSpeakerAudio(
                reinterpret_cast<const int16_t*>(
                    pcmBuffer.get() + bytesPlayed + bytesWritten
                ),
                chunkSize - bytesWritten,
                written
            );
            if (!writeResult) {
                playbackOk = false;
                break;
            }
            bytesWritten += written;
            if (!playbackStarted) {
                playbackStarted = true;
                if (onPlaybackStarted != nullptr) {
                    onPlaybackStarted();
                }
            }
        }
        if (!playbackOk) {
            break;
        }
        bytesPlayed += chunkSize;
    }
    if (playbackOk && bytesPlayed == audioLength) {
        delay(SPEAKER_DMA_DRAIN_MS);
    }
    digitalWrite(I2S_SD_SPK, LOW);
    http.end();

    if (!playbackOk || bytesPlayed != audioLength) {
        error = "TTS audio playback was interrupted";
        Serial.printf(
            "TTS playback failed with %u bytes remaining.\n",
            static_cast<unsigned int>(audioLength - bytesPlayed)
        );
        return false;
    }
    Serial.printf("TTS playback completed in %lu ms.\n",
                  static_cast<unsigned long>(millis() - playbackStartedAt));
    return true;
}
