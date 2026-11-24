// Echoes serial input back upper-cased, line by line.
void setup() { Serial.begin(115200); Serial.println("ready"); }
void loop() {
  if (Serial.available()) { char c = Serial.read(); Serial.write(toupper(c)); }
}
