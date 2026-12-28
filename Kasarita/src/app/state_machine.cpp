#include "state_machine.h"

#include "../backend_bridge.h"
#include "../hardware/button.h"
#include "../hardware/display.h"
#include "../hardware/microphone.h"
#include "../hardware/speaker.h"
#include "../hardware/rfid.h"

#include <Arduino.h>
#include "esp_heap_caps.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include <string.h>

namespace {
State current = IDLE;
uint32_t stateEnteredAt = 0;
int16_t* recordedAudio = nullptr;
size_t recordedAudioBytes = 0;
bool handsFreeCapture = false;

constexpr uint32_t LISTENING_STATE_MS = 600;
constexpr uint32_t SPEAKING_STATE_MS = 350;
constexpr uint32_t ERROR_STATE_MS = 1900;

enum class VoiceTaskKind : uint8_t
{
    NONE,
    BUFFER_WARNING,
    SEND_AUDIO
};

enum class VoiceTaskEvent : uint8_t
{
    PLAYBACK_STARTED,
    COMPLETED
};

struct VoiceTaskResult
{
    VoiceTaskKind kind;
    bool uploadSucceeded;
    bool hasAnswer;
    bool speechAttempted;
    bool speechSucceeded;
    String response;
    String error;

    VoiceTaskResult()
        : kind(VoiceTaskKind::NONE),
          uploadSucceeded(false),
          hasAnswer(false),
          speechAttempted(false),
          speechSucceeded(false)
    {
    }
};

QueueHandle_t voiceTaskEvents = nullptr;
VoiceTaskKind pendingVoiceTask = VoiceTaskKind::NONE;
VoiceTaskKind activeVoiceTask = VoiceTaskKind::NONE;
bool voiceTaskRunning = false;
int16_t* voiceTaskAudio = nullptr;
size_t voiceTaskAudioBytes = 0;
VoiceTaskResult voiceTaskResult;

void releaseRecordedAudio()
{
    if (recordedAudio != nullptr) {
        heap_caps_free(recordedAudio);
        recordedAudio = nullptr;
    }
    recordedAudioBytes = 0;
}

const char* stateName(State state)
{
    switch (state) {
        case IDLE: return "IDLE";
        case WAKE_DETECTED: return "WAKE_DETECTED";
        case LISTENING: return "LISTENING";
        case RECORDING: return "RECORDING";
        case SENDING: return "SENDING";
        case SPEAKING: return "SPEAKING";
        case ERROR: return "ERROR";
    }
    return "UNKNOWN";
}

void notifyVoicePlaybackStarted()
{
    const VoiceTaskEvent event = VoiceTaskEvent::PLAYBACK_STARTED;
    xQueueSend(voiceTaskEvents, &event, portMAX_DELAY);
}

void voiceTaskWorker(void*)
{
    VoiceTaskResult result;
    result.kind = activeVoiceTask;
    Serial.printf("Voice task started: %s\n",
                  activeVoiceTask == VoiceTaskKind::BUFFER_WARNING
                      ? "buffer warning"
                      : "send audio");

    if (activeVoiceTask == VoiceTaskKind::BUFFER_WARNING) {
        result.speechAttempted = true;
        result.speechSucceeded = speakTextWithBackend(
            "I couldn't store more audio, so I'll send what I captured.",
            result.error,
            notifyVoicePlaybackStarted
        );
    } else if (activeVoiceTask == VoiceTaskKind::SEND_AUDIO) {
        result.uploadSucceeded = sendAudioToBackend(
            voiceTaskAudio,
            voiceTaskAudioBytes,
            result.response,
            result.hasAnswer
        );
        if (voiceTaskAudio != nullptr) {
            heap_caps_free(voiceTaskAudio);
            voiceTaskAudio = nullptr;
            voiceTaskAudioBytes = 0;
        }

        if (result.uploadSucceeded && result.hasAnswer) {
            result.speechAttempted = true;
            Serial.println("Audio answered; requesting spoken response.");
            result.speechSucceeded = speakTextWithBackend(
                result.response,
                result.error,
                notifyVoicePlaybackStarted
            );
        }
    }

    Serial.printf("Voice task complete: upload=%s answer=%s speech=%s\n",
                  result.uploadSucceeded ? "yes" : "no",
                  result.hasAnswer ? "yes" : "no",
                  result.speechSucceeded ? "yes" : "no");
    voiceTaskResult = result;
    const VoiceTaskEvent event = VoiceTaskEvent::COMPLETED;
    xQueueSend(voiceTaskEvents, &event, portMAX_DELAY);
    vTaskDelete(nullptr);
}

bool startVoiceTask(VoiceTaskKind kind)
{
    if (voiceTaskEvents == nullptr) {
        voiceTaskEvents = xQueueCreate(4, sizeof(VoiceTaskEvent));
        if (voiceTaskEvents == nullptr) {
            return false;
        }
    }

    activeVoiceTask = kind;
    if (kind == VoiceTaskKind::SEND_AUDIO) {
        voiceTaskAudio = recordedAudio;
        voiceTaskAudioBytes = recordedAudioBytes;
    }

    if (xTaskCreate(voiceTaskWorker, "voice-task", 12288, nullptr, 1, nullptr) != pdPASS) {
        voiceTaskAudio = nullptr;
        voiceTaskAudioBytes = 0;
        return false;
    }

    if (kind == VoiceTaskKind::SEND_AUDIO) {
        recordedAudio = nullptr;
        recordedAudioBytes = 0;
    }
    voiceTaskRunning = true;
    return true;
}

void enterState(State state)
{
    const State previous = current;
    current = state;
    stateEnteredAt = millis();
    if (previous != state) {
        Serial.printf("State: %s -> %s\n", stateName(previous), stateName(state));
    }

    if (state == IDLE) {
        handsFreeCapture = false;
        resumeWakeWordDetection();
    } else {
        pauseWakeWordDetection();
    }

    switch (state) {
        case IDLE:
            setEyeAnimation(EyeAnimation::IDLE);
            break;
        case WAKE_DETECTED:
            setEyeAnimation(EyeAnimation::WAKE_DETECTED);
            break;
        case LISTENING:
            setEyeAnimation(EyeAnimation::LISTENING);
            break;
        case RECORDING:
            setEyeAnimation(EyeAnimation::RECORDING);
            break;
        case SENDING:
            setEyeAnimation(EyeAnimation::SENDING);
            displayNotification("Sending...", 1200);
            break;
        case SPEAKING:
            setEyeAnimation(EyeAnimation::SPEAKING);
            break;
        case ERROR:
            setEyeAnimation(EyeAnimation::ERROR);
            break;
    }
}

void handleVoiceTaskEvents()
{
    if (voiceTaskEvents == nullptr) {
        return;
    }

    VoiceTaskEvent event;
    while (xQueueReceive(voiceTaskEvents, &event, 0) == pdTRUE) {
        if (event == VoiceTaskEvent::PLAYBACK_STARTED) {
            if (current == SENDING) {
                enterState(SPEAKING);
            }
            continue;
        }

        voiceTaskRunning = false;
        if (voiceTaskResult.kind == VoiceTaskKind::BUFFER_WARNING) {
            if (!voiceTaskResult.speechSucceeded) {
                Serial.print("Recording-buffer warning playback failed: ");
                Serial.println(voiceTaskResult.error);
            }
            pendingVoiceTask = VoiceTaskKind::SEND_AUDIO;
            enterState(SENDING);
        } else if (voiceTaskResult.kind == VoiceTaskKind::SEND_AUDIO) {
            if (!voiceTaskResult.uploadSucceeded) {
                enterState(ERROR);
                displayNotification("Could not send audio", 1000);
                Serial.print("Audio request failed: ");
                Serial.println(voiceTaskResult.response);
                playTone(220, 180);
                delay(80);
                playTone(180, 180);
            } else if (voiceTaskResult.hasAnswer &&
                       !voiceTaskResult.speechSucceeded) {
                enterState(ERROR);
                displayNotification("Speech failed", 1000);
                Serial.print("TTS playback failed: ");
                Serial.println(voiceTaskResult.error);
                playTone(880, 120);
                delay(80);
                playTone(1320, 120);
            } else if (!voiceTaskResult.hasAnswer) {
                displayNotification(
                    voiceTaskResult.response.isEmpty()
                        ? "No speech heard"
                        : voiceTaskResult.response,
                    1800
                );
                playTone(220, 180);
                delay(80);
                playTone(180, 180);
                enterState(IDLE);
            } else {
                stateEnteredAt = millis();
            }
            pendingVoiceTask = VoiceTaskKind::NONE;
        }
    }
}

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
    updateEyeAnimation();
    handleVoiceTaskEvents();

