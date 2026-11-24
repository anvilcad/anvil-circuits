// Blink on D13 (PB5) plus a serial line per toggle, so an emulator run can be
// checked both from the pin trace and from UART output.
void setup() { pinMode(LED_BUILTIN, OUTPUT); Serial.begin(115200); }
void loop() {
  digitalWrite(LED_BUILTIN, HIGH); Serial.println("on");  delay(500);
  digitalWrite(LED_BUILTIN, LOW);  Serial.println("off"); delay(500);
}
