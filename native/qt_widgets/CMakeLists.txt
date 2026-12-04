cmake_minimum_required(VERSION 3.21)
project(RustMechWidgets LANGUAGES CXX)

# This library shares the Qt runtime used by the pinned PySide6 environment.
find_package(Qt6 6.11.0 EXACT REQUIRED COMPONENTS Widgets)

set(forms "${CMAKE_CURRENT_SOURCE_DIR}/../../assets/ui")
qt6_wrap_ui(form_headers
    "${forms}/application_settings.ui"
    "${forms}/mechanic_shell.ui"
    "${forms}/startup_workspace.ui"
)

add_library(rustmech_widgets SHARED widgets.cpp ${form_headers})
target_compile_features(rustmech_widgets PRIVATE cxx_std_17)
target_include_directories(rustmech_widgets PRIVATE "${CMAKE_CURRENT_BINARY_DIR}")
target_link_libraries(rustmech_widgets PRIVATE Qt6::Widgets)
set_target_properties(rustmech_widgets PROPERTIES CXX_VISIBILITY_PRESET hidden)
install(TARGETS rustmech_widgets RUNTIME DESTINATION . LIBRARY DESTINATION .)
