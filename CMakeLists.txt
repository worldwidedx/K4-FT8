cmake_minimum_required(VERSION 3.13)
project(KuiFt8 LANGUAGES CXX)

set(CMAKE_AUTOMOC ON)
find_package(Qt5 REQUIRED COMPONENTS Widgets Network)
add_library(k4ft8 MODULE ft8.cpp fnapp.h fnrow.h receivepage.h bandselector.h nexttx.h passwordpage.h stockpage.h updatepage.h ft8plugin.json)
target_compile_features(k4ft8 PRIVATE cxx_std_11)
target_link_libraries(k4ft8 PRIVATE Qt5::Widgets Qt5::Network)
add_library(k4fnrow MODULE fnrow.cpp fnapp.h fnrow.h fnrowplugin.json)
target_compile_features(k4fnrow PRIVATE cxx_std_11)
target_link_libraries(k4fnrow PRIVATE Qt5::Widgets)
set_target_properties(k4ft8 k4fnrow PROPERTIES
    LIBRARY_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/plugins/generic"
    RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/plugins/generic")

option(K4_BUILD_TESTS "Build offscreen touchscreen tests" OFF)
if(K4_BUILD_TESTS)
    enable_testing()
    add_executable(updatepage_test test/updatepage_test.cpp)
    target_compile_features(updatepage_test PRIVATE cxx_std_14)
    target_link_libraries(updatepage_test PRIVATE Qt5::Widgets Qt5::Network)
    add_test(NAME updatepage COMMAND updatepage_test)
    set_tests_properties(updatepage PROPERTIES ENVIRONMENT "QT_QPA_PLATFORM=offscreen")
endif()
