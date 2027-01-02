#include "display.h"
#include <Wire.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include "../../include/pins.h"
#include <esp_system.h>
#include <math.h>

namespace {
constexpr bool HOLLOW_IDLE = true;
constexpr uint32_t FRAME_MS = 40;
constexpr uint32_t IDLE_STATUS_MS = 1100;
constexpr uint32_t SUCCESS_MS = 1500;

Adafruit_SSD1306 display(128, 64, &Wire, -1);
EyeAnimation current = EyeAnimation::IDLE;
uint32_t startedAt = 0, nextFrameAt = 0, notificationUntil = 0;
bool notificationVisible = false;
bool notificationPersistent = false;
String notificationText;
String idleStatusText = "Tap your card";
bool idleStatusVisible = false;
uint32_t idleStatusUntil = 0;

// spring values: width, height, gaze x, gaze y
float P[4] = {28, 32, 0, 0}, V[4] = {0, 0, 0, 0};
float K[2] = {1, 1};
float Q[2] = {0, 0};   // pupil offset while processing
float blinkAt = 60, nextLook = 40;
int lookX = 0, lookY = 0;
bool wink = false;

void spring(int k, float to) {
    V[k] = (V[k] + (to - P[k]) * 0.22f) * 0.66f;
    P[k] += V[k];
}

void thickLine(float a, float b, float c, float d, int r) {
    const int n = fmaxf(fmaxf(fabsf(c - a), fabsf(d - b)), 1.0f);
    for (int i = 0; i <= n; i++) {
        const int x = lroundf(a + (c - a) * i / n);
        const int y = lroundf(b + (d - b) * i / n);
        if (r == 0) display.drawPixel(x, y, SSD1306_WHITE);
        else display.fillCircle(x, y, r, SSD1306_WHITE);
    }
}

void sparkle(int x, int y, int s) {
    display.drawFastHLine(x - s, y, 2 * s + 1, SSD1306_WHITE);
    display.drawFastVLine(x, y - s, 2 * s + 1, SSD1306_WHITE);
}

void drawTextScreen(const String& text)
{
    String line = text;
    if (line.length() > 21) {
        line = line.substring(0, 18) + "...";
    }
    display.clearDisplay();
    display.setTextSize(1);
    display.setTextColor(SSD1306_WHITE);
    display.setTextWrap(false);
    display.setCursor((128 - static_cast<int>(line.length()) * 6) / 2, 28);
    display.print(line);
    display.display();
}

// round glossy pupil with two catchlights
void pupil(int x, int y) {
    display.fillCircle(x, y, 5, SSD1306_BLACK);
    display.fillCircle(x + 2, y - 2, 1, SSD1306_WHITE);
    display.drawPixel(x - 2, y + 2, SSD1306_WHITE);
}

void bigPupil(int x, int y) {
    display.fillCircle(x, y, 8, SSD1306_BLACK);
    display.fillCircle(x + 3, y - 3, 3, SSD1306_WHITE);
    display.fillCircle(x - 3, y + 3, 1, SSD1306_WHITE);
}

void blush() {
    for (int b : {18, 96}) {
        for (int k = 0; k < 3; k++) {
            display.drawLine(b + k * 5 + 3, 54, b + k * 5, 58, SSD1306_WHITE);
        }
    }
}

void halfMoon(int cx, int cy, int w, int H, bool hollow = HOLLOW_IDLE) {
    const int top = cy - H / 2;
    const int ih = H - 8;
    for (int j = 0; j < H; j++) {
        const float y = H - j - 0.5f;
        const int half = lroundf(w / 2.0f * sqrtf(1 - (y / H) * (y / H)));
        int hole = 0;
        if (hollow && y < ih) {
            hole = lroundf((w / 2.0f - 8) * sqrtf(1 - (y / ih) * (y / ih)));
        }
        display.drawFastHLine(cx - half, top + j, half - hole, SSD1306_WHITE);
        display.drawFastHLine(cx + hole, top + j, half - hole, SSD1306_WHITE);
    }
}

void drawEyes(uint32_t now) {
    const float f = now / 33.0f;
    const float t = (now - startedAt) / 1000.0f;
    const bool idle = current == EyeAnimation::IDLE;
    const bool error = current == EyeAnimation::ERROR;
    const bool processing = current == EyeAnimation::SENDING;
    display.clearDisplay();

    if (f > nextLook) {
        lookX = static_cast<int>(esp_random() % 18) - 9;
        lookY = static_cast<int>(esp_random() % 10) - 5;
        nextLook = f + 30 + esp_random() % 60;
    }
    if (f > blinkAt + 6) {
        blinkAt = f + 50 + esp_random() % 90;
        wink = esp_random() % 5 == 0;
    }
    const float blink = f >= blinkAt ? fabsf(f - blinkAt - 3) / 3 : 1;
    const float talk = fabsf(sinf(f / 3) * sinf(f / 7.3f));
    const bool alt = processing && fmodf(t, 6.0f) >= 3.0f;

    float w = 28, h = 32, gx = 0, gy = 0;
    switch (current) {
        case EyeAnimation::IDLE:
            w = HOLLOW_IDLE ? 34 : 30;
            h = HOLLOW_IDLE ? 21 + sinf(f / 14) * 1.5f : 34 + sinf(f / 14);
            gx = lookX;
            gy = lookY;
            break;
        case EyeAnimation::WAKE_DETECTED:
            w = 32;
            h = 38;
            break;
        case EyeAnimation::LISTENING:
        case EyeAnimation::RECORDING:
            w = 29;
            h = 38 + sinf(f / 5) * 2;
            gy = -2;
            break;
        case EyeAnimation::SENDING:
            w = 30;
            h = 34;
            gy = -3;
            break;
        case EyeAnimation::SPEAKING:
            w = 30 + talk * 4;
            h = 32 - talk * 6;
            gy = -2 - talk * 3;
            break;
        default: break;
    }
    spring(0, w); spring(1, h); spring(2, gx); spring(3, gy);

    const int side = static_cast<int>(t / 1.6f) % 2;
    const float look = alt ? sinf(f / 14) * 4 : (side ? 5 : -5);
    Q[0] += ((processing ? look : 0) - Q[0]) * 0.2f;
    Q[1] += ((processing ? -5 : 0) - Q[1]) * 0.2f;
    const bool say = current == EyeAnimation::SPEAKING;
    const bool cute = !error;
    for (int i = 0; i < 2; i++) {
        const float to = !processing || alt ? 1.0f : i == side ? 1.12f : 0.84f;
        K[i] += (to - K[i]) * 0.2f;
    }

    if (current == EyeAnimation::SUCCESS) {
        const int y = lroundf(32 - fabsf(sinf(f / 5)) * 6);
        for (int cx : {36, 92}) {
            halfMoon(cx, y, 34, 22, true);
        }
        blush();
        const int pts[5][2] = {{10, 10}, {64, 9}, {118, 14}, {121, 34}, {7, 34}};
        for (int i = 0; i < 5; i++) {
            sparkle(pts[i][0], pts[i][1], lroundf(2 + 2 * sinf(f / 3 + i * 2)));
        }
    } else if (error && t < 1.6f) {
        const float s = sinf(f * 2.4f) * 5 * fmaxf(0, 1 - t);
        for (int cx : {36, 92}) {
            thickLine(cx + s - 10, 20, cx + s + 10, 42, 3);
            thickLine(cx + s + 10, 20, cx + s - 10, 42, 3);
        }
        blush();
    } else {
        for (int i = 0; i < 2; i++) {
            float open = 1;
            if (idle) open = (wink && i == 0) ? 1 : blink;
            else if (!error && f >= blinkAt) open = blink;
            const int ex = lroundf((i ? 92 : 36) + P[2]);
            const int ey = lroundf(32 + P[3] - (K[i] - 1) * 10);
            const float hh = P[1] * open * K[i];
            const int ew = lroundf(P[0]);
            const int eh = fmaxf(2, roundf(hh));
            if (idle && HOLLOW_IDLE) {
                halfMoon(ex, ey, ew, eh);
            } else {
                const int r = min(11, min(ew / 2, eh / 2));
                display.fillRoundRect(ex - ew / 2, ey - eh / 2, ew, eh, r, SSD1306_WHITE);
            }
            if (error) {
                for (int c = -16; c <= 16; c++) {
                    const int cut = fmaxf(0, 8 + (i ? c : -c) * 0.55f) + 8;
                    display.drawFastVLine(ex + c, ey - eh / 2, cut, SSD1306_BLACK);
                }
            } else if (hh > 13 && !(idle && HOLLOW_IDLE)) {
                const int px = ex + lroundf(Q[0]);
                const int py = ey + lroundf(Q[1]) + (idle ? 2 : 0);
                if (cute && hh > 22) bigPupil(px, py);
                else pupil(px, py);
            }
        }
        blush();
        if (current == EyeAnimation::LISTENING || current == EyeAnimation::RECORDING) {
            for (int k = 0; k < 3; k++) {
                const float r = fmodf(f / 2 + k * 5, 15);
                for (float a = -0.7f; a <= 0.7f; a += 0.08f) {
                    const int y = lroundf(32 + sinf(a) * r * 1.4f);
                    display.drawPixel(lroundf(17 - cosf(a) * r), y, SSD1306_WHITE);
                    display.drawPixel(lroundf(111 + cosf(a) * r), y, SSD1306_WHITE);
                }
            }
        }
        if (current == EyeAnimation::WAKE_DETECTED && t < 1.2f) {
            for (int i = 0; i < 8; i++) {
                const float a = i * 0.785f + 0.39f, r = 36 + t * 30;
                sparkle(lroundf(64 + cosf(a) * r * 1.5f),
                        lroundf(32 + sinf(a) * r * 0.75f), 2);
            }
        }
    }

    if (say && !notificationVisible) {
        sparkle(8, 48 - static_cast<int>(f * 0.7f) % 40, lroundf(3 + sinf(f / 3)));
        sparkle(119, 48 - static_cast<int>(f * 0.7f + 20) % 40,
                lroundf(3 + sinf(f / 3 + 20)));
    }

    display.display();
}

}

