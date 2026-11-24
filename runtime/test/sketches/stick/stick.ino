// Joystick on A0 (HORZ) / A1 (VERT), its button on D2 (to GND, pull-up), a slide
// switch on D3 (pin 2; pins 1/3 to GND/5V). Globals for the watch test.
long loops = 0;
int lastX = 0;
void setup() { pinMode(2, INPUT_PULLUP); pinMode(3, INPUT); Serial.begin(115200); }
void loop() {
  lastX = analogRead(A0);
  int y = analogRead(A1);
  loops++;
  if (loops % 200 == 0) {
    Serial.print("x="); Serial.print(lastX); Serial.print(" y="); Serial.print(y);
    Serial.print(" sel="); Serial.print(digitalRead(2)); Serial.print(" sw="); Serial.println(digitalRead(3));
  }
}
