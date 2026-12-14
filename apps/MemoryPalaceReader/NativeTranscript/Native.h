#pragma once
#include "../Engine.h"
#include <stdint.h>
#include <stdbool.h>
typedef struct {const uint8_t *title;size_t len;double time;bool user;} NativeTranscriptRow;
int32_t nt_read(const char *home,const char *project,const char *sid,void *ctx,
                bool (*cancelled)(void *),bool (*receive)(void *,const NativeTranscriptRow *,size_t),void (*report)(void *,const uint8_t *,size_t,size_t));

// UTF-8 views remain valid only during the synchronous receive callback.
typedef struct {const uint8_t *p; size_t n;} ScanText;
enum ScanKind { ScanProject=1, ScanSession, ScanIndexed, ScanDone, ScanError, ScanRestored, ScanRetryPath };
typedef struct {uint32_t kind; ScanText path,id,client,title; double time; int64_t count; bool available; ScanText first,last,last_user;} ScanRow;
typedef bool (*ScanReceive)(void *, const ScanRow *, size_t);
char *reader_run_scan(const char *,void *,ScanReceive,ReaderRelease);

// ns_discover joins the directory walker before returning. All text is borrowed.
int ns_discover(const char *,const char *const *,size_t,bool,bool,void *,bool (*)(void *),ScanReceive);
typedef struct {ScanText id,title,body,status; double time; int64_t line; bool user,source;} NativeMemoryItem;
void nt_memory(const char *,const uint8_t *,size_t,void *,bool (*)(void *),bool (*)(void *,const NativeMemoryItem *),void (*)(void *,const uint8_t *,size_t));

// Main-actor owned. Strings are UTF-8 NFC keys; slot values refer to Swift rows.
typedef struct SessionIndexHandle SessionIndexHandle;
SessionIndexHandle *si_new(void);
void si_free(SessionIndexHandle *);
size_t si_put(SessionIndexHandle *,const uint8_t *,size_t,double,bool);
ptrdiff_t si_find(const SessionIndexHandle *,const uint8_t *,size_t);
size_t si_codex(const SessionIndexHandle *);
size_t si_prefix(const SessionIndexHandle *);
void si_order(SessionIndexHandle *,size_t,void *,void (*)(void *,const size_t *,size_t));

// Metadata-only polling. True asks the shared backend to reconcile.
bool ns_snapshot_changed(const char *home, int64_t *epoch);
