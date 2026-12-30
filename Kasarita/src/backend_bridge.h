#pragma once

#include <Arduino.h>

struct DeviceStudyTimer
{
    String id;
    String subject;
    uint32_t remainingSeconds = 0;
    bool paused = false;
};

enum class VoiceStreamResult : uint8_t
{
    COMPLETED,
    UNAVAILABLE,
    FAILED
};

bool initNetwork();
bool sendCommandToBackend(const String& command, String& response);
bool verifyChipWithBackend(const String& uid, String& response);
String createVoiceRequestId();
VoiceStreamResult streamAudioToBackend(
    const int16_t* audio,
    size_t bytes,
    const String& requestId,
    String& response,
    bool& hasAnswer,
    String& errorStep,
    void (*onPlaybackStarted)()
);
bool sendAudioToBackend(
    const int16_t* audio,
    size_t bytes,
    const String& requestId,
    String& response,
    bool& hasAnswer
);
bool readOpenStudyTimer(DeviceStudyTimer& timer, bool& hasTimer, String& error);
bool controlStudyTimer(const String& sessionId, const char* action, String& error);
bool speakTextWithBackend(
    const String& text,
    String& error,
    void (*onPlaybackStarted)() = nullptr,
    const String& requestId = String()
);
