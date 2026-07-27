# BOX-3 Agent configuration with TinyUF2 NVS

This factory application exposes the device configuration as `CONFIG.INI` on
the USB mass-storage drive named `ESP-Box`. It is used to configure Wi-Fi and
the self-hosted NAS Agent without embedding credentials in the main firmware.

Edit the existing values in `CONFIG.INI`:

```ini
[configuration]
ssid=YOUR_WIFI_NAME
password=YOUR_WIFI_PASSWORD
ChatGPT_key=sk-YOUR_DEVICE_TOKEN
Base_url=ws://NAS_IP:8765/api-ws/v1/realtime
```

`ChatGPT_key` is retained as the NVS key name for backward compatibility, but
its value is now a per-device NAS Agent token, not a cloud model API key.
Use `wss://agent.example.com/api-ws/v1/realtime` after a trusted TLS
certificate has been configured on the NAS.

## Build

Run `idf.py build` to build the project.

## Flash 

Since this project functions as a "factory app" for chatgpt_demo, we exclusively employ the "esptool" to flash the binaries. Checkout the [partition table](../partitions.csv)

```bash
python -m esptool -p /dev/ttyACM0 --chip esp32s3 -b 460800 --before default_reset --after hard_reset write_flash --flash_mode dio --flash_size 16MB --flash_freq 80m 0x700000 build/factory_nvs.bin

```

Check the [original implementation of Tinyuf2](https://github.com/espressif/esp-iot-solution/tree/master/components/usb/esp_tinyuf2) for more information. For more details of follow the [chatgpt_demo](../README.md) project.
