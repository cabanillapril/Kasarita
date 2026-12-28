#include "microphone.h"
#include "button.h"

#include <Arduino.h>
#include <esp_heap_caps.h>
#include "esphome/components/i2s_audio/i2s_audio.h"
#include "esphome/components/i2s_audio/microphone/i2s_audio_microphone.h"
#include "esphome/components/micro_wake_word/micro_wake_word.h"
#include <atomic>
#include <math.h>
#include <string>
#include <string.h>

#include "../../include/pins.h"

extern const uint8_t hey_kasarita_tflite_start[]
    asm("_binary_hey_kasarita_tflite_start");

namespace {
constexpr uint32_t SAMPLE_RATE_HZ = 16000;
constexpr uint32_t MAX_CAPTURE_MS = 10000;
constexpr size_t MAX_CAPTURE_SAMPLES =
    SAMPLE_RATE_HZ * MAX_CAPTURE_MS / 1000;
constexpr uint32_t SPEECH_RMS_THRESHOLD = 500;
constexpr uint32_t WAKE_RESPONSE_GRACE_MS = 2500;
constexpr uint32_t SILENCE_END_MS = 3000;
constexpr uint32_t NO_SPEECH_TIMEOUT_MS = 3500;
constexpr float WAKE_WORD_PROBABILITY_CUTOFF = 0.85f;
constexpr size_t WAKE_WORD_SLIDING_WINDOW = 5;
constexpr size_t WAKE_WORD_TENSOR_ARENA_BYTES = 50000;

esphome::i2s_audio::I2SAudioMicrophone wakeMicrophone;
esphome::micro_wake_word::MicroWakeWord wakeWord;
std::atomic<bool> microphoneReadyState{false};
std::atomic<bool> wakeWordReady{false};
std::atomic<bool> wakeWordEventPending{false};
std::atomic<bool> captureActive{false};
std::atomic<bool> captureComplete{false};

size_t captureSubscription = 0;
int16_t* captureBuffer = nullptr;
size_t captureSamples = 0;
bool captureHandsFree = false;
bool captureLimitReached = false;
bool speechDetected = false;
uint32_t capturePeakRms = 0;
uint32_t captureStartedAt = 0;
uint32_t lastSpeechAt = 0;

void finishCapture(bool limitReached)
{
    captureLimitReached = limitReached;
    captureActive.store(false, std::memory_order_release);
    captureComplete.store(true, std::memory_order_release);
}

void onMicrophoneAudio(const int16_t* samples, size_t sampleCount)
{
    if (!captureActive.load(std::memory_order_acquire)) {
        return;
    }

    if (!captureHandsFree && !buttonIsDown()) {
        finishCapture(false);
        return;
    }

    const size_t remaining = MAX_CAPTURE_SAMPLES - captureSamples;
    const size_t samplesToCopy =
        sampleCount < remaining ? sampleCount : remaining;
    memcpy(
        captureBuffer + captureSamples,
        samples,
        samplesToCopy * sizeof(int16_t)
    );
    captureSamples += samplesToCopy;

    const uint32_t now = millis();
    if (captureHandsFree) {
        uint64_t sumSquares = 0;
        for (size_t i = 0; i < samplesToCopy; ++i) {
            const int32_t sample = samples[i];
            sumSquares += static_cast<uint64_t>(sample * sample);
        }
        const uint32_t rms = samplesToCopy == 0
            ? 0
            : static_cast<uint32_t>(sqrtf(
                  static_cast<float>(sumSquares) / samplesToCopy
              ));

        if (rms > capturePeakRms) {
            capturePeakRms = rms;
        }
        if (rms >= SPEECH_RMS_THRESHOLD) {
            speechDetected = true;
            lastSpeechAt = now;
        }

        const uint32_t elapsed = now - captureStartedAt;
        if ((speechDetected &&
             elapsed >= WAKE_RESPONSE_GRACE_MS &&
             now - lastSpeechAt >= SILENCE_END_MS) ||
            (!speechDetected && elapsed >= NO_SPEECH_TIMEOUT_MS)) {
            finishCapture(false);
            return;
        }
    }

    if (captureSamples >= MAX_CAPTURE_SAMPLES) {
        finishCapture(true);
    }
}
}

