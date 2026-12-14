#include "BoardConfig.h"
#if SEAT_TFT
#include <Adafruit_GFX.h>
#include <Adafruit_ST7735.h>
#if SEAT_TFT_SOFTWARE_SPI
Adafruit_ST7735 screen(TFT_CS, TFT_DC, TFT_MOSI, TFT_SCK, TFT_RST);
#else
Adafruit_ST7735 screen(TFT_CS, TFT_DC, TFT_RST);
#endif
#endif
#if SEAT_BH1750
#include <Wire.h>
#endif
#if SEAT_DHT11
#include <DHT.h>
DHT dht(A2, DHT11);
#endif

constexpr unsigned long LINK_TIMEOUT = 6000;
char input[66];
uint8_t used = 0;
bool discardLine = false;
bool lampCommandedOn = false;
bool hadLink = false;
unsigned long lastPing = 0;
unsigned long lastSample = 0;
unsigned long lastEnvironment = 0;
char lastView[10] = "";
char lastText[12] = "";

void setLamp(bool on) {
  lampCommandedOn = on;
  if (LAMP_PIN >= 0) digitalWrite(LAMP_PIN, on ? LAMP_ON : !LAMP_ON);
}

#if SEAT_TFT
void clearDisplayText() {
  if (lastText[0] && strcmp(lastText, "-")) {
    // The built-in font uses an 18 x 24 cell at text size 3.
    screen.fillRect(9, 77, strlen(lastText) * 18, 24, ST77XX_BLACK);
  }
}
#endif

void show(const char *view, const char *text) {
#if SEAT_TFT
  const bool viewChanged = strcmp(lastView, view) != 0;
  const bool textChanged = strcmp(lastText, text) != 0;
  if (!viewChanged && !textChanged) return;
  const bool wasOff = !strcmp(lastView, "OFF");
  if (!strcmp(view, "OFF")) {
    if (lastView[0] && !wasOff) {
      // DISPOFF does not erase display memory. Erase the code or countdown
      // first, then the two labels, without a slow full-screen SPI fill.
      clearDisplayText();
      screen.fillRect(12, 42, 108, 16, ST77XX_BLACK);  // "TIME LEFT"
      screen.fillRect(12, 12, 84, 16, ST77XX_BLACK);   // "SEAT 01"
    }
    screen.writeCommand(ST77XX_DISPOFF);
    if (TFT_BL >= 0) digitalWrite(TFT_BL, !TFT_BL_ON);
  } else {
    if (wasOff) {
      screen.setCursor(12, 12);
      screen.setTextSize(2);
      screen.setTextColor(ST77XX_WHITE);
      screen.print(F("SEAT 01"));
    }
    if (viewChanged) {
      if (!wasOff) screen.fillRect(12, 42, 108, 16, ST77XX_BLACK);
      screen.setCursor(12, 42);
      screen.setTextSize(2);
      screen.setTextColor(ST77XX_WHITE);
      if (!strcmp(view, "CODE")) screen.print(F("CHECK IN"));
      else if (!strcmp(view, "WORKING")) screen.print(F("IN USE"));
      else if (!strcmp(view, "WAIT")) {
        screen.setTextColor(ST77XX_YELLOW);
        screen.print(F("TIME LEFT"));
      } else if (!strcmp(view, "FAULT")) {
        screen.setTextColor(ST77XX_RED);
        screen.print(F("OFFLINE"));
      } else screen.print(F("CHECKED"));
    }
    if (textChanged || wasOff) {
      if (!wasOff) clearDisplayText();
      screen.setCursor(9, 77);
      screen.setTextSize(3);
      screen.setTextColor(ST77XX_WHITE);
      if (strcmp(text, "-")) screen.print(text);
    }
    if (wasOff) {
      screen.writeCommand(ST77XX_DISPON);
      if (TFT_BL >= 0) digitalWrite(TFT_BL, TFT_BL_ON);
    }
  }
  strncpy(lastView, view, sizeof(lastView) - 1);
  strncpy(lastText, text, sizeof(lastText) - 1);
#endif
}

void ack(const char *id, const char *result) {
  Serial.print(F("ACK "));
  Serial.print(id);
  Serial.print(' ');
  Serial.println(result);
}

