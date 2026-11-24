// SSD1306 over I2C at 0x3C: a filled 10x10 square at (5,5) and one pixel at (100,50).
#include <Wire.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
Adafruit_SSD1306 d(128, 64, &Wire, -1);
void setup() {
  Serial.begin(115200);
  if (!d.begin(SSD1306_SWITCHCAPVCC, 0x3C)) { Serial.println("no oled"); while (1) {} }
  d.clearDisplay();
  d.fillRect(5, 5, 10, 10, SSD1306_WHITE);
  d.drawPixel(100, 50, SSD1306_WHITE);
  d.display();
  Serial.println("drawn");
}
void loop() {}
