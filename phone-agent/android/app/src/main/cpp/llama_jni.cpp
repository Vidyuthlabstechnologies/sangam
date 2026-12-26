// JNI bridge to llama.cpp for the phone agent: load a GGUF model, then
// generate a reply token by token. The KV cache is kept between turns and only
// the part of the prompt that changed is evaluated again, so a follow-up turn
// in the same call does not pay for the system prompt twice.
#include <android/log.h>
#include <jni.h>

#include <chrono>
#include <string>
#include <vector>

#include "llama.h"

#define TAG "phoneagent-llama"
#define LOGI(...) __android_log_print(ANDROID_LOG_INFO, TAG, __VA_ARGS__)
#define LOGE(...) __android_log_print(ANDROID_LOG_ERROR, TAG, __VA_ARGS__)

namespace {

struct Engine {
    llama_model *model = nullptr;
    llama_context *ctx = nullptr;
    const llama_vocab *vocab = nullptr;
    llama_batch_ext *batch = nullptr;
    std::vector<llama_token> cached;  // tokens currently held in the KV cache (sequence 0)
    int n_batch = 512;
};

int64_t now_us() {
    return std::chrono::duration_cast<std::chrono::microseconds>(
               std::chrono::steady_clock::now().time_since_epoch())
        .count();
}

void batch_set(llama_batch_ext *batch, const llama_token *tokens, int n, llama_pos pos0, bool logits_last) {
    llama_batch_ext_clear(batch);
    for (int i = 0; i < n; ++i) {
        const int idx = llama_batch_ext_add_token(batch, 0, tokens[i]);
        const llama_pos pos = pos0 + i;
        llama_batch_ext_set_pos(batch, idx, &pos);
    }
    if (logits_last && n > 0) llama_batch_ext_set_output_logits(batch, n - 1, true);
}

// Length of the longest prefix of s that is complete UTF-8.
size_t utf8_complete(const std::string &s) {
    size_t i = s.size();
    size_t back = 0;
    while (i > 0 && back < 4) {
        unsigned char c = s[i - 1];
        if ((c & 0xC0) != 0x80) {  // lead byte or ASCII
            size_t need = c < 0x80 ? 1 : (c >> 5) == 0x6 ? 2 : (c >> 4) == 0xE ? 3 : (c >> 3) == 0x1E ? 4 : 1;
            return (back + 1 >= need) ? s.size() : i - 1;
        }
        --i;
        ++back;
    }
    return s.size();
}

void log_cb(ggml_log_level level, const char *text, void *) {
    if (level >= GGML_LOG_LEVEL_WARN) __android_log_print(ANDROID_LOG_WARN, TAG, "%s", text);
}

}  // namespace

extern "C" JNIEXPORT jstring JNICALL
Java_com_sangam_phoneagent_llm_LlamaNative_systemInfo(JNIEnv *env, jobject) {
    return env->NewStringUTF(llama_print_system_info());
}

extern "C" JNIEXPORT jlong JNICALL
Java_com_sangam_phoneagent_llm_LlamaNative_load(JNIEnv *env, jobject, jstring jpath, jint n_ctx, jint n_threads) {
    static bool init = false;
    if (!init) {
        llama_log_set(log_cb, nullptr);
        llama_backend_init();
        init = true;
    }
    const char *path = env->GetStringUTFChars(jpath, nullptr);
    llama_model_params mp = llama_model_default_params();
    llama_model *model = llama_model_load_from_file(path, mp);
    env->ReleaseStringUTFChars(jpath, path);
    if (!model) {
        LOGE("model load failed");
        return 0;
    }
    llama_context_params cp = llama_context_default_params();
    cp.n_ctx = n_ctx;
    cp.n_batch = 512;
    cp.n_ubatch = 512;
    cp.n_threads = n_threads;
    cp.n_threads_batch = n_threads;
    llama_context *ctx = llama_init_from_model(model, cp);
    if (!ctx) {
        LOGE("context init failed");
        llama_model_free(model);
        return 0;
    }
    auto *e = new Engine();
    e->model = model;
    e->ctx = ctx;
    e->vocab = llama_model_get_vocab(model);
    e->batch = llama_batch_ext_init(ctx);
    e->n_batch = (int)llama_n_batch(ctx);
    LOGI("loaded, ctx %d, threads %d", n_ctx, n_threads);
    return reinterpret_cast<jlong>(e);
}

extern "C" JNIEXPORT void JNICALL
Java_com_sangam_phoneagent_llm_LlamaNative_free(JNIEnv *, jobject, jlong h) {
    auto *e = reinterpret_cast<Engine *>(h);
    if (!e) return;
    if (e->batch) llama_batch_ext_free(e->batch);
    if (e->ctx) llama_free(e->ctx);
    if (e->model) llama_model_free(e->model);
    delete e;
}

extern "C" JNIEXPORT void JNICALL
Java_com_sangam_phoneagent_llm_LlamaNative_reset(JNIEnv *, jobject, jlong h) {
    auto *e = reinterpret_cast<Engine *>(h);
    if (!e) return;
    llama_memory_clear(llama_get_memory(e->ctx), true);
    e->cached.clear();
}

