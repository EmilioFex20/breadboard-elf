// HC-SR04 on ESP32. Trig on GPIO25, Echo on GPIO26 through a 10k / 14.7k divider.
const int TRIG = 25, ECHO = 26;

void setup() {
  Serial.begin(115200);
  pinMode(TRIG, OUTPUT);
  pinMode(ECHO, INPUT);
}

void loop() {
  digitalWrite(TRIG, LOW);
  delayMicroseconds(2);
  digitalWrite(TRIG, HIGH);
  delayMicroseconds(10);
  digitalWrite(TRIG, LOW);
  unsigned long us = pulseIn(ECHO, HIGH, 30000);
  if (us == 0) Serial.println("No echo");
  else Serial.printf("%.1f cm\n", us / 58.0);
  delay(500);
}
