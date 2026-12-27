#include "display.h"
#include <Wire.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include "../../include/pins.h"
#include <esp_system.h>
#include <math.h>

namespace {
constexpr int SCREEN_WIDTH = 128;
constexpr int SCREEN_HEIGHT = 64;
constexpr int LEFT_EYE_X = 38;
constexpr int RIGHT_EYE_X = 90;
constexpr int EYE_CENTER_Y = 32;
constexpr uint32_t ANIMATION_FRAME_MS = 40;
constexpr uint32_t IDLE_BLINK_DURATION_MS = 260;
constexpr uint32_t SPEAKING_BLINK_CYCLE_MS = 3600;
constexpr uint32_t SPEAKING_BLINK_START_MS = 2900;
constexpr uint32_t SPEAKING_BLINK_DURATION_MS = 500;
constexpr uint32_t ERROR_FRAME_MS = 80;
constexpr float PI_F = 3.14159265f;

Adafruit_SSD1306 display(SCREEN_WIDTH, SCREEN_HEIGHT, &Wire, -1);
EyeAnimation currentAnimation = EyeAnimation::IDLE;
uint32_t nextAnimationFrameAt = 0;
uint32_t animationStartedAt = 0;
uint32_t idleBlinkStartedAt = 0;
bool idleBlinking = false;
bool notificationVisible = false;
String notificationText;
uint32_t notificationUntil = 0;
uint8_t errorFrame = 0;

bool timeReached(uint32_t now, uint32_t deadline)
{
    return static_cast<int32_t>(now - deadline) >= 0;
}

uint32_t nextIdleBlinkAt(uint32_t now)
{
    return now + 2800 + (esp_random() % 2600);
}

int rounded(float value)
{
    return static_cast<int>(roundf(value));
}

float smoothStep(float value)
{
    return value * value * (3.0f - 2.0f * value);
}

float speakingBlinkClosure(uint32_t now)
{
    const uint32_t elapsed = (now - animationStartedAt) % SPEAKING_BLINK_CYCLE_MS;
    if (elapsed < SPEAKING_BLINK_START_MS ||
        elapsed >= SPEAKING_BLINK_START_MS + SPEAKING_BLINK_DURATION_MS) {
        return 0.0f;
    }

    const float progress = static_cast<float>(elapsed - SPEAKING_BLINK_START_MS) /
                          SPEAKING_BLINK_DURATION_MS;
    return progress < 0.5f
        ? smoothStep(progress * 2.0f)
        : smoothStep((1.0f - progress) * 2.0f);
}

void drawCubeEye(int centerX, int centerY, int width, int height)
{
    const int left = centerX - width / 2;
    const int top = centerY - height / 2;
    const int radius = height / 2 < 5 ? height / 2 : 5;
    display.fillRoundRect(left, top, width, height, radius, SSD1306_WHITE);
}

void drawNotification()
{
    display.clearDisplay();
    display.setTextSize(1);
    display.setTextColor(SSD1306_WHITE);
    display.setTextWrap(false);

    String line = notificationText;
    constexpr size_t MAX_NOTICE_CHARS = 20;
    if (line.length() > MAX_NOTICE_CHARS) {
        line = line.substring(0, MAX_NOTICE_CHARS - 3);
        line += "...";
    }

    const int textWidth = static_cast<int>(line.length()) * 6;
    display.setCursor((SCREEN_WIDTH - textWidth) / 2, 29);
    display.print(line);
    display.display();
}

void drawEyes(uint32_t now)
{
    if (notificationVisible) {
        drawNotification();
        return;
    }

    display.clearDisplay();
    switch (currentAnimation) {
        case EyeAnimation::IDLE: {
            float closure = 0.0f;
            if (idleBlinking) {
                const float progress = static_cast<float>(now - idleBlinkStartedAt) /
                                       IDLE_BLINK_DURATION_MS;
                if (progress < 0.5f) {
                    closure = smoothStep(progress * 2.0f);
                } else if (progress < 1.0f) {
                    closure = smoothStep((1.0f - progress) * 2.0f);
                }
            }
            const int height = 28 - rounded(24.0f * closure);
            drawCubeEye(LEFT_EYE_X, EYE_CENTER_Y, 34, height);
            drawCubeEye(RIGHT_EYE_X, EYE_CENTER_Y, 34, height);
            break;
        }

        case EyeAnimation::WAKE_DETECTED: {
            const float seconds = static_cast<float>(now - animationStartedAt) / 1000.0f;
            const int height = 38 + rounded(1.5f * sinf(seconds * 2.0f * PI_F));
            display.drawLine(LEFT_EYE_X - 13, 8, LEFT_EYE_X + 13, 8, SSD1306_WHITE);
            display.drawLine(RIGHT_EYE_X - 13, 8, RIGHT_EYE_X + 13, 8, SSD1306_WHITE);
            drawCubeEye(LEFT_EYE_X, EYE_CENTER_Y, 34, height);
            drawCubeEye(RIGHT_EYE_X, EYE_CENTER_Y, 34, height);
            break;
        }

        case EyeAnimation::LISTENING: {
            const float seconds = static_cast<float>(now - animationStartedAt) / 1000.0f;
            const int driftX = rounded(
                2.4f * sinf(seconds * 0.85f) + 0.8f * sinf(seconds * 0.36f + 1.0f)
            );
            const int driftY = rounded(
                1.5f * sinf(seconds * 0.6f + 0.6f) + 0.4f * sinf(seconds * 0.24f)
            );
            const int leftX = LEFT_EYE_X + driftX;
            const int rightX = RIGHT_EYE_X + driftX;
            const int centerY = EYE_CENTER_Y + driftY;
            drawCubeEye(leftX, centerY, 34, 28);
            drawCubeEye(rightX, centerY, 34, 28);
            break;
        }

        case EyeAnimation::RECORDING: {
            const float seconds = static_cast<float>(now - animationStartedAt) / 1000.0f;
            const float pulse = sinf(seconds * 2.0f * PI_F / 1.8f);
            const int height = 29 + rounded(2.5f * pulse);
            const int centerY = EYE_CENTER_Y - rounded(pulse);
            drawCubeEye(LEFT_EYE_X, centerY, 34, height);
            drawCubeEye(RIGHT_EYE_X, centerY, 34, height);
            break;
        }

        case EyeAnimation::SENDING: {
            const float seconds = static_cast<float>(now - animationStartedAt) / 1000.0f;
            const float phase = seconds * 2.0f * PI_F / 2.8f;
            const float pulse = sinf(phase);
            const int height = 25 + rounded(1.5f * pulse);
            const int centerY = EYE_CENTER_Y + rounded(0.8f * sinf(phase + 0.6f));
            drawCubeEye(LEFT_EYE_X, centerY, 34, height);
            drawCubeEye(RIGHT_EYE_X, centerY, 34, height);
            break;
        }

        case EyeAnimation::SPEAKING: {
            const float seconds = static_cast<float>(now - animationStartedAt) / 1000.0f;
            const float driftX = 2.3f * sinf(seconds * 0.95f) +
                                 0.6f * sinf(seconds * 0.4f + 0.8f);
            const float driftY = 1.4f * sinf(seconds * 0.65f + 0.5f);
            const int centerXLeft = LEFT_EYE_X + rounded(driftX);
            const int centerXRight = RIGHT_EYE_X + rounded(driftX);
            const int centerY = EYE_CENTER_Y + rounded(driftY);
            const int height = 28 - rounded(24.0f * speakingBlinkClosure(now));
            drawCubeEye(centerXLeft, centerY, 34, height);
            drawCubeEye(centerXRight, centerY, 34, height);
            break;
        }

        case EyeAnimation::ERROR: {
            constexpr int8_t shakeX[] = {0, 3, -3, 2, 0, -2};
            constexpr int8_t shakeY[] = {0, -1, 1, 2, -2, 0};
            const int leftX = LEFT_EYE_X + shakeX[errorFrame];
            const int rightX = RIGHT_EYE_X + shakeX[errorFrame];
            const int centerY = EYE_CENTER_Y + shakeY[errorFrame];
            display.drawLine(leftX - 13, 8, leftX + 13, 13, SSD1306_WHITE);
            display.drawLine(rightX - 13, 13, rightX + 13, 8, SSD1306_WHITE);
            drawCubeEye(leftX, centerY + 1, 30, 24);
            drawCubeEye(rightX, centerY - 1, 34, 30);
            if (errorFrame == 1 || errorFrame == 4) {
                display.fillRect(0, 17 + errorFrame, SCREEN_WIDTH, 2, SSD1306_WHITE);
            } else if (errorFrame == 3) {
                display.fillRect(0, centerY, SCREEN_WIDTH, 2, SSD1306_BLACK);
            }
            break;
        }
    }

    display.display();
}
}