// Returns [prompt tokens, prompt tokens evaluated (not reused), prompt us,
//          generated tokens, generation us, first token us] or null on error.
// sink.onBytes(byte[]) receives complete UTF-8 text and returns false to stop.
extern "C" JNIEXPORT jlongArray JNICALL
Java_com_sangam_phoneagent_llm_LlamaNative_generate(JNIEnv *env, jobject, jlong h, jstring jprompt,
                                                    jint max_tokens, jfloat temperature, jobject sink) {
    auto *e = reinterpret_cast<Engine *>(h);
    if (!e) return nullptr;
    jclass sinkCls = env->GetObjectClass(sink);
    jmethodID onBytes = env->GetMethodID(sinkCls, "onBytes", "([B)Z");

    const char *cprompt = env->GetStringUTFChars(jprompt, nullptr);
    std::string prompt(cprompt);
    env->ReleaseStringUTFChars(jprompt, cprompt);

    const int64_t t_start = now_us();
    int n = -llama_tokenize(e->vocab, prompt.c_str(), (int)prompt.size(), nullptr, 0, true, true);
    std::vector<llama_token> tokens(n);
    if (llama_tokenize(e->vocab, prompt.c_str(), (int)prompt.size(), tokens.data(), n, true, true) < 0) {
        LOGE("tokenize failed");
        return nullptr;
    }
    const int n_ctx = (int)llama_n_ctx(e->ctx);
    if ((int)tokens.size() + max_tokens > n_ctx) {
        LOGE("prompt too long: %d tokens", (int)tokens.size());
        return nullptr;
    }

    // Reuse the cached prefix; always re-evaluate at least the last token for fresh logits.
    size_t keep = 0;
    while (keep < e->cached.size() && keep < tokens.size() && e->cached[keep] == tokens[keep]) ++keep;
    if (keep == tokens.size()) --keep;
    llama_memory_t mem = llama_get_memory(e->ctx);
    llama_memory_seq_rm(mem, 0, (llama_pos)keep, -1);
    e->cached.resize(keep);

    for (size_t i = keep; i < tokens.size(); i += e->n_batch) {
        const int count = (int)std::min(tokens.size() - i, (size_t)e->n_batch);
        batch_set(e->batch, tokens.data() + i, count, (llama_pos)i, i + count == tokens.size());
        if (llama_process(e->ctx, LLAMA_PROCESS_TYPE_DECODE, e->batch) != 0) {
            LOGE("prompt decode failed");
            llama_memory_seq_rm(mem, 0, (llama_pos)keep, -1);
            return nullptr;
        }
        e->cached.insert(e->cached.end(), tokens.begin() + i, tokens.begin() + i + count);
    }
    const int64_t t_prompt = now_us();

    llama_sampler_chain_params sp = llama_sampler_chain_default_params();
    llama_sampler *smpl = llama_sampler_chain_init(sp);
    if (temperature <= 0.0f) {
        llama_sampler_chain_add(smpl, llama_sampler_init_greedy());
    } else {
        llama_sampler_chain_add(smpl, llama_sampler_init_top_k(40));
        llama_sampler_chain_add(smpl, llama_sampler_init_top_p(0.9f, 1));
        llama_sampler_chain_add(smpl, llama_sampler_init_temp(temperature));
        llama_sampler_chain_add(smpl, llama_sampler_init_dist((uint32_t)t_start));
    }

    std::string pending;
    int generated = 0;
    int64_t t_first = 0;
    llama_pos pos = (llama_pos)e->cached.size();
    bool stop = false;
    while (generated < max_tokens && !stop) {
        llama_token tok = llama_sampler_sample(smpl, e->ctx, -1);
        if (llama_vocab_is_eog(e->vocab, tok)) break;
        if (generated == 0) t_first = now_us();
        generated++;
        char buf[256];
        int len = llama_token_to_piece(e->vocab, tok, buf, sizeof(buf), 0, false);
        if (len > 0) pending.append(buf, len);
        size_t ok = utf8_complete(pending);
        if (ok > 0) {
            jbyteArray arr = env->NewByteArray((jsize)ok);
            env->SetByteArrayRegion(arr, 0, (jsize)ok, reinterpret_cast<const jbyte *>(pending.data()));
            if (!env->CallBooleanMethod(sink, onBytes, arr)) stop = true;
            env->DeleteLocalRef(arr);
            pending.erase(0, ok);
        }
        if (pos + 1 >= n_ctx) break;
        batch_set(e->batch, &tok, 1, pos, true);
        if (llama_process(e->ctx, LLAMA_PROCESS_TYPE_DECODE, e->batch) != 0) break;
        e->cached.push_back(tok);
        pos++;
    }
    llama_sampler_free(smpl);
    const int64_t t_end = now_us();

    jlong stats[6] = {(jlong)tokens.size(), (jlong)(tokens.size() - keep), t_prompt - t_start, generated,
                      t_end - t_prompt, t_first ? t_first - t_start : 0};
    jlongArray out = env->NewLongArray(6);
    env->SetLongArrayRegion(out, 0, 6, stats);
    return out;
}
