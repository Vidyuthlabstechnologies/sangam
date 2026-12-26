# Sangam call box firmware

Turns an **original ESP32** board into a Bluetooth hands-free headset for the
business phone. When a call comes in on the business's own SIM, the box
answers it as a headset would, and passes the call audio both ways to the
phone agent app over a USB cable. The AI on the phone listens and talks; the
caller hears it on the business's own number. No phone line provider, no new
number.

```
caller ── mobile network ── business phone (SIM) ══ Bluetooth (headset) ══ ESP32 call box
                                   ▲                                          │
                                   └──────────── USB OTG cable ───────────────┘
                              phone agent app: hear -> think -> speak
```

## What to buy (about Rs 700)

| Part | Notes |
|---|---|
| ESP32 DevKit with **ESP32-WROOM-32** (often sold as "ESP32 DevKit V1" or "ESP32-DevKitC", 38 or 30 pins) | Must be the original ESP32. ESP32-S3, -C3, -C6 and -S2 have no Bluetooth Classic and cannot be a headset. |
| USB cable for the board (micro-USB or USB-C, whichever the board has) | Must carry data, not only charge. |
| USB OTG adapter for the phone (USB-C male to USB-A female, or a direct USB-C to micro-USB OTG cable) | The OPPO F33 Pro has USB-C. The phone powers the board through it. |

## Flash it (once, from a Windows computer, no installs)

1. Download `sangam-callbox-merged.bin` (from the project files or the GitHub
   Actions run "Phone agent proof", artifact `callbox-firmware`).
2. Plug the ESP32 into the computer with its USB cable. Windows 10/11 usually
   installs the USB driver by itself. If no new COM port appears in Device
   Manager, install the driver for the chip printed on the board near the USB
   socket: CP2102 (Silicon Labs "CP210x VCP") or CH340 (WCH "CH341SER").
3. Open **https://espressif.github.io/esptool-js/** in Chrome or Edge.
4. Baud rate 921600, click **Connect**, pick the board's COM port.
   If it stays on "Connecting...", hold the board's **BOOT** button until it connects.
5. Set Flash Address to **0x0**, choose `sangam-callbox-merged.bin`, click **Program**.
   It takes under a minute.
6. Unplug. The box is ready; the blue LED blinks slowly when it is powered.

## Use it

1. Plug the box into the business phone with the OTG adapter. Allow the
   phone agent app to use the USB device when asked. On OPPO/ColorOS, turn on
   **Settings > Additional settings > OTG connection** first (ColorOS turns it
   off after 10 minutes of no use).
2. Phone **Settings > Bluetooth**, pair **Sangam Call Box**, and allow it to
   handle calls. The LED goes solid when the phone is linked.
3. In the app, open **Call box**, tap **Connect box**. "Phone link: connected"
   should show.
4. Call the business number from another phone. The agent answers after two
   rings and greets the caller. The LED blinks fast while call audio flows.

To take a call yourself while the box is connected, pick "Phone" as the
audio output on the call screen, or switch the box off.

LED: slow blink = waiting for the phone, solid = phone linked, fast blink = on a call.

## Build from source

ESP-IDF v5.5 (tested with v5.5.7):

```
idf.py set-target esp32
idf.py build
cd build && python -m esptool --chip esp32 merge_bin -o sangam-callbox-merged.bin @flash_args
```

Key settings are in `sdkconfig.defaults`: HFP hands-free client, call audio
over HCI decoded by the stack (8 kHz CVSD or 16 kHz mSBC), and UART0 reserved
for the app protocol (`../docs/callbox-protocol.md`).

## Known limits of this first version

- Not yet tried on real hardware: built and checked in the cloud only.
- One call at a time (Bluetooth hands-free carries one call's audio).
- While the box is linked, the phone sends every call's audio to it.
- The phone must stay on and the app open (screen kept on by the app).
