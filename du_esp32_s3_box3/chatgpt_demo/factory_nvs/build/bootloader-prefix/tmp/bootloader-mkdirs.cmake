# Distributed under the OSI-approved BSD 3-Clause License.  See accompanying
# file Copyright.txt or https://cmake.org/licensing for details.

cmake_minimum_required(VERSION 3.5)

file(MAKE_DIRECTORY
  "D:/ESPIDF/esp32_5.2/v5.2/esp-idf/components/bootloader/subproject"
  "D:/ESPIDF/IO/esp-box/examples/chatgpt_demo/factory_nvs/build/bootloader"
  "D:/ESPIDF/IO/esp-box/examples/chatgpt_demo/factory_nvs/build/bootloader-prefix"
  "D:/ESPIDF/IO/esp-box/examples/chatgpt_demo/factory_nvs/build/bootloader-prefix/tmp"
  "D:/ESPIDF/IO/esp-box/examples/chatgpt_demo/factory_nvs/build/bootloader-prefix/src/bootloader-stamp"
  "D:/ESPIDF/IO/esp-box/examples/chatgpt_demo/factory_nvs/build/bootloader-prefix/src"
  "D:/ESPIDF/IO/esp-box/examples/chatgpt_demo/factory_nvs/build/bootloader-prefix/src/bootloader-stamp"
)

set(configSubDirs )
foreach(subDir IN LISTS configSubDirs)
    file(MAKE_DIRECTORY "D:/ESPIDF/IO/esp-box/examples/chatgpt_demo/factory_nvs/build/bootloader-prefix/src/bootloader-stamp/${subDir}")
endforeach()
if(cfgdir)
  file(MAKE_DIRECTORY "D:/ESPIDF/IO/esp-box/examples/chatgpt_demo/factory_nvs/build/bootloader-prefix/src/bootloader-stamp${cfgdir}") # cfgdir has leading slash
endif()
