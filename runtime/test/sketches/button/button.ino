// Button on D2 (to GND, internal pull-up) drives the LED on D13 and reports.
void setup() { pinMode(2, INPUT_PULLUP); pinMode(13, OUTPUT); Serial.begin(115200); }
int last = -1;
void loop() {
  int pressed = digitalRead(2) == LOW;
  digitalWrite(13, pressed);
  if (pressed != last) { Serial.println(pressed ? "down" : "up"); last = pressed; }
}
