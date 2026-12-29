#include "speaker.h"

#include <Arduino.h>
#include <driver/i2s_std.h>
#include <math.h>

#include "../../include/pins.h"

namespace {
constexpr uint32_t SPEAKER_STARTUP_MS = 10;
constexpr uint32_t SPEAKER_DRAIN_MARGIN_MS = 10;
constexpr uint32_t SAMPLE_RATE_HZ = 16000;
constexpr float TONE_TWO_PI = 6.28318530718f;
constexpr int16_t TONE_PEAK_AMPLITUDE = 7000;
constexpr uint32_t TONE_FADE_MS = 5;
i2s_chan_handle_t txChannel = nullptr;
}

bool speakerInit()
{
    pinMode(I2S_SD_SPK, OUTPUT);
    digitalWrite(I2S_SD_SPK, LOW);

    i2s_chan_config_t channelConfig =
        I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_1, I2S_ROLE_MASTER);
    channelConfig.dma_desc_num = 8;
    channelConfig.dma_frame_num = 1024;

    esp_err_t result = i2s_new_channel(
        &channelConfig,
        &txChannel,
        nullptr
    );
    if (result != ESP_OK) {
        Serial.printf("Speaker I2S channel creation failed: %s\n", esp_err_to_name(result));
        return false;
    }

    i2s_std_config_t standardConfig = {
        .clk_cfg = I2S_STD_CLK_DEFAULT_CONFIG(SAMPLE_RATE_HZ),
        .slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(
            I2S_DATA_BIT_WIDTH_16BIT,
            I2S_SLOT_MODE_MONO
        ),
        .gpio_cfg = {
            .mclk = I2S_GPIO_UNUSED,
            .bclk = static_cast<gpio_num_t>(I2S_BCLK_SPK),
            .ws = static_cast<gpio_num_t>(I2S_LRC_SPK),
            .dout = static_cast<gpio_num_t>(I2S_DOUT_SPK),
            .din = I2S_GPIO_UNUSED,
            .invert_flags = {},
        },
    };
    standardConfig.slot_cfg.slot_mask = I2S_STD_SLOT_LEFT;

    result = i2s_channel_init_std_mode(txChannel, &standardConfig);
    if (result != ESP_OK) {
        Serial.printf("Speaker I2S pin setup failed: %s\n", esp_err_to_name(result));
        i2s_del_channel(txChannel);
        txChannel = nullptr;
        return false;
    }

    result = i2s_channel_enable(txChannel);
    if (result != ESP_OK) {
        Serial.printf("Speaker I2S enable failed: %s\n", esp_err_to_name(result));
        i2s_del_channel(txChannel);
        txChannel = nullptr;
        return false;
    }

    Serial.println("Speaker I2S initialized at 16 kHz.");
    return true;
}




void playAudio(
int16_t* buffer,
size_t bytes
)
{


digitalWrite(
I2S_SD_SPK,
HIGH
);
delay(SPEAKER_STARTUP_MS);



size_t written = 0;
i2s_channel_write(txChannel, buffer, bytes, &written, portMAX_DELAY);



digitalWrite(
I2S_SD_SPK,
LOW
);

}

bool writeSpeakerAudio(
const int16_t* buffer,
size_t bytes,
size_t& written
)
{
    if (txChannel == nullptr || buffer == nullptr || bytes == 0) {
        written = 0;
        return false;
    }

    written = 0;
    const esp_err_t result = i2s_channel_write(
        txChannel,
        buffer,
        bytes,
        &written,
        portMAX_DELAY
    );
    return result == ESP_OK && written > 0;
}

void playTone(
uint32_t frequency,
uint32_t durationMs
)
{
    if (txChannel == nullptr || frequency == 0 || durationMs == 0) {
        return;
    }

    const size_t chunkSize = 256;
    int16_t buffer[chunkSize];
    const uint32_t totalSamples = (SAMPLE_RATE_HZ * durationMs) / 1000;
    const uint32_t fadeSamples = min(
        (SAMPLE_RATE_HZ * TONE_FADE_MS) / 1000,
        totalSamples / 2
    );
    const float phaseStep = TONE_TWO_PI * frequency / SAMPLE_RATE_HZ;
    float phase = 0.0f;

    digitalWrite(I2S_SD_SPK, HIGH);

    for (uint32_t sent = 0; sent < totalSamples;) {
        size_t count = chunkSize;
        if (sent + count > totalSamples) {
            count = totalSamples - sent;
        }

        for (size_t i = 0; i < count; ++i) {
            const uint32_t sampleIndex = sent + i;
            float envelope = 1.0f;
            if (fadeSamples > 0) {
                envelope = min(
                    1.0f,
                    min(
                        static_cast<float>(sampleIndex) / fadeSamples,
                        static_cast<float>(totalSamples - 1 - sampleIndex) /
                            fadeSamples
                    )
                );
            }
            buffer[i] = static_cast<int16_t>(
                sinf(phase) * TONE_PEAK_AMPLITUDE * envelope
            );
            phase += phaseStep;
            if (phase >= TONE_TWO_PI) {
                phase -= TONE_TWO_PI;
            }
        }

        size_t bytesWritten = 0;
        const size_t bytesToWrite = count * sizeof(int16_t);
        while (bytesWritten < bytesToWrite) {
            size_t written = 0;
            const esp_err_t result = i2s_channel_write(
                txChannel,
                reinterpret_cast<const uint8_t*>(buffer) + bytesWritten,
                bytesToWrite - bytesWritten,
                &written,
                portMAX_DELAY
            );
            if (result != ESP_OK) {
                Serial.printf("Tone I2S write failed: %s\n", esp_err_to_name(result));
                digitalWrite(I2S_SD_SPK, LOW);
                return;
            }
            if (written == 0) {
                Serial.println("Tone I2S write returned no data.");
                digitalWrite(I2S_SD_SPK, LOW);
                return;
            }
            bytesWritten += written;
        }
        sent += count;
    }

    delay(durationMs + SPEAKER_DRAIN_MARGIN_MS);
    digitalWrite(I2S_SD_SPK, LOW);
}

void playCardAcceptedTone()
{
    playTone(1047, 75);
    delay(35);
    playTone(1319, 100);
}

void playErrorTone()
{
    playTone(784, 90);
    delay(35);
    playTone(659, 90);
    delay(35);
    playTone(523, 140);
}