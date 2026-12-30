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
#include <atomic>
#include <string.h>

namespace {
State current = IDLE;
uint32_t stateEnteredAt = 0;
int16_t* recordedAudio = nullptr;
size_t recordedAudioBytes = 0;
bool handsFreeCapture = false;
DeviceStudyTimer studyTimer;
uint32_t studyTimerSyncedAt = 0;
uint32_t nextStudyTimerSyncAt = 0;
uint32_t nextStudyTimerStopAttemptAt = 0;
int32_t lastDrawnTimerSecond = -1;
bool timerButtonStableDown = false;
bool timerButtonCandidateDown = false;
bool timerLongPressHandled = false;
bool ignoreButtonUntilRelease = false;
uint32_t timerButtonDownAt = 0;
uint32_t timerButtonCandidateSince = 0;

constexpr uint32_t LISTENING_STATE_MS = 600;
constexpr uint32_t SPEAKING_STATE_MS = 350;
constexpr uint32_t ERROR_STATE_MS = 1900;
constexpr uint32_t STUDY_TIMER_SYNC_MS = 2000;
constexpr uint32_t STUDY_TIMER_RETRY_MS = 5000;
constexpr uint32_t TIMER_BUTTON_DEBOUNCE_MS = 30;
constexpr uint32_t TIMER_STOP_LONG_PRESS_MS = 1500;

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
    String errorStep;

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
String activeVoiceRequestId;
uint32_t activeVoiceRequestStartedAt = 0;
std::atomic<bool> measureVoiceFirstSound{false};
std::atomic<bool> firstVoiceSoundLogged{false};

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
        case STUDY_TIMER: return "STUDY_TIMER";
    }
    return "UNKNOWN";
}

void notifyVoicePlaybackStarted()
{
    if (measureVoiceFirstSound.load(std::memory_order_acquire) &&
        !firstVoiceSoundLogged.exchange(true, std::memory_order_acq_rel)) {
        Serial.printf(
            "Voice request %s time_to_first_sound_ms=%lu\n",
            activeVoiceRequestId.c_str(),
            static_cast<unsigned long>(millis() - activeVoiceRequestStartedAt)
        );
    }
    Serial.println("TTS playback started.");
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
        measureVoiceFirstSound.store(false, std::memory_order_release);
        result.speechAttempted = true;
        result.speechSucceeded = speakTextWithBackend(
            "I couldn't store more audio, so I'll send what I captured.",
            result.error,
            notifyVoicePlaybackStarted
        );
    } else if (activeVoiceTask == VoiceTaskKind::SEND_AUDIO) {
        activeVoiceRequestId = createVoiceRequestId();
        activeVoiceRequestStartedAt = millis();
        firstVoiceSoundLogged.store(false, std::memory_order_release);
        measureVoiceFirstSound.store(true, std::memory_order_release);

        String errorStep;
        const VoiceStreamResult streamResult = streamAudioToBackend(
            voiceTaskAudio,
            voiceTaskAudioBytes,
            activeVoiceRequestId,
            result.response,
            result.hasAnswer,
            errorStep,
            notifyVoicePlaybackStarted
        );
        if (streamResult == VoiceStreamResult::COMPLETED) {
            result.uploadSucceeded = true;
            result.speechAttempted = result.hasAnswer;
            result.speechSucceeded = result.hasAnswer;
        } else if (streamResult == VoiceStreamResult::UNAVAILABLE) {
            Serial.printf(
                "Voice request %s falling back to HTTP at step=%s\n",
                activeVoiceRequestId.c_str(),
                errorStep.c_str()
            );
            result.uploadSucceeded = sendAudioToBackend(
                voiceTaskAudio,
                voiceTaskAudioBytes,
                activeVoiceRequestId,
                result.response,
                result.hasAnswer
            );
            if (!result.uploadSucceeded) {
                result.errorStep = "http_audio";
            }
            if (result.uploadSucceeded && result.hasAnswer) {
                result.speechAttempted = true;
                result.speechSucceeded = speakTextWithBackend(
                    result.response,
                    result.error,
                    notifyVoicePlaybackStarted,
                    activeVoiceRequestId
                );
                if (!result.speechSucceeded) {
                    result.errorStep = "http_tts";
                }
            }
        } else {
            result.errorStep = errorStep;
            result.response = "Voice stream failed";
        }

        if (voiceTaskAudio != nullptr) {
            heap_caps_free(voiceTaskAudio);
            voiceTaskAudio = nullptr;
            voiceTaskAudioBytes = 0;
        }

        if (measureVoiceFirstSound.load(std::memory_order_acquire) &&
            !firstVoiceSoundLogged.exchange(true, std::memory_order_acq_rel)) {
            Serial.printf(
                "Voice request %s time_to_first_sound_ms=unavailable\n",
                activeVoiceRequestId.c_str()
            );
        }
        measureVoiceFirstSound.store(false, std::memory_order_release);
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
        if (previous == STUDY_TIMER && buttonIsDown()) {
            ignoreButtonUntilRelease = true;
        }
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
        case STUDY_TIMER:
            timerButtonStableDown = buttonIsDown();
            timerButtonCandidateDown = timerButtonStableDown;
            timerButtonCandidateSince = millis();
            timerLongPressHandled = false;
            if (timerButtonStableDown) {
                timerButtonDownAt = millis();
            }
            lastDrawnTimerSecond = -1;
            break;
    }
}

