cmake_minimum_required(VERSION 3.16)
project(librevna_math LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

set(LIBREVNA_MATH_SOURCES
    src/fftcomplex.cpp
    src/util.cpp
    src/parameters.cpp
    src/touchstone.cpp
    src/calkit.cpp
    src/calibration.cpp
    src/deembedding.cpp
    src/tdr.cpp
    src/c_api.cpp
)

add_library(librevna_math SHARED ${LIBREVNA_MATH_SOURCES})
target_include_directories(librevna_math
    PUBLIC
        ${CMAKE_CURRENT_SOURCE_DIR}/include
    PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}/src
        ${CMAKE_CURRENT_SOURCE_DIR}/third_party
)
target_compile_options(librevna_math PRIVATE -O3 -Wall -Wextra -fvisibility=hidden)

add_executable(test_math tests/test_math.cpp ${LIBREVNA_MATH_SOURCES})
target_include_directories(test_math
    PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}/include
        ${CMAKE_CURRENT_SOURCE_DIR}/src
        ${CMAKE_CURRENT_SOURCE_DIR}/third_party
)
target_compile_options(test_math PRIVATE -O2 -Wall -Wextra)
