#include "speaker.h"

#include <Arduino.h>
#include <driver/i2s_std.h>

#include "../../include/pins.h"

namespace {
constexpr uint32_t SPEAKER_STARTUP_MS = 10;
constexpr uint32_t SPEAKER_DRAIN_MARGIN_MS = 10;
constexpr uint32_t SAMPLE_RATE_HZ = 16000;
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
    if (frequency == 0 || durationMs == 0) {
        return;
    }

    const uint32_t sampleRate = 16000;
    const size_t chunkSize = 256;
    int16_t buffer[chunkSize];
    uint32_t totalSamples = (sampleRate * durationMs) / 1000;
    uint32_t phase = 0;

    digitalWrite(I2S_SD_SPK, HIGH);

    for (uint32_t sent = 0; sent < totalSamples;) {
        size_t count = chunkSize;
        if (sent + count > totalSamples) {
            count = totalSamples - sent;
        }

        for (size_t i = 0; i < count; ++i) {
            phase += (frequency << 16) / sampleRate;
            bool high = (phase & 0xFFFF) > 0x7FFF;
            buffer[i] = high ? 12000 : -12000;
        }

        size_t written = 0;
        i2s_channel_write(
            txChannel,
            buffer,
            count * sizeof(int16_t),
            &written,
            portMAX_DELAY
        );
        sent += count;
    }

    delay(durationMs + SPEAKER_DRAIN_MARGIN_MS);
    digitalWrite(I2S_SD_SPK, LOW);
}