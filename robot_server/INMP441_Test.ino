
#include <Arduino.h>
#include "driver/i2s.h"

#define I2S_WS   4
#define I2S_SCK  19
#define I2S_SD   34

#define SAMPLE_RATE 16000
#define BUFFER_SIZE 512

int32_t samples[BUFFER_SIZE];

void setup() {
  Serial.begin(115200);
  delay(1000);

  i2s_config_t i2s_config = {
    .mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_RX),
    .sample_rate = SAMPLE_RATE,
    .bits_per_sample = I2S_BITS_PER_SAMPLE_32BIT,
    .channel_format = I2S_CHANNEL_FMT_ONLY_LEFT,
    .communication_format = I2S_COMM_FORMAT_STAND_I2S,
    .intr_alloc_flags = ESP_INTR_FLAG_LEVEL1,
    .dma_buf_count = 8,
    .dma_buf_len = BUFFER_SIZE,
    .use_apll = false,
    .tx_desc_auto_clear = false,
    .fixed_mclk = 0
  };

  i2s_pin_config_t pin_config = {
    .bck_io_num = I2S_SCK,
    .ws_io_num = I2S_WS,
    .data_out_num = I2S_PIN_NO_CHANGE,
    .data_in_num = I2S_SD
  };

  esp_err_t result = i2s_driver_install(
    I2S_NUM_0, &i2s_config, 0, NULL
  );

  if (result != ESP_OK) {
    Serial.println("I2S driver installation failed!");
    while (true) delay(1000);
  }

  result = i2s_set_pin(I2S_NUM_0, &pin_config);

  if (result != ESP_OK) {
    Serial.println("I2S pin configuration failed!");
    while (true) delay(1000);
  }

  Serial.println("INMP441 microphone initialized!");
  Serial.println("Speak near the microphone.");
}

void loop() {
  size_t bytes_read = 0;

  esp_err_t result = i2s_read(
    I2S_NUM_0,
    samples,
    sizeof(samples),
    &bytes_read,
    portMAX_DELAY
  );

  if (result == ESP_OK && bytes_read > 0) {
    int sample_count = bytes_read / sizeof(int32_t);

    int64_t sum = 0;

    for (int i = 0; i < sample_count; i++) {
      // Convert 24-bit microphone data from its 32-bit I2S slot.
      int32_t sample = samples[i] >> 8;
      sum += abs(sample);
    }

    int average = sum / sample_count;

    Serial.print("Audio level: ");
    Serial.println(average);
  }
}