void displayInit()
{
    Wire.begin(OLED_SDA, OLED_SCL);
    Wire.setClock(400000);

    if (!display.begin(SSD1306_SWITCHCAPVCC, 0x3C))
    {
        Serial.println("OLED FAILED");
        while(true);
    }

    setEyeAnimation(EyeAnimation::IDLE);
}

void displayNotification(const String& text, uint32_t durationMs)
{
    notificationText = text;
    notificationUntil = millis() + durationMs;
    notificationVisible = true;
    drawNotification();
}

void setEyeAnimation(EyeAnimation animation)
{
    currentAnimation = animation;
    const uint32_t now = millis();
    animationStartedAt = now;
    idleBlinking = false;
    errorFrame = 0;

    switch (currentAnimation) {
        case EyeAnimation::IDLE:
            nextAnimationFrameAt = nextIdleBlinkAt(now);
            break;
        case EyeAnimation::WAKE_DETECTED:
        case EyeAnimation::LISTENING:
        case EyeAnimation::RECORDING:
        case EyeAnimation::SENDING:
        case EyeAnimation::SPEAKING:
            nextAnimationFrameAt = now + ANIMATION_FRAME_MS;
            break;
        case EyeAnimation::ERROR:
            nextAnimationFrameAt = now + ERROR_FRAME_MS;
            break;
        default:
            nextAnimationFrameAt = 0;
            break;
    }

    drawEyes(now);
}

