# Sangam call box: an original ESP32 acting as a Bluetooth hands-free headset
# for the business phone, passing SIM call audio to and from the phone agent app
# over the board's USB serial port.
cmake_minimum_required(VERSION 3.16)
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(sangam_callbox)
