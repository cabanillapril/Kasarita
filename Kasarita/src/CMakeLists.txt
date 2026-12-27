file(GLOB_RECURSE project_sources CONFIGURE_DEPENDS
    "*.c"
    "*.cpp"
)

idf_component_register(
    SRCS ${project_sources}
    INCLUDE_DIRS "." "../include"
    REQUIRES arduino microWakeWord
)
