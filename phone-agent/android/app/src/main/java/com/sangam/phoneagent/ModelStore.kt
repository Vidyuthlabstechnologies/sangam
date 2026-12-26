package com.sangam.phoneagent

import android.content.Context
import com.sangam.phoneagent.core.Lang
import com.sangam.phoneagent.core.PromptFormat
import java.io.File
import java.io.RandomAccessFile
import java.net.HttpURLConnection
import java.net.URL

/**
 * Everything the agent needs, downloaded once from public model hubs (no
 * account, no key) and kept in the app's own storage.
 */
object ModelStore {
    data class Item(val id: String, val title: String, val files: List<Pair<String, Long>>, val baseUrl: String) {
        val totalBytes get() = files.sumOf { it.second }
    }

    private const val ASR_BASE = "https://huggingface.co/nmukthap/vertexvoice-indic/resolve/main"

    fun asr(lang: Lang) = Item(
        id = "asr-${lang.code}",
        title = "${lang.englishName} speech recognition (IndicConformer, 137 MB)",
        files = listOf(
            "model.int8.opt.onnx" to 739_000L, "model.int8.opt.onnx.data" to 136_498_688L, "vocab.txt" to 2_700L,
            "mel_filters.json" to 110_971L, "hanning_window.json" to 8_087L,
        ),
        baseUrl = "$ASR_BASE/${lang.code}",
    )

    enum class Llm(val id: String, val title: String, val file: String, val bytes: Long, val url: String, val format: PromptFormat) {
        GEMMA4_E2B(
            "llm-gemma4-e2b", "Gemma 4 E2B (2.8 GB, better Telugu and Hindi)", "gemma-4-E2B-it-Q4_0.gguf", 2_841_481_184L,
            "https://huggingface.co/ggml-org/gemma-4-E2B-it-GGUF/resolve/main", PromptFormat.GEMMA4,
        ),
        GEMMA3_1B(
            "llm-gemma3-1b", "Gemma 3 1B (0.7 GB, faster, weaker)", "gemma-3-1b-it-Q4_0.gguf", 721_918_496L,
            "https://huggingface.co/unsloth/gemma-3-1b-it-GGUF/resolve/main", PromptFormat.GEMMA3,
        );

        fun item() = Item(id, title, listOf(file to bytes), url)
    }

    fun dir(ctx: Context, item: Item): File = File(ctx.getExternalFilesDir(null) ?: ctx.filesDir, "models/${item.id}").apply { mkdirs() }

    fun llmFile(ctx: Context, llm: Llm) = File(dir(ctx, llm.item()), llm.file)

    fun isReady(ctx: Context, item: Item): Boolean {
        val d = dir(ctx, item)
        return item.files.all { (name, size) -> File(d, name).let { it.exists() && (size < 50_000 || it.length() >= size) } } &&
            File(d, ".complete").exists()
    }

    /** Resumable download. [progress] gets bytes done and total. Throws on failure. */
    fun download(ctx: Context, item: Item, progress: (Long, Long) -> Unit) {
        val d = dir(ctx, item)
        File(d, ".complete").delete()
        var done = 0L
        val total = item.totalBytes
        for ((name, expected) in item.files) {
            val f = File(d, name)
            var have = if (f.exists()) f.length() else 0L
            if (expected >= 50_000 && have == expected) { done += have; progress(done, total); continue }
            if (expected < 50_000) have = 0
            var attempt = 0
            while (true) {
                try {
                    fetch("${item.baseUrl}/$name", f, have) { got -> progress(done + got, total) }
                    break
                } catch (e: Exception) {
                    if (++attempt >= 5) throw e
                    have = f.length()
                    Thread.sleep(2000L * attempt)
                }
            }
            done += f.length()
            progress(done, total)
        }
        File(d, ".complete").writeText("ok")
    }

    private fun fetch(url: String, f: File, from: Long, onBytes: (Long) -> Unit) {
        var u = URL(url)
        var conn: HttpURLConnection
        var redirects = 0
        while (true) {
            conn = u.openConnection() as HttpURLConnection
            conn.instanceFollowRedirects = false
            conn.connectTimeout = 20_000
            conn.readTimeout = 60_000
            conn.setRequestProperty("User-Agent", "sangam-phone-agent/0.1")
            if (from > 0) conn.setRequestProperty("Range", "bytes=$from-")
            val code = conn.responseCode
            if (code in 300..399 && redirects++ < 5) {
                u = URL(u, conn.getHeaderField("Location"))
                conn.disconnect()
                continue
            }
            break
        }
        val code = conn.responseCode
        if (code != 200 && code != 206) error("Download failed ($code) for ${f.name}")
        val append = code == 206
        RandomAccessFile(f, "rw").use { raf ->
            if (append) raf.seek(from) else raf.setLength(0)
            var got = if (append) from else 0L
            conn.inputStream.use { input ->
                val buf = ByteArray(1 shl 16)
                var last = 0L
                while (true) {
                    val n = input.read(buf)
                    if (n < 0) break
                    raf.write(buf, 0, n)
                    got += n
                    if (got - last > 1_000_000) { onBytes(got); last = got }
                }
            }
            onBytes(got)
        }
        conn.disconnect()
    }
}
