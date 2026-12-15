#include "state_machine.h"

#include "../backend_bridge.h"
#include "../hardware/button.h"
#include "../hardware/display.h"
#include "../hardware/microphone.h"
#include "../hardware/speaker.h"
#include "../hardware/rfid.h"

#include <Arduino.h>
#include "esp_heap_caps.h"
#include <string.h>

State current = IDLE;

namespace {
bool appendAudio(
    int16_t*& recording,
    size_t& recordingBytes,
    const int16_t* segment,
    size_t segmentBytes)
{
    if (recordingBytes + segmentBytes < recordingBytes) {
        return false;
    }

    int16_t* expanded = recording == nullptr
        ? static_cast<int16_t*>(heap_caps_malloc(
              segmentBytes,
              MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT
          ))
        : static_cast<int16_t*>(heap_caps_realloc(
              recording,
              recordingBytes + segmentBytes,
              MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT
          ));
    if (expanded == nullptr) {
        return false;
    }

    memcpy(
        reinterpret_cast<uint8_t*>(expanded) + recordingBytes,
        segment,
        segmentBytes
    );
    recording = expanded;
    recordingBytes += segmentBytes;
    return true;
}
}

void stateMachineUpdate()
{
    switch (current)
    {
        case IDLE:
        {
            String uid;
            if (rfidReadUid(uid)) {
                String response;
                displayText("Checking card...");
                if (verifyChipWithBackend(uid, response)) {
                    displayText("Card accepted");
                    playTone(880, 120);
                } else {
                    displayText("Card not enrolled");
                    playTone(220, 180);
                }
                delay(1200);
                displayText("Ready");
                break;
            }
            if (buttonIsDown())
            {
                current = LISTENING;
            }
            break;
        }

        case LISTENING:
        {
            int16_t* audio = nullptr;
            size_t audioBytes = 0;
            bool captureFailed = false;
            bool bufferFull = false;

            displayText("Recording...");
            while (true) {
                size_t segmentBytes = 0;
                bool limitReached = false;
                int16_t* segment = recordAudioWhilePressed(segmentBytes, limitReached);
                if (segment == nullptr || segmentBytes == 0) {
                    if (audioBytes == 0) {
                        captureFailed = true;
                    }
                    break;
                }

                if (!appendAudio(audio, audioBytes, segment, segmentBytes)) {
                    heap_caps_free(segment);
                    Serial.println("Could not extend the recording buffer; sending captured audio.");
                    bufferFull = true;
                    break;
                }
                heap_caps_free(segment);

                if (!limitReached) {
                    break;
                }
                displayText("10s passed");
                delay(300);
                if (!buttonIsDown()) {
                    break;
                }
                displayText("Continuing...");
            }

            if (captureFailed || audio == nullptr || audioBytes == 0) {
                Serial.println("Audio capture failed");
                displayText("Capture failed");
                current = IDLE;
                break;
            }

            if (bufferFull) {
                displayText("Buffer full; sending");
                String promptError;
                if (!speakTextWithBackend(
                        "I couldn't store more audio, so I'll send what I captured.",
                        promptError)) {
                    Serial.print("Recording-buffer warning playback failed: ");
                    Serial.println(promptError);
                }
            }

            displayText("Sending...");
            String response;
            bool hasAnswer = false;
            bool ok = sendAudioToBackend(audio, audioBytes, response, hasAnswer);
            heap_caps_free(audio);
            if (ok)
            {
                if (hasAnswer)
                {
                    displayText("Speaking...");
                    String speechError;
                    if (!speakTextWithBackend(response, speechError))
                    {
                        displayText("Speech failed");
                        Serial.print("TTS playback failed: ");
                        Serial.println(speechError);
                        playTone(880, 120);
                        delay(80);
                        playTone(1320, 120);
                    }
                }
                else
                {
                    displayText(response);
                    playTone(880, 120);
                    delay(80);
                    playTone(1320, 120);
                }
            }
            else
            {
                displayText(response);
                playTone(220, 180);
                delay(80);
                playTone(180, 180);
            }

            current = IDLE;
            delay(1000);
            displayText("Ready");
            break;
        }


        case PLAYING:
            break;
    }
}
