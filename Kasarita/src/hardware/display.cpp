#include "display.h"
#include <Wire.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include "../../include/pins.h"
#include <esp_system.h>
#include <math.h>
#include <string.h>

namespace {
constexpr bool HOLLOW_IDLE = true;   // true = Idle 2 (hollow arch)
constexpr uint32_t FRAME_MS = 40;
constexpr uint32_t IDLE_STATUS_MS = 1100;
constexpr uint32_t SUCCESS_MS = 1500;
constexpr float PI_F = 3.14159265f;

Adafruit_SSD1306 display(128, 64, &Wire, -1);
EyeAnimation current = EyeAnimation::IDLE;
uint32_t startedAt = 0, nextFrameAt = 0, notificationUntil = 0;
bool notificationVisible = false;
String notificationText;
String idleStatusText = "Tap your card";
bool idleStatusVisible = false;
uint32_t idleStatusUntil = 0;
bool studyTimerVisible = false;
uint32_t shownTimerSeconds = UINT32_MAX;
String shownTimerSubject;
bool shownTimerPaused = false;
uint32_t timerDisplayStartedAt = 0;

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

const char* const GLYPHS[10] = {
    "103041453616050110", "112026|1636", "01103041420646", "004022324345361605",
    "36300444", "400002324345361605", "301001051636454433 03", "00404116",
    "103041423313020110|130405163645 4433", "431302011030414536 16"
};

void bubbleDigit(int digit, int x, int y, int width, int height)
{
    int previousX = -1;
    int previousY = -1;
    for (const char* glyph = GLYPHS[digit]; *glyph;) {
        if (*glyph == ' ') {
            glyph++;
            continue;
        }
        if (*glyph == '|') {
            previousX = -1;
            glyph++;
            continue;
        }
        const int nextX = x + (glyph[0] - '0') * width / 4;
        const int nextY = y + (glyph[1] - '0') * height / 6;
        if (previousX >= 0) {
            thickLine(previousX, previousY, nextX, nextY, 2);
        }
        previousX = nextX;
        previousY = nextY;
        glyph += 2;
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

void halfMoon(int cx, int cy, int w, int H) {
    const int top = cy - H / 2;
    const int ih = H - 8;
    for (int j = 0; j < H; j++) {
        const float y = H - j - 0.5f;
        const int half = lroundf(w / 2.0f * sqrtf(1 - (y / H) * (y / H)));
        int hole = 0;
        if (HOLLOW_IDLE && y < ih) {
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
    const int m = static_cast<int>(t / 1.6f) % 3;

    float w = 28, h = 32, gx = 0, gy = 0;
    switch (current) {
        case EyeAnimation::IDLE:
            w = 34; h = 21 + sinf(f / 14) * 1.5f; gx = lookX; gy = lookY; break;
        case EyeAnimation::WAKE_DETECTED:
            w = 32; h = 38; break;
        case EyeAnimation::LISTENING:
        case EyeAnimation::RECORDING:
            w = 26; h = 40 + sinf(f / 5) * 2; gy = -2; break;
        case EyeAnimation::SENDING:
            w = 30; h = 24; break;
        case EyeAnimation::SPEAKING:
            w = 30 + talk * 4; h = 26 - talk * 6; gy = -9 + talk * 2; break;
        default: break;
    }
    spring(0, w); spring(1, h); spring(2, gx); spring(3, gy);
    const float scale[3][2] = {{1.15f, 0.85f}, {0.85f, 1.15f}, {1.0f, 0.8f}};
    for (int i = 0; i < 2; i++) K[i] += ((processing ? scale[m][i] : 1) - K[i]) * 0.25f;

    Q[0] += ((processing ? (m == 0 ? -6 : m == 1 ? 6 : 0) : 0) - Q[0]) * 0.2f;
    Q[1] += ((processing ? -4 : 0) - Q[1]) * 0.2f;

    if (current == EyeAnimation::SUCCESS) {
        const float y = 34 - fabsf(sinf(f / 5)) * 7;
        for (int cx : {36, 92}) {
            thickLine(cx - 13, y + 5, cx, y - 8, 3);
            thickLine(cx, y - 8, cx + 13, y + 5, 3);
        }
        thickLine(56, 52, 64, 57, 1);
        thickLine(64, 57, 72, 52, 1);
        const int pts[5][2] = {{10, 10}, {64, 9}, {118, 14}, {113, 52}, {14, 50}};
        for (int i = 0; i < 5; i++) {
            sparkle(pts[i][0], pts[i][1], lroundf(2 + 2 * sinf(f / 3 + i * 2)));
        }
    } else if (error && t < 1.6f) {
        const float s = sinf(f * 2.4f) * 5 * fmaxf(0, 1 - t);
        for (int cx : {36, 92}) {
            thickLine(cx + s - 10, 20, cx + s + 10, 42, 3);
            thickLine(cx + s + 10, 20, cx + s - 10, 42, 3);
        }
        for (int i = 0; i < 24; i++) {
            display.drawPixel(52 + i, 55 + ((i >> 2) & 1) * 3, SSD1306_WHITE);
        }
    } else {
        for (int i = 0; i < 2; i++) {
            float open = 1;
            if (idle) open = (wink && i == 0) ? 1 : blink;
            else if (!error && f >= blinkAt) open = blink;
            const int ex = lroundf((i ? 92 : 36) + P[2]);
            const int ey = lroundf(32 + P[3] - (K[i] - 1) * 8);
            const float hh = P[1] * open * K[i];
            const int ew = lroundf(P[0]);
            const int eh = fmaxf(2, roundf(hh));
            if (idle) {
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
                pupil(ex + lroundf(Q[0]), ey + lroundf(Q[1]) + (idle ? 2 : 0));
            }
            if (processing) {
                // curious eyebrows: the wider eye lifts its brow higher
                const int by = ey - eh / 2 - 5 - lroundf((K[i] - 1) * 14);
                thickLine(ex - 9, by + 2, ex, by - 1, 1);
                thickLine(ex, by - 1, ex + 9, by + 2, 1);
            }
        }
        if (error) display.drawFastHLine(58, 57, 13, SSD1306_WHITE);
        if (current == EyeAnimation::SPEAKING) {
            for (int i = 0; i < 15; i++) {
                const float a = 1 + talk * 7 * fabsf(sinf(i * 0.9f + f / 2)) * sinf((i + 1) / 16.0f * PI_F);
                thickLine(36 + i * 4, 55 - a, 36 + i * 4, 55 + a, 0);
            }
        }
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
                sparkle(lroundf(64 + cosf(a) * r * 1.5f), lroundf(32 + sinf(a) * r * 0.75f), 2);
            }
        }
    }

    display.display();
}

// Retained for future display-only timer use; the ESP32 no longer syncs sessions.
void drawStudyTimer(uint32_t remainingSeconds, const String& subject, bool paused)
{
    const uint32_t elapsed = millis() - timerDisplayStartedAt;
    char lines[8][22] = {};
    int lineCount = 0;
    const char* text = subject.c_str();
    while (*text && lineCount < 8) {
        while (*text == ' ') text++;
        if (!*text) break;
        int length = static_cast<int>(strlen(text));
        if (length > 21) {
            length = 21;
            while (length > 0 && text[length] != ' ') length--;
            if (length == 0) length = 21;
        }
        memcpy(lines[lineCount++], text, static_cast<size_t>(length));
        text += length;
    }

    display.clearDisplay();
    display.setTextColor(SSD1306_WHITE);
    display.setTextWrap(false);
    const int totalLines = lineCount > 2 ? lineCount + 1 : lineCount;
    int scrollOffset = 0;
    if (lineCount > 2) {
        const uint32_t step = elapsed / 1800;
        const uint32_t part = elapsed % 1800;
        scrollOffset = static_cast<int>(step % totalLines) * 10 +
            (part > 1400 ? static_cast<int>(part - 1400) / 40 : 0);
    }
    display.setTextSize(1);
    const int visibleLines = lineCount > 2 ? totalLines * 2 : lineCount;
    for (int i = 0; i < visibleLines; i++) {
        const int lineIndex = i % totalLines;
        if (lineIndex >= lineCount) continue;
        const int y = 43 + i * 10 - scrollOffset;
        if (y < 34 || y > 62) continue;
        const char* line = lines[lineIndex];
        display.setCursor(
            (128 - static_cast<int>(strlen(line)) * 6) / 2,
            y
        );
        display.print(line);
    }
    display.fillRect(0, 0, 128, 42, SSD1306_BLACK);
    display.fillRect(0, 62, 128, 2, SSD1306_BLACK);

    if (notificationVisible &&
        static_cast<int32_t>(millis() - notificationUntil) < 0) {
        String notice = notificationText;
        if (notice.length() > 20) notice = notice.substring(0, 20);
        display.setTextSize(1);
        display.setCursor((128 - static_cast<int>(notice.length()) * 6) / 2, 2);
        display.print(notice);
    } else if (paused) {
        display.setTextSize(1);
        display.setCursor(44, 2);
        display.print("PAUSED");
    }

    const bool hours = remainingSeconds >= 3600;
    const uint32_t values[5] = {
        remainingSeconds / 3600,
        remainingSeconds / 600 % 6,
        remainingSeconds / 60 % 10,
        remainingSeconds % 60 / 10,
        remainingSeconds % 10
    };
    const uint32_t minutes = remainingSeconds / 60;
    const int digits[5] = {
        static_cast<int>(hours ? values[0] : minutes / 10),
        static_cast<int>(hours ? values[1] : minutes % 10),
        static_cast<int>(hours ? values[2] : values[3]),
        static_cast<int>(hours ? values[3] : values[4]),
        static_cast<int>(values[4])
    };
    const int digitCount = hours ? 5 : 4;
    const int digitWidth = hours ? 12 : 15;
    const int pitch = hours ? 17 : 22;
    const int colonWidth = hours ? 7 : 10;
    int x = (128 - (digitCount * pitch + (hours ? 2 : 1) * colonWidth)) / 2 + 4;
    const uint32_t tick = elapsed % 1000;
    for (int i = 0; i < digitCount; i++) {
        if ((!hours && i == 2) || (hours && (i == 1 || i == 3))) {
            const int radius = tick < 500 ? 3 : 2;
            display.fillCircle(x + colonWidth / 2 - 4, 16, radius, SSD1306_WHITE);
            display.fillCircle(x + colonWidth / 2 - 4, 27, radius, SSD1306_WHITE);
            x += colonWidth;
        }
        bubbleDigit(digits[i], x, 9, digitWidth, 24);
        x += pitch;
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
    notificationUntil = millis() + durationMs;
    notificationVisible = true;
    if (studyTimerVisible) {
        drawStudyTimer(shownTimerSeconds, shownTimerSubject, shownTimerPaused);
    } else {
        idleStatusVisible = false;
        drawTextScreen(notificationText);
    }
}

void setIdleStatusText(const String& text)
{
    if (idleStatusText == text) {
        return;
    }
    idleStatusText = text;
    if (!studyTimerVisible && current == EyeAnimation::IDLE) {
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

void showStudyTimer(uint32_t remainingSeconds, const String& subject, bool paused)
{
    const String subjectLabel = subject.isEmpty() ? "Study" : subject;
    if (studyTimerVisible &&
        shownTimerSeconds == remainingSeconds &&
        shownTimerSubject == subjectLabel &&
        shownTimerPaused == paused) {
        return;
    }
    if (!studyTimerVisible || shownTimerSubject != subjectLabel) {
        timerDisplayStartedAt = millis();
    }
    studyTimerVisible = true;
    shownTimerSeconds = remainingSeconds;
    shownTimerSubject = subjectLabel;
    shownTimerPaused = paused;
    drawStudyTimer(remainingSeconds, subjectLabel, paused);
}

void setEyeAnimation(EyeAnimation animation) {
    studyTimerVisible = false;
    shownTimerSeconds = UINT32_MAX;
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
    } else if (notificationVisible) {
        drawTextScreen(notificationText);
    } else {
        drawEyes(startedAt);
    }
}

void updateEyeAnimation() {
    if (studyTimerVisible) {
        if (notificationVisible &&
            static_cast<int32_t>(millis() - notificationUntil) >= 0) {
            notificationVisible = false;
            drawStudyTimer(shownTimerSeconds, shownTimerSubject, shownTimerPaused);
        }
        static uint32_t lastTimerFrame = 0;
        const uint32_t now = millis();
        if (now - lastTimerFrame >= 40) {
            lastTimerFrame = now;
            drawStudyTimer(shownTimerSeconds, shownTimerSubject, shownTimerPaused);
        }
        return;
    }
    const uint32_t now = millis();
    if (notificationVisible) {
        if (static_cast<int32_t>(now - notificationUntil) < 0) {
            return;
        }
        notificationVisible = false;
        nextFrameAt = now;
        drawEyes(now);
        return;
    }
    if (idleStatusVisible) {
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
