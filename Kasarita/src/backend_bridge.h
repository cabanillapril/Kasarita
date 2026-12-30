#pragma once

#include <Arduino.h>

enum class ChipScanResult : uint8_t
{
    SIGNED_IN,
    SIGNED_OUT,
    ENROLLMENT_CAPTURED,
    UNAUTHORIZED,
    UNAVAILABLE
};

enum class VoiceStreamResult : uint8_t
{
    COMPLETED,
    UNAVAILABLE,
    FAILED
};

bool initNetwork();
bool sendCommandToBackend(const String& command, String& response);
ChipScanResult scanChipWithBackend(const String& uid, String& userName);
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
bool speakTextWithBackend(
    const String& text,
    String& error,
    void (*onPlaybackStarted)() = nullptr,
    const String& requestId = String()
);