uint32_t currentStudyTimerSeconds()
{
    if (studyTimer.paused) {
        return studyTimer.remainingSeconds;
    }
    const uint32_t elapsed = (millis() - studyTimerSyncedAt) / 1000;
    return elapsed >= studyTimer.remainingSeconds
        ? 0
        : studyTimer.remainingSeconds - elapsed;
}

void drawCurrentStudyTimer()
{
    const uint32_t remaining = currentStudyTimerSeconds();
    if (static_cast<int32_t>(remaining) == lastDrawnTimerSecond) {
        return;
    }
    lastDrawnTimerSecond = static_cast<int32_t>(remaining);
    showStudyTimer(remaining, studyTimer.subject, studyTimer.paused);
}

void notifyStudyTimerFinished();

bool synchronizeStudyTimer()
{
    String error;
    bool hasTimer = false;
    DeviceStudyTimer latest;
    if (!readOpenStudyTimer(latest, hasTimer, error)) {
        Serial.print("Study timer sync failed: ");
        Serial.println(error);
        nextStudyTimerSyncAt = millis() + STUDY_TIMER_RETRY_MS;
        return false;
    }
    nextStudyTimerSyncAt = millis() + STUDY_TIMER_SYNC_MS;
    if (!hasTimer) {
        if (current == STUDY_TIMER) {
            const bool finished = !studyTimer.paused && currentStudyTimerSeconds() == 0;
            enterState(IDLE);
            if (finished) {
                notifyStudyTimerFinished();
            }
        }
        return true;
    }

    studyTimer = latest;
    studyTimerSyncedAt = millis();
    if (current != STUDY_TIMER) {
        enterState(STUDY_TIMER);
    }
    lastDrawnTimerSecond = -1;
    drawCurrentStudyTimer();
    return true;
}

bool controlCurrentStudyTimer(const char* action, bool completed = false)
{
    const uint32_t remainingBeforeControl = currentStudyTimerSeconds();
    String error;
    if (!controlStudyTimer(studyTimer.id, action, error)) {
        Serial.print("Study timer control failed: ");
        Serial.println(error);
        displayNotification("Timer control failed", 1200);
        lastDrawnTimerSecond = -1;
        return false;
    }

    if (strcmp(action, "stop") == 0) {
        ignoreButtonUntilRelease = buttonIsDown();
        enterState(IDLE);
        if (completed) {
            notifyStudyTimerFinished();
        }
        return true;
    }

    studyTimer.remainingSeconds = remainingBeforeControl;
    studyTimer.paused = strcmp(action, "pause") == 0;
    studyTimerSyncedAt = millis();
    lastDrawnTimerSecond = -1;
    drawCurrentStudyTimer();
    nextStudyTimerSyncAt = 0;
    synchronizeStudyTimer();
    return true;
}