    switch (current)
    {
        case IDLE:
        {
            String uid;
            const RfidReadStatus cardStatus = rfidReadUid(uid);
            if (cardStatus == RfidReadStatus::READ_FAILED) {
                enterState(ERROR);
                displayNotification("Card read failed", 900);
                playTone(220, 180);
                break;
            }
            if (cardStatus == RfidReadStatus::READ) {
                displayNotification("Scanning card...", 900);
                delay(250);

                String response;
                if (verifyChipWithBackend(uid, response)) {
                    displayNotification("Card accepted", 1100);
                    playTone(880, 120);
                } else {
                    enterState(ERROR);
                    displayNotification(
                        response == "RFID verification unavailable"
                            ? "WiFi unavailable"
                            : "Card not accepted",
                        1000
                    );
                    playTone(220, 180);
                }
                break;
            }
            if (microphoneReady() && consumeWakeWordDetection()) {
                Serial.println("Wake word detected; starting hands-free capture.");
                if (!beginAudioCapture(true)) {
                    enterState(ERROR);
                    displayNotification("Recording unavailable", 1000);
                    Serial.println("Could not start hands-free audio capture.");
                    break;
                }
                handsFreeCapture = true;
                enterState(WAKE_DETECTED);
                displayNotification("Listening...", 1400);
            } else if (buttonIsDown()) {
                if (!microphoneReady()) {
                    enterState(ERROR);
                    displayNotification("Microphone unavailable", 1000);
                    break;
                }
                consumeWakeWordDetection();
                handsFreeCapture = false;
                enterState(WAKE_DETECTED);
            }
            break;
        }

        case WAKE_DETECTED:
            if (millis() - stateEnteredAt >= 250) {
                enterState(LISTENING);
            }
            break;

        case LISTENING:
            if (millis() - stateEnteredAt >= LISTENING_STATE_MS) {
                if (!handsFreeCapture && !beginAudioCapture(false)) {
                    enterState(ERROR);
                    displayNotification("Recording unavailable", 1000);
                    Serial.println("Could not start push-to-talk audio capture.");
                    break;
                }
                enterState(RECORDING);
            }
            break;

        case RECORDING:
        {
            if (!audioCaptureComplete()) {
                break;
            }

            size_t segmentBytes = 0;
            bool limitReached = false;
            int16_t* segment = takeAudioCapture(segmentBytes, limitReached);
            if (segment == nullptr || segmentBytes == 0) {
                if (segment != nullptr) {
                    heap_caps_free(segment);
                }
                releaseRecordedAudio();
                Serial.println("Audio capture failed or ended without audio.");
                enterState(ERROR);
                displayNotification("Recording failed", 1000);
                break;
            }
            Serial.printf("Audio capture complete: %u bytes%s\n",
                          static_cast<unsigned int>(segmentBytes),
                          limitReached ? " (10-second limit)" : "");
            if (limitReached && handsFreeCapture) {
                Serial.println("Hands-free capture reached 10 seconds; sending captured audio.");
            }

            bool bufferFull = false;
            if (!appendAudio(recordedAudio, recordedAudioBytes, segment, segmentBytes)) {
                Serial.println("Could not extend the recording buffer; sending captured audio.");
                bufferFull = true;
            }
            heap_caps_free(segment);

            if (!bufferFull &&
                limitReached &&
                !handsFreeCapture &&
                buttonIsDown()) {
                displayNotification("10s limit reached", 900);
                delay(300);
                if (buttonIsDown() && !beginAudioCapture(false)) {
                    Serial.println("Could not start another push-to-talk capture segment.");
                    bufferFull = true;
                } else if (buttonIsDown()) {
                    break;
                }
            }

            if (recordedAudio == nullptr || recordedAudioBytes == 0) {
                Serial.println("Audio capture failed");
                enterState(ERROR);
                displayNotification("Recording failed", 1000);
                break;
            }

            if (bufferFull) {
                displayNotification("Audio buffer full", 900);
                pendingVoiceTask = VoiceTaskKind::BUFFER_WARNING;
            } else {
                pendingVoiceTask = VoiceTaskKind::SEND_AUDIO;
            }

            enterState(SENDING);
            break;
        }

        case SENDING:
            if (!voiceTaskRunning) {
                const VoiceTaskKind task = pendingVoiceTask;
                if (task == VoiceTaskKind::NONE) {
                    releaseRecordedAudio();
                    enterState(ERROR);
                    displayNotification("Voice task unavailable", 1000);
                    Serial.println("Cannot start voice task: no pending operation.");
                    break;
                }

                if (!startVoiceTask(task)) {
                    if (task == VoiceTaskKind::BUFFER_WARNING) {
                        Serial.println("Could not start the audio-buffer warning task.");
                        pendingVoiceTask = VoiceTaskKind::SEND_AUDIO;
                    } else {
                        releaseRecordedAudio();
                        pendingVoiceTask = VoiceTaskKind::NONE;
                        enterState(ERROR);
                        displayNotification("Voice task unavailable", 1000);
                        Serial.println("Could not start the audio send task.");
                    }
                    break;
                }
                Serial.println("Voice task launched.");
                pendingVoiceTask = VoiceTaskKind::NONE;
            }
            break;

        case SPEAKING:
            if (!voiceTaskRunning &&
                millis() - stateEnteredAt >= SPEAKING_STATE_MS) {
                enterState(IDLE);
            }
            break;

        case ERROR:
            if (millis() - stateEnteredAt >= ERROR_STATE_MS) {
                enterState(IDLE);
            }
            break;
    }
}
