#pragma once

#include <Arduino.h>
#include <cstddef>
#include <cstdint>

bool speakerInit();

void playAudio(
int16_t* buffer,
size_t bytes
);

void playTone(
uint32_t frequency,
uint32_t durationMs
);

void playCardAcceptedTone();

void playErrorTone();

bool writeSpeakerAudio(
const int16_t* buffer,
size_t bytes,
size_t& written
);