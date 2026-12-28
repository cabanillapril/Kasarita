#pragma once

#include <Arduino.h>
#include <cstddef>
#include <cstdint>

void microphoneInit();
bool microphoneReady();
bool wakeWordDetectionReady();
bool consumeWakeWordDetection();
void pauseWakeWordDetection();
void resumeWakeWordDetection();
bool beginAudioCapture(bool handsFree, bool continueCapture = false);
bool audioCaptureComplete();
int16_t* takeAudioCapture(size_t& bytes, bool& limitReached);