void displayInit() {
    Wire.begin(OLED_SDA, OLED_SCL);
    Wire.setClock(400000);
    if (!display.begin(SSD1306_SWITCHCAPVCC, 0x3C)) {
        Serial.println("OLED FAILED");
        while (true) delay(1000);
    }
    setEyeAnimation(EyeAnimation::IDLE);
}

void displayNotification(const String& text, uint32_t durationMs) {
    notificationText = text;
    notificationPersistent = durationMs == 0;
    notificationUntil = notificationPersistent ? UINT32_MAX : millis() + durationMs;
    notificationVisible = true;
    idleStatusVisible = false;
    drawTextScreen(notificationText);
}

void setIdleStatusText(const String& text)
{
    if (idleStatusText == text) {
        return;
    }
    idleStatusText = text;
    if (current == EyeAnimation::IDLE) {
        idleStatusVisible = !idleStatusText.isEmpty() && !notificationVisible;
        idleStatusUntil = millis() + IDLE_STATUS_MS;
        if (idleStatusVisible) {
            drawTextScreen(idleStatusText);
        } else if (notificationVisible) {
            drawTextScreen(notificationText);
        } else {
            drawEyes(millis());
        }
    }
}

void setEyeAnimation(EyeAnimation animation) {
    notificationVisible = false;
    notificationPersistent = false;
    current = animation;
    startedAt = millis();
    nextFrameAt = startedAt + FRAME_MS;
    idleStatusVisible = animation == EyeAnimation::IDLE &&
        !idleStatusText.isEmpty() &&
        !notificationVisible;
    idleStatusUntil = startedAt + IDLE_STATUS_MS;
    if (animation == EyeAnimation::WAKE_DETECTED) {
        P[0] = 40;
        P[1] = 6;
    }
    if (idleStatusVisible) {
        drawTextScreen(idleStatusText);
    } else {
        drawEyes(startedAt);
    }
}

void updateEyeAnimation() {
    const uint32_t now = millis();
    if (notificationVisible) {
        if (notificationPersistent ||
            static_cast<int32_t>(now - notificationUntil) < 0) {
            return;
        }
        notificationVisible = false;
        if (current == EyeAnimation::ERROR) {
            startedAt = now;
        }
        if (current == EyeAnimation::IDLE &&
            idleStatusText == "Tap your card") {
            idleStatusVisible = true;
            drawTextScreen(idleStatusText);
            return;
        }
        nextFrameAt = now;
        drawEyes(now);
        return;
    }
    if (idleStatusVisible) {
        if (idleStatusText == "Tap your card") {
            return;
        }
        if (static_cast<int32_t>(now - idleStatusUntil) < 0) {
            return;
        }
        idleStatusVisible = false;
        nextFrameAt = now;
        drawEyes(now);
        return;
    }
    if (current == EyeAnimation::SUCCESS && now - startedAt >= SUCCESS_MS) {
        setEyeAnimation(EyeAnimation::IDLE);
        return;
    }
    if (static_cast<int32_t>(now - nextFrameAt) >= 0) {
        nextFrameAt = now + FRAME_MS;
        drawEyes(now);
    }
}
