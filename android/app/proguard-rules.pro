# Keep the JavaScript bridge used by the messenger page.
-keepclassmembers class com.localmessage.senteasily.DownloadBridge {
    @android.webkit.JavascriptInterface <methods>;
}
