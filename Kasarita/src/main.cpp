#include <Arduino.h>


#include "hardware/display.h"
#include "hardware/button.h"
#include "hardware/microphone.h"
#include "hardware/speaker.h"
#include "hardware/rfid.h"


#include "app/state_machine.h"
#include "backend_bridge.h"

void setup()
{
    Serial.begin(115200);

    displayInit();
    buttonInit();
    microphoneInit();
    if (!microphoneReady()) {
        setEyeAnimation(EyeAnimation::ERROR);
    }
    rfidInit();
    if (speakerInit()) {
        Serial.println("Playing speaker self-test tone.");
        playTone(880, 180);
    } else {
        setEyeAnimation(EyeAnimation::ERROR);
    }

    displayNotification("Connecting", 0);

    bool connected = false;
    for (int attempt = 1; attempt <= 3 && !connected; ++attempt) {
        Serial.printf("Connection attempt %d of 3\n", attempt);
        if (!initNetwork()) {
            continue;
        }
        String response;
        if (sendCommandToBackend("boot", response)) {
            connected = true;
            setEyeAnimation(EyeAnimation::SUCCESS);
            Serial.print("Backend reply: ");
            Serial.println(response);
        } else {
            Serial.print("Backend error: ");
            Serial.println(response);
        }
    }

    if (connected) {
        setIdleStatusText("Tap your card");
    } else {
        setEyeAnimation(EyeAnimation::ERROR);
        displayNotification("Please check your connection", 1500);
    }
}

void loop()
{
    updateEyeAnimation();
    stateMachineUpdate();
}