// Pot wiper on A0 sets LED brightness on D9 (PWM) and is printed.
void setup() { pinMode(9, OUTPUT); Serial.begin(115200); }
void loop() {
  int v = analogRead(A0);
  analogWrite(9, v / 4);
  Serial.print("adc "); Serial.println(v);
  delay(50);
}
