cmake_minimum_required(VERSION 3.16)

list(APPEND EXTRA_COMPONENT_DIRS "${CMAKE_CURRENT_LIST_DIR}/src")

include($ENV{IDF_PATH}/tools/cmake/project.cmake)

find_package(Git QUIET)
if(GIT_FOUND)
    execute_process(
        COMMAND "${GIT_EXECUTABLE}" rev-parse --verify HEAD
        WORKING_DIRECTORY "${CMAKE_CURRENT_LIST_DIR}"
        RESULT_VARIABLE has_git_head
        OUTPUT_QUIET
        ERROR_QUIET
    )
    if(NOT has_git_head EQUAL 0)
        function(git_describe output_variable repository_directory)
            set(${output_variable} "HEAD-HASH-NOTFOUND" PARENT_SCOPE)
        endfunction()
    endif()
endif()

project(Kasarita)

idf_component_get_property(micro_wake_word_lib microWakeWord COMPONENT_LIB)
target_include_directories(
    "${micro_wake_word_lib}"
    PRIVATE "${CMAKE_CURRENT_LIST_DIR}/include"
)