void notifyStudyTimerFinished()
{
    displayNotification("Time's up!", 3000);
    playCardAcceptedTone();
}

void handleStudyTimerButton()
{
    const bool rawDown = buttonIsDown();
    const uint32_t now = millis();
    if (rawDown != timerButtonCandidateDown) {
        timerButtonCandidateDown = rawDown;
        timerButtonCandidateSince = now;
    }

    if (timerButtonCandidateDown != timerButtonStableDown &&
        now - timerButtonCandidateSince >= TIMER_BUTTON_DEBOUNCE_MS) {
        timerButtonStableDown = timerButtonCandidateDown;
        if (timerButtonStableDown) {
            timerLongPressHandled = false;
            timerButtonDownAt = now;
        } else {
            if (!timerLongPressHandled) {
                controlCurrentStudyTimer(studyTimer.paused ? "resume" : "pause");
            }
            timerLongPressHandled = false;
        }
    }

    if (timerButtonStableDown && !timerLongPressHandled &&
        now - timerButtonDownAt >= TIMER_STOP_LONG_PRESS_MS) {
        timerLongPressHandled = true;
        controlCurrentStudyTimer("stop");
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
                Serial.printf(
                    "Voice request failed at step=%s\n",
                    voiceTaskResult.errorStep.isEmpty()
                        ? "upload"
                        : voiceTaskResult.errorStep.c_str()
                );
                playErrorTone();
            } else if (voiceTaskResult.hasAnswer &&
                       !voiceTaskResult.speechSucceeded) {
                enterState(ERROR);
                displayNotification("Speech failed", 1000);
                Serial.print("TTS playback failed: ");
                Serial.println(voiceTaskResult.error);
                playErrorTone();
            } else if (!voiceTaskResult.hasAnswer) {
                displayNotification(
                    voiceTaskResult.response.isEmpty()
                        ? "No speech heard"
                        : voiceTaskResult.response,
                    1800
                );
                playErrorTone();
                enterState(IDLE);
            } else {
                enterState(IDLE);
                setEyeAnimation(EyeAnimation::SUCCESS);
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
            if (static_cast<int32_t>(millis() - nextStudyTimerSyncAt) >= 0) {
                synchronizeStudyTimer();
                if (current != IDLE) {
                    break;
                }
            }

            String uid;
            const RfidReadStatus cardStatus = rfidReadUid(uid);
            if (cardStatus == RfidReadStatus::READ_FAILED) {
                enterState(ERROR);
                displayNotification("Card read failed", 900);
                playErrorTone();
                break;
            }
            if (cardStatus == RfidReadStatus::READ) {
                displayNotification("Scanning card...", 900);
                delay(250);

                String response;
                if (verifyChipWithBackend(uid, response)) {
                    setEyeAnimation(EyeAnimation::SUCCESS);
                    displayNotification("Card accepted", 1100);
                    playCardAcceptedTone();
                } else {
                    enterState(ERROR);
                    displayNotification(
                        response == "RFID verification unavailable"
                            ? "WiFi unavailable"
                            : "Card not accepted",
                        1000
                    );
                    playErrorTone();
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
            } else if (buttonIsDown() && ignoreButtonUntilRelease) {
                break;
            } else if (!buttonIsDown()) {
                ignoreButtonUntilRelease = false;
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

        case STUDY_TIMER:
        {
            if (static_cast<int32_t>(millis() - nextStudyTimerSyncAt) >= 0) {
                synchronizeStudyTimer();
                if (current != STUDY_TIMER) {
                    break;
                }
            }
            handleStudyTimerButton();
            if (current != STUDY_TIMER) {
                break;
            }
            drawCurrentStudyTimer();
            if (!studyTimer.paused &&
                currentStudyTimerSeconds() == 0 &&
                static_cast<int32_t>(millis() - nextStudyTimerStopAttemptAt) >= 0) {
                nextStudyTimerStopAttemptAt = millis() + STUDY_TIMER_RETRY_MS;
                controlCurrentStudyTimer("stop", true);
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