void execute(char *line) {
  if (!strcmp(line, "PING")) {
    lastPing = millis();
    hadLink = true;
    Serial.println(F("PONG"));
    return;
  }
  char *id = strtok(line, " ");
  char *operation = strtok(nullptr, " ");
  char *value = strtok(nullptr, " ");
  if (!id || !operation || !value) return;
  if (!strcmp(operation, "LAMP") && (!strcmp(value, "0") || !strcmp(value, "1"))) {
    const bool on = value[0] == '1';
    if (LAMP_PIN < 0 || (on && !hadLink)) {
      ack(id, "ERR");
      return;
    }
    setLamp(on);
    // Let an existing relay/feedback interface settle before reporting.
    delay(100);
    const bool actual = LAMP_FEEDBACK_PIN < 0 ? lampCommandedOn
                                            : digitalRead(LAMP_FEEDBACK_PIN) == LAMP_FEEDBACK_ON;
    ack(id, LAMP_FEEDBACK_PIN >= 0 ? (actual ? "F1" : "F0") : (actual ? "1" : "0"));
  } else if (!strcmp(operation, "DISPLAY")) {
    char *text = strtok(nullptr, " ");
    if (!text || strlen(value) >= sizeof(lastView) || strlen(text) >= sizeof(lastText)) {
      ack(id, "ERR");
      return;
    }
    show(value, text);
    ack(id, SEAT_TFT ? "OK" : "ERR");
  } else ack(id, "ERR");
}

#if SEAT_BH1750
uint8_t lightAddress = 0;
bool lightMissingReported = false;

bool lightCommand(uint8_t address, uint8_t byte) {
  Wire.beginTransmission(address);
  Wire.write(byte);
  return Wire.endTransmission() == 0;
}

bool startLight(uint8_t address) {
  if (!lightCommand(address, 0x01) || !lightCommand(address, 0x10)) return false;
  lightAddress = address;
  lightMissingReported = false;
  Serial.print(F("BH1750 0x"));
  Serial.println(address, HEX);
  return true;
}

void sampleLight() {
  if (lightAddress == 0) {
    const uint8_t alternate = LIGHT_ADDRESS == 0x23 ? 0x5C : 0x23;
    if (!startLight(LIGHT_ADDRESS) && !startLight(alternate) && !lightMissingReported) {
      Serial.println(F("BH1750 NOT FOUND (0x23/0x5C)"));
      lightMissingReported = true;
    }
    return;
  }
  if (Wire.requestFrom(lightAddress, (uint8_t)2) != 2) {
    lightAddress = 0;
    return;
  }
  uint16_t raw = static_cast<uint16_t>(Wire.read()) << 8;
  raw |= Wire.read();
  Serial.print(F("LUX "));
  Serial.println(raw / 1.2f, 1);
}
#endif

void setup() {
  if (LAMP_PIN >= 0) {
    digitalWrite(LAMP_PIN, !LAMP_ON);
    pinMode(LAMP_PIN, OUTPUT);
  }
  if (LAMP_FEEDBACK_PIN >= 0) pinMode(LAMP_FEEDBACK_PIN, INPUT);
  setLamp(false);
  Serial.begin(9600);
#if SEAT_TFT
  if (TFT_BL >= 0) pinMode(TFT_BL, OUTPUT);
  screen.initR(INITR_144GREENTAB);
  screen.setRotation(1);
  screen.setTextWrap(false);
  show("OFF", "-");
  screen.fillScreen(ST77XX_BLACK);
#endif
#if SEAT_BH1750
  Wire.begin();
#if defined(WIRE_HAS_TIMEOUT)
  Wire.setWireTimeout(25000, true);
#endif
#endif
#if SEAT_DHT11
  dht.begin();
#endif
}

void loop() {
  unsigned long now = millis();
  if (hadLink && now - lastPing >= LINK_TIMEOUT) {
    hadLink = false;
    setLamp(false);
    show("FAULT", "-");
  }
  while (Serial.available()) {
    char ch = static_cast<char>(Serial.read());
    if (ch == '\r') continue;
    if (ch == '\n') {
      if (!discardLine) {
        input[used] = '\0';
        execute(input);
      }
      used = 0;
      discardLine = false;
    } else if (used < sizeof(input) - 1) {
      input[used++] = ch;
    } else discardLine = true;
  }
#if SEAT_BH1750
  if (now - lastSample >= 1000) {
    lastSample = now;
    sampleLight();
  }
#endif
#if SEAT_DHT11
  if (now - lastEnvironment >= 5000) {
    lastEnvironment = now;
    float temperature = dht.readTemperature(), humidity = dht.readHumidity();
    if (!isnan(temperature) && !isnan(humidity)) {
      Serial.print(F("ENV "));
      Serial.print(temperature, 1);
      Serial.print(' ');
      Serial.println(humidity, 1);
    }
  }
#endif
}
