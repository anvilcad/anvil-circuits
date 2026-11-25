void setup(){ Serial.begin(115200); pinMode(4, OUTPUT); delay(200); Serial.println("hello"); }
void loop(){ digitalWrite(4, HIGH); delay(100); digitalWrite(4, LOW); delay(100); }
