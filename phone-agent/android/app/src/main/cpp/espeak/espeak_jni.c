#include <stdio.h>
#include <stdlib.h>
// JNI for the owner voice's pronunciation step: text to IPA phonemes, clause
// by clause, the way Piper's espeakbridge does it.
#include <jni.h>
#include <pthread.h>
#include <string.h>
#include <espeak-ng/speak_lib.h>

const char *sangam_TextToPhonemesWithTerminator(const void **textptr, int textmode, int phonememode, int *terminator);

static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static int initialized = 0;

JNIEXPORT jboolean JNICALL
Java_com_sangam_phoneagent_speech_Espeak_nativeInit(JNIEnv *env, jclass cls, jstring dataDir) {
    (void)cls;
    pthread_mutex_lock(&lock);
    if (!initialized) {
        const char *dir = (*env)->GetStringUTFChars(env, dataDir, NULL);
        initialized = espeak_Initialize(AUDIO_OUTPUT_SYNCHRONOUS, 0, dir, 0) > 0;
        (*env)->ReleaseStringUTFChars(env, dataDir, dir);
    }
    pthread_mutex_unlock(&lock);
    return initialized ? JNI_TRUE : JNI_FALSE;
}

// Returns clauses as "phonemes \x1d terminator \x1d endOfSentence" joined by \x1f.
JNIEXPORT jstring JNICALL
Java_com_sangam_phoneagent_speech_Espeak_nativePhonemize(JNIEnv *env, jclass cls, jstring voice, jstring text) {
    (void)cls;
    if (!initialized) return NULL;
    const char *v = (*env)->GetStringUTFChars(env, voice, NULL);
    const char *t = (*env)->GetStringUTFChars(env, text, NULL);
    size_t cap = strlen(t) * 8 + 256, len = 0;
    char *out = malloc(cap);
    out[0] = 0;
    pthread_mutex_lock(&lock);
    if (espeak_SetVoiceByName(v) == EE_OK) {
        const char *p = t;
        while (p != NULL) {
            int term = 0;
            const char *ph = sangam_TextToPhonemesWithTerminator((const void **)&p, espeakCHARS_AUTO, espeakPHONEMES_IPA, &term);
            if (ph == NULL) break;
            char tail[48];
            int eos = (term & 0x00080000) == 0x00080000;
            snprintf(tail, sizeof tail, "\x1d%d\x1d%d\x1f", term & 0x000FFFFF, eos);
            size_t need = len + strlen(ph) + strlen(tail) + 1;
            if (need > cap) { cap = need * 2; out = realloc(out, cap); }
            memcpy(out + len, ph, strlen(ph)); len += strlen(ph);
            memcpy(out + len, tail, strlen(tail)); len += strlen(tail);
            out[len] = 0;
        }
    }
    pthread_mutex_unlock(&lock);
    (*env)->ReleaseStringUTFChars(env, voice, v);
    (*env)->ReleaseStringUTFChars(env, text, t);
    jstring r = (*env)->NewStringUTF(env, out);
    free(out);
    return r;
}
