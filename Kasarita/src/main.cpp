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
        displayNotification("Microphone unavailable", 1800);
    } else if (!wakeWordDetectionReady()) {
        displayNotification("Use button to record", 1800);
    }
    rfidInit();
    if (speakerInit()) {
        Serial.println("Playing speaker self-test tone.");
        playTone(880, 180);
    } else {
        setEyeAnimation(EyeAnimation::ERROR);
        displayNotification("Speaker unavailable", 1800);
    }

    if (initNetwork()) {
        String response;
        if (sendCommandToBackend("boot", response)) {
            setEyeAnimation(EyeAnimation::SUCCESS);
            Serial.print("Backend reply: ");
            Serial.println(response);
        } else {
            Serial.print("Backend error: ");
            Serial.println(response);
        }
    }
}

void loop()
{
    updateEyeAnimation();
    stateMachineUpdate();
}