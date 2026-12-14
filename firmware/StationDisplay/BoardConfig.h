#pragma once
// 2019.1 NB-IoT board, from the Chapter 2 UTFT example:
// UTFT(QD_TFT180A, SDA=7, SCL=8, CS=5, RST=4, RS=6).
// Check the wiring before using this configuration on a different board.
#ifndef SEAT_TFT
#define SEAT_TFT 1
#endif
#ifndef SEAT_TFT_SOFTWARE_SPI
#define SEAT_TFT_SOFTWARE_SPI 1
#endif
#ifndef SEAT_BH1750
#define SEAT_BH1750 0
#endif
#ifndef SEAT_DHT11
#define SEAT_DHT11 1
#endif
constexpr int8_t TFT_CS = 5;
constexpr int8_t TFT_DC = 6;
constexpr int8_t TFT_RST = 4;
#if SEAT_TFT_SOFTWARE_SPI
constexpr int8_t TFT_MOSI = 7;
constexpr int8_t TFT_SCK = 8;
#endif
// The PCB has a backlight switch; GPIO backlight control is unverified.
constexpr int8_t TFT_BL = -1;
constexpr uint8_t TFT_BL_ON = HIGH;
// Use the onboard D13 LED as the lamp-command indicator for this setup.
#ifndef SEAT_LAMP_PIN
#define SEAT_LAMP_PIN 13
#endif
#ifndef SEAT_FEEDBACK_PIN
#define SEAT_FEEDBACK_PIN -1
#endif
constexpr int8_t LAMP_PIN = SEAT_LAMP_PIN;
constexpr uint8_t LAMP_ON = HIGH;
constexpr int8_t LAMP_FEEDBACK_PIN = SEAT_FEEDBACK_PIN;
constexpr uint8_t LAMP_FEEDBACK_ON = HIGH;
constexpr uint8_t LIGHT_ADDRESS = 0x23;
