#pragma once

#include <Arduino.h>

void rfidInit();
bool rfidReadUid(String& uid);
