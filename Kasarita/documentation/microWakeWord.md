# microWakeWord

The `esp32-s3-n16r8-microwakeword` PlatformIO environment enables the
ESP-IDF + Arduino hybrid build while leaving the existing Arduino environment
available. It pins the standalone microWakeWord ESP-IDF component to a specific
Git revision.

Build the hybrid environment with:

```powershell
pio run -e esp32-s3-n16r8-microwakeword
```

The dependency is GPL-3.0 licensed. Review that license before distributing
firmware that links the component.

## Training the model

The training notebook is in [`wake_word/basic_training_notebook.ipynb`](../wake_word/basic_training_notebook.ipynb).
It targets “Hey Kasarita” and runs in Google Colab. It is a starting point:
expect to iterate on generated examples, augmentation/noise, negative datasets,
training hyperparameters, and model architecture. The downloaded quantized
streaming TFLite model must be integrated with the ESP-IDF component; the
ESPHome manifest instructions in the upstream training notebook do not apply
to this firmware.

The firmware embeds `wake_word/hey_kasarita.tflite` in the
`esp32-s3-n16r8-microwakeword` build and passes it to the pinned component.
The companion JSON is an ESPHome manifest; this firmware uses the model
settings directly in `src/hardware/microphone.cpp`.

## Detection and recording behavior

Wake-word detection and command recording use separate settings. The wake-word
model uses a probability cutoff of 0.85, a sliding window of 5, and a 10 ms
feature step. These values control wake-word detection sensitivity.

After a wake word is detected, hands-free recording ends after 3 seconds below
the audio RMS speech threshold, but not before the 2.5-second post-wake grace
period. If speech is never detected, recording ends after 3.5 seconds. A
hands-free recording is sent when it reaches the 10-second maximum; it does
not restart another capture segment. The push-to-talk button remains
available.

The firmware pauses wake-word detection whenever it leaves the IDLE state,
including while recording, sending audio, and speaking. Detection resumes
when it returns to IDLE. Therefore, it cannot hear a new wake phrase during
those states. Recording silence thresholds affect when a command recording
ends; they do not change the wake-word model's sensitivity. Silence-detection
settings may need tuning for the actual INMP441 microphone and room.

Build with `pio run -e esp32-s3-n16r8-microwakeword`; verify detection,
recording, and false activations on the physical board.
