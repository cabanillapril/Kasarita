#include "rfid.h"

#include <SPI.h>
#include <MFRC522.h>

#include "../../include/pins.h"

namespace {
MFRC522 reader(RFID_SS_PIN, RFID_RST_PIN);
}

void rfidInit()
{
    SPI.begin();
    reader.PCD_Init();
    delay(4);
    Serial.println("RC522 initialized.");
}

RfidReadStatus rfidReadUid(String& uid)
{
    if (!reader.PICC_IsNewCardPresent()) {
        return RfidReadStatus::NO_CARD;
    }
    if (!reader.PICC_ReadCardSerial()) {
        return RfidReadStatus::READ_FAILED;
    }

    uid = "";
    for (byte index = 0; index < reader.uid.size; ++index) {
        if (reader.uid.uidByte[index] < 0x10) uid += "0";
        uid += String(reader.uid.uidByte[index], HEX);
    }
    uid.toUpperCase();
    Serial.print("RFID UID detected: ");
    Serial.println(uid);
    reader.PICC_HaltA();
    reader.PCD_StopCrypto1();
    return RfidReadStatus::READ;
}
