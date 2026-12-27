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

Wake-word detection is not yet active in firmware. The trained model still
needs to be added to the component and connected to continuous microphone input
and detection handling. The existing button-triggered recording path remains
unchanged until that integration is implemented.
