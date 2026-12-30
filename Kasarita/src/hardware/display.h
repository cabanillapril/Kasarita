#pragma once

#include <Arduino.h>

enum class EyeAnimation : uint8_t
{
    IDLE,
    WAKE_DETECTED,
    LISTENING,
    RECORDING,
    SENDING,
    SPEAKING,
    ERROR,
    SUCCESS
};

void displayInit();

void displayNotification(const String& text, uint32_t durationMs = 1200);
void setIdleStatusText(const String& text);
// Dormant timer animation retained for future use; the state machine no longer invokes it.
void showStudyTimer(uint32_t remainingSeconds, const String& subject, bool paused);
void setEyeAnimation(EyeAnimation animation);
void updateEyeAnimation();