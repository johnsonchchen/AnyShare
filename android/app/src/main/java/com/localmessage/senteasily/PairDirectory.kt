package com.localmessage.senteasily

import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest

object PairDirectory {
    fun topic(code: String): String {
        val digest = MessageDigest.getInstance("SHA-256").digest("lmse-pair-v1:$code".toByteArray())
        return "lmse" + digest.joinToString("") { "%02x".format(it) }.take(32)
    }

    fun cleanOrigin(url: String): String? {
        val origin = url.trim().trimEnd('/')
        return if (origin.matches(originRegex())) origin else null
    }

    private fun originRegex() = Regex("""https://[a-z0-9]+(?:-[a-z0-9]+)+\.trycloudflare\.com""")

    fun publish(code: String, url: String) {
        if (!code.matches(Regex("""\d{6}"""))) return
        val origin = cleanOrigin(url) ?: return
        val connection = URL("https://ntfy.sh/${topic(code)}").openConnection() as HttpURLConnection
        connection.requestMethod = "POST"
        connection.doOutput = true
        connection.connectTimeout = 4000
        connection.readTimeout = 4000
        connection.setRequestProperty("User-Agent", "lmse")
        connection.outputStream.use { it.write(origin.toByteArray()) }
        connection.inputStream.use { it.readBytes() }
        connection.disconnect()
    }

    fun lookup(code: String): String? {
        if (!code.matches(Regex("""\d{6}"""))) return null
        return try {
            val connection = URL("https://ntfy.sh/${topic(code)}/json?poll=1&since=2m").openConnection() as HttpURLConnection
            connection.connectTimeout = 4000
            connection.readTimeout = 4000
            connection.setRequestProperty("User-Agent", "lmse")
            val text = connection.inputStream.use { it.readBytes() }.toString(Charsets.UTF_8)
            connection.disconnect()
            var found: String? = null
            text.lineSequence().forEach { line ->
                if (line.isBlank()) return@forEach
                val message = try {
                    JSONObject(line).optString("message")
                } catch (_: Exception) {
                    ""
                }
                val origin = cleanOrigin(message)
                if (origin != null) found = "$origin/"
            }
            found
        } catch (_: Exception) {
            null
        }
    }

    fun publishLoop(current: () -> Pair<String, String>) {
        var last = ""
        var lastAt = 0L
        while (true) {
            try {
                val (code, url) = current()
                val key = "$code|$url"
                val now = System.currentTimeMillis()
                if (url.isNotBlank() && (key != last || now - lastAt >= 40_000)) {
                    publish(code, url)
                    last = key
                    lastAt = now
                }
            } catch (_: Exception) {
            }
            Thread.sleep(3000)
        }
    }
}
