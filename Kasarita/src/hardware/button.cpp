#include "button.h"
#include <Arduino.h>
#include "../../include/pins.h"


void buttonInit()
{
    pinMode(
        BUTTON_PIN,
        INPUT_PULLUP
    );
}



bool buttonIsDown()
{
    return digitalRead(BUTTON_PIN) == LOW;
}

bool buttonPressed()
{
    return buttonIsDown();
}