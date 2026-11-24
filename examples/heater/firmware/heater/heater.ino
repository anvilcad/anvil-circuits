// Heater controller: hold the board at SETPOINT_C with a PI loop.
//
// D9  -> 100 R -> IRLZ44N gate; heater is 47 R / 5 W from 12 V (3.06 W at 100 %)
// A0  <- NTC divider: +5V -- NTC 10k (B 3950) -- A0 -- 10k -- GND
// D13 -> status LED, on while the heater is driven
//
// PWM on D9 is analogWrite (Timer1, about 490 Hz), slow enough for the gate
// resistor and fine for a resistive heater.

const float SETPOINT_C = 60.0;
const float KP = 40.0;      // duty counts per degree
const float KI = 2.0;       // duty counts per degree-second
const float BETA = 3950.0, R25 = 10000.0, RFIXED = 10000.0;

float integral = 0;
unsigned long lastPrint = 0, lastStep = 0;

float readTempC() {
  int adc = analogRead(A0);
  if (adc <= 0) return -273.15;
  if (adc >= 1023) return 999;
  float v = adc / 1023.0;                 // OUT / VCC = RFIXED / (RFIXED + R_ntc)
  float rNtc = RFIXED * (1.0 / v - 1.0);
  return 1.0 / (1.0 / 298.15 + log(rNtc / R25) / BETA) - 273.15;
}

void setup() {
  pinMode(9, OUTPUT);
  pinMode(13, OUTPUT);
  Serial.begin(115200);
  Serial.println("heater controller up");
}

void loop() {
  unsigned long now = millis();
  if (now - lastStep < 100) return;       // 10 Hz control loop
  float dt = (now - lastStep) / 1000.0;
  lastStep = now;
  float t = readTempC();
  float err = SETPOINT_C - t;
  float out = KP * err + KI * integral;
  // anti-windup: only integrate while the output is not saturated
  if (out > 0 && out < 255) integral += err * dt;
  int duty = constrain((int)out, 0, 255);
  analogWrite(9, duty);
  digitalWrite(13, duty > 0);
  if (now - lastPrint >= 1000) {
    lastPrint = now;
    Serial.print("T="); Serial.print(t, 1);
    Serial.print(" duty="); Serial.println(duty);
  }
}
