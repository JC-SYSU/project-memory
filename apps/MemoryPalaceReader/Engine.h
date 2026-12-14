#pragma once
#include <stddef.h>
// NULL means success. Caller frees a returned error with free().
char *reader_initialize(const char *resources);
typedef int (*ReaderEvent)(void *,const char *,size_t);
typedef void (*ReaderRelease)(void *);
char *reader_run(const char *args_json,void *context,ReaderEvent event,ReaderRelease release);
