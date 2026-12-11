package com.localmessage.senteasily

import android.content.ContentValues
import android.provider.MediaStore
import android.util.Base64
import android.webkit.JavascriptInterface
import android.widget.Toast

class DownloadBridge(private val activity: android.app.Activity) {
    @JavascriptInterface
    fun saveFile(name: String, dataUrl: String) {
        activity.runOnUiThread {
            try {
                writeDownload(name, dataUrl)
                Toast.makeText(activity, activity.getString(R.string.saved, safeName(name)), Toast.LENGTH_SHORT).show()
            } catch (_: Exception) {
                Toast.makeText(activity, R.string.save_failed, Toast.LENGTH_SHORT).show()
            }
        }
    }

    @JavascriptInterface
    fun saveFileQuiet(name: String, dataUrl: String) {
        writeDownload(name, dataUrl)
    }

    @JavascriptInterface
    fun saveIntoFolder(folder: String, name: String, dataUrl: String) {
        writeDownload(name, dataUrl, folderPath(folder))
    }

    @JavascriptInterface
    fun savedFolder(folder: String, count: Int) {
        activity.runOnUiThread {
            Toast.makeText(activity, "已存到下載資料夾 ${safeFolder(folder)}（${count} 張）", Toast.LENGTH_LONG).show()
        }
    }

    @JavascriptInterface
    fun savedCount(count: Int) {
        activity.runOnUiThread {
            Toast.makeText(activity, "已接收 ${count} 張到下載", Toast.LENGTH_SHORT).show()
        }
    }

    private fun writeDownload(name: String, dataUrl: String, relativePath: String? = null) {
        val safe = safeName(name)
        val comma = dataUrl.indexOf(',')
        val payload = if (comma >= 0) dataUrl.substring(comma + 1) else dataUrl
        val bytes = Base64.decode(payload, Base64.DEFAULT)
        val mime = mimeOf(safe, dataUrl)
        val values = ContentValues().apply {
            put(MediaStore.Downloads.DISPLAY_NAME, safe)
            put(MediaStore.Downloads.MIME_TYPE, mime)
            put(MediaStore.Downloads.IS_PENDING, 1)
            if (!relativePath.isNullOrBlank()) put(MediaStore.Downloads.RELATIVE_PATH, relativePath)
        }
        val resolver = activity.contentResolver
        val uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
            ?: throw IllegalStateException("insert")
        resolver.openOutputStream(uri)?.use { stream -> stream.write(bytes) }
            ?: throw IllegalStateException("stream")
        values.clear()
        values.put(MediaStore.Downloads.IS_PENDING, 0)
        resolver.update(uri, values, null, null)
    }

    private fun safeName(name: String): String {
        return name.replace(Regex("""[\\/:*?"<>|]"""), "_").trim().take(80).ifBlank { "download" }
    }

    private fun safeFolder(folder: String): String {
        return folder.replace(Regex("""[\\/:*?"<>|]"""), "_").trim().take(40).ifBlank { "photos" }
    }

    private fun folderPath(folder: String): String {
        return "Download/流暢即時通/${safeFolder(folder)}/"
    }

    private fun mimeOf(name: String, dataUrl: String): String {
        val header = dataUrl.substringBefore(',')
        val fromHeader = header.substringAfter("data:", "").substringBefore(';')
        if (fromHeader.isNotBlank() && fromHeader != header) return fromHeader
        return when {
            name.endsWith(".jpg", true) || name.endsWith(".jpeg", true) -> "image/jpeg"
            name.endsWith(".png", true) -> "image/png"
            name.endsWith(".webp", true) -> "image/webp"
            name.endsWith(".gif", true) -> "image/gif"
            name.endsWith(".pdf", true) -> "application/pdf"
            name.endsWith(".txt", true) -> "text/plain"
            else -> "application/octet-stream"
        }
    }
}