void microphoneInit()
{
    wakeMicrophone.set_bclk_pin(static_cast<gpio_num_t>(I2S_BCLK_MIC));
    wakeMicrophone.set_lrclk_pin(static_cast<gpio_num_t>(I2S_LRC_MIC));
    wakeMicrophone.set_din_pin(static_cast<gpio_num_t>(I2S_DIN_MIC));
    wakeMicrophone.set_channel(
        I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_0, I2S_ROLE_MASTER)
    );
    wakeMicrophone.set_sample_rate(SAMPLE_RATE_HZ);
    wakeMicrophone.set_bits_per_sample(I2S_DATA_BIT_WIDTH_32BIT);
    wakeMicrophone.setup();

    if (wakeMicrophone.has_error()) {
        Serial.print("Wake-word microphone setup failed: ");
        Serial.println(wakeMicrophone.get_error_message().c_str());
        return;
    }

    captureSubscription = wakeMicrophone.subscribe(onMicrophoneAudio);
    if (captureSubscription == 0) {
        Serial.println("Could not subscribe to microphone audio for recording.");
        return;
    }

    microphoneReadyState.store(true, std::memory_order_release);

    wakeWord.set_microphone(&wakeMicrophone);
    wakeWord.set_features_step_size(10);
    wakeWord.add_wake_word_model(
        hey_kasarita_tflite_start,
        WAKE_WORD_PROBABILITY_CUTOFF,
        WAKE_WORD_SLIDING_WINDOW,
        "Hey Kasarita",
        WAKE_WORD_TENSOR_ARENA_BYTES
    );
    wakeWord.add_detection_callback([](std::string detectedWakeWord) {
        if (detectedWakeWord == "Hey Kasarita") {
            wakeWord.pause();
            wakeWordEventPending.store(true, std::memory_order_release);
        }
    });
    wakeWord.setup();

    if (wakeWord.has_error()) {
        Serial.print("Wake-word model setup failed: ");
        Serial.println(wakeWord.get_error_message().c_str());
        return;
    }

    wakeWord.start();
    wakeWordReady.store(true, std::memory_order_release);
    Serial.println("Hey Kasarita wake-word detection is ready.");
}

bool microphoneReady()
{
    return microphoneReadyState.load(std::memory_order_acquire);
}

bool wakeWordDetectionReady()
{
    return wakeWordReady.load(std::memory_order_acquire);
}

bool consumeWakeWordDetection()
{
    return wakeWordEventPending.exchange(false, std::memory_order_acq_rel);
}

void pauseWakeWordDetection()
{
    if (wakeWordDetectionReady()) {
        wakeWord.pause();
    }
}

void resumeWakeWordDetection()
{
    if (wakeWordDetectionReady()) {
        wakeWord.resume();
    }
}

bool beginAudioCapture(bool handsFree, bool continueCapture)
{
    if (captureActive.load(std::memory_order_acquire) ||
        captureComplete.load(std::memory_order_acquire) ||
        captureBuffer != nullptr ||
        captureSubscription == 0) {
        return false;
    }

    captureBuffer = static_cast<int16_t*>(heap_caps_malloc(
        MAX_CAPTURE_SAMPLES * sizeof(int16_t),
        MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT
    ));
    if (captureBuffer == nullptr) {
        Serial.println("Could not allocate the audio capture buffer in PSRAM.");
        return false;
    }

    captureSamples = 0;
    captureHandsFree = handsFree;
    captureLimitReached = false;
    if (!continueCapture) {
        speechDetected = false;
        capturePeakRms = 0;
        captureStartedAt = millis();
        lastSpeechAt = captureStartedAt;
    }
    captureActive.store(true, std::memory_order_release);
    return true;
}

bool audioCaptureComplete()
{
    return captureComplete.load(std::memory_order_acquire);
}

int16_t* takeAudioCapture(size_t& bytes, bool& limitReached)
{
    bytes = 0;
    limitReached = false;
    if (!audioCaptureComplete()) {
        return nullptr;
    }

    int16_t* completedBuffer = captureBuffer;
    bytes = captureSamples * sizeof(int16_t);
    limitReached = captureLimitReached;
    if (captureHandsFree) {
        Serial.printf("Hands-free audio peak RMS: %lu (speech threshold %lu).\n",
                      static_cast<unsigned long>(capturePeakRms),
                      static_cast<unsigned long>(SPEECH_RMS_THRESHOLD));
    }
    captureBuffer = nullptr;
    captureSamples = 0;
    captureComplete.store(false, std::memory_order_release);
    return completedBuffer;
}
