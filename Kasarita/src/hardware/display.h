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
void setEyeAnimation(EyeAnimation animation);
void updateEyeAnimation();