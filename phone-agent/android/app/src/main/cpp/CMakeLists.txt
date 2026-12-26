cmake_minimum_required(VERSION 3.22.1)
project(phoneagent_llama C CXX)

set(CMAKE_CXX_STANDARD 17)

# llama.cpp as static libraries inside one JNI library.
set(BUILD_SHARED_LIBS OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_COMMON OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_TESTS OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_TOOLS OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_EXAMPLES OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_SERVER OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_APP OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_MTMD OFF CACHE BOOL "" FORCE)
set(LLAMA_CURL OFF CACHE BOOL "" FORCE)
set(LLAMA_OPENSSL OFF CACHE BOOL "" FORCE)
set(GGML_NATIVE OFF CACHE BOOL "" FORCE)
set(GGML_OPENMP OFF CACHE BOOL "" FORCE)
set(GGML_LLAMAFILE OFF CACHE BOOL "" FORCE)
# ARMv8.2 with dot product and fp16: every phone CPU since about 2019,
# including the OPPO F33 Pro's Dimensity 6360 (Cortex-A76 + A55).
set(GGML_CPU_ARM_ARCH "armv8.2-a+dotprod+fp16" CACHE STRING "" FORCE)

add_subdirectory(${LLAMA_SRC} llama-build)

add_library(phoneagent_llama SHARED llama_jni.cpp)
target_link_libraries(phoneagent_llama llama android log)

# espeak-ng 1.52 (text to phonemes only) for owner voices, in its own library.
set(ESPEAK_LIB ${ESPEAK_SRC}/src/libespeak-ng)
set(ESPEAK_SOURCES
    common mnemonics error ieee80 compiledata compiledict dictionary encoding
    intonation langopts numbers phoneme phonemelist readclause setlengths
    soundicon spect ssml synthdata synthesize tr_languages translate
    translateword voices wavegen speech espeak_api)
list(TRANSFORM ESPEAK_SOURCES PREPEND ${ESPEAK_LIB}/)
list(TRANSFORM ESPEAK_SOURCES APPEND .c)
file(GLOB UCD_SOURCES ${ESPEAK_SRC}/src/ucd-tools/src/*.c)
add_library(phoneagent_espeak SHARED ${ESPEAK_SOURCES} ${UCD_SOURCES} espeak/sangam_phonemes.c espeak/espeak_jni.c)
target_include_directories(phoneagent_espeak PRIVATE
    espeak ${ESPEAK_SRC}/src/include ${ESPEAK_SRC}/src/include/compat
    ${ESPEAK_SRC}/src/ucd-tools/src/include ${ESPEAK_LIB})
target_compile_definitions(phoneagent_espeak PRIVATE LIBESPEAK_NG_EXPORT=1 PATH_ESPEAK_DATA="/nonexistent")
target_compile_options(phoneagent_espeak PRIVATE -O2 -fwrapv -Wno-everything)
target_link_libraries(phoneagent_espeak log)
