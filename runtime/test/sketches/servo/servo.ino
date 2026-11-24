// Servo on D9: 0, 90, 180 degrees, 400 ms each, then holds 180.
#include <Servo.h>
Servo s;
void setup() { s.attach(9); Serial.begin(115200); }
void loop() {
  int a[] = {0, 90, 180};
  for (int i = 0; i < 3; i++) { s.write(a[i]); Serial.println(a[i]); delay(400); }
  while (1) {}
}
