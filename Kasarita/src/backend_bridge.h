#pragma once

#include <Arduino.h>

bool initNetwork();
bool sendCommandToBackend(const String& command, String& response);
bool verifyChipWithBackend(const String& uid, String& response);
bool sendAudioToBackend(const int16_t* audio, size_t bytes, String& response, bool& hasAnswer);
bool speakTextWithBackend(
    const String& text,
    String& error,
    void (*onPlaybackStarted)() = nullptr
);