void updateEyeAnimation()
{
    const uint32_t now = millis();
    if (notificationVisible) {
        if (!timeReached(now, notificationUntil)) {
            return;
        }
        notificationVisible = false;
        notificationText = "";
        drawEyes(now);
    }

    if (nextAnimationFrameAt == 0 || !timeReached(now, nextAnimationFrameAt)) {
        return;
    }

    switch (currentAnimation) {
        case EyeAnimation::IDLE:
            if (idleBlinking) {
                if (now - idleBlinkStartedAt >= IDLE_BLINK_DURATION_MS) {
                    idleBlinking = false;
                    nextAnimationFrameAt = nextIdleBlinkAt(now);
                } else {
                    nextAnimationFrameAt = now + ANIMATION_FRAME_MS;
                }
            } else {
                idleBlinking = true;
                idleBlinkStartedAt = now;
                nextAnimationFrameAt = now + ANIMATION_FRAME_MS;
            }
            break;
        case EyeAnimation::WAKE_DETECTED:
        case EyeAnimation::LISTENING:
        case EyeAnimation::RECORDING:
        case EyeAnimation::SENDING:
        case EyeAnimation::SPEAKING:
            nextAnimationFrameAt = now + ANIMATION_FRAME_MS;
            break;
        case EyeAnimation::ERROR:
            errorFrame = (errorFrame + 1) % 6;
            nextAnimationFrameAt = now + ERROR_FRAME_MS;
            break;
        default:
            nextAnimationFrameAt = 0;
            return;
    }

    drawEyes(now);
}