file(GLOB_RECURSE project_sources
    "*.c"
    "*.cpp"
)

idf_component_register(
    SRCS ${project_sources}
    INCLUDE_DIRS "." "../include"
    REQUIRES framework-arduinoespressif32 microWakeWord
    EMBED_FILES "${CMAKE_CURRENT_LIST_DIR}/../wake_word/hey_kasarita.tflite"
)
