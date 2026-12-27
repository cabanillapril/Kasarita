#pragma once


enum State
{
    IDLE,
    WAKE_DETECTED,
    LISTENING,
    RECORDING,
    SENDING,
    SPEAKING,
    ERROR
};


void stateMachineUpdate();