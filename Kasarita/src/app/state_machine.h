#pragma once


enum State
{
    IDLE,
    WAKE_DETECTED,
    LISTENING,
    RECORDING,
    SENDING,
    SPEAKING,
    ERROR,
    STUDY_TIMER
};


void stateMachineUpdate();