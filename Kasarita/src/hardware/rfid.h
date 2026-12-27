#pragma once

#include <Arduino.h>

enum class RfidReadStatus : uint8_t
{
    NO_CARD,
    READ,
    READ_FAILED
};

void rfidInit();
RfidReadStatus rfidReadUid(String& uid);
