package com.example.digitallife;

import android.net.Uri;
import android.os.Bundle;
import android.webkit.WebView;
import androidx.activity.OnBackPressedCallback;
import com.getcapacitor.BridgeActivity;

public class MainActivity extends BridgeActivity {
    private static final String HOME_URL = "https://your-domain.example.com/";

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        getOnBackPressedDispatcher().addCallback(this, new OnBackPressedCallback(true) {
            @Override
            public void handleOnBackPressed() {
                WebView webView = getBridge() != null ? getBridge().getWebView() : null;
                if (webView == null) {
                    finish();
                    return;
                }

                String currentUrl = webView.getUrl();
                if (currentUrl == null || currentUrl.isEmpty()) {
                    finish();
                    return;
                }

                Uri uri = Uri.parse(currentUrl);
                String path = uri.getPath() != null ? uri.getPath() : "/";

                // 1. Subpages inside your-domain.example.com return cleanly to the main app view
                if (path.startsWith("/comment")) {
                    webView.loadUrl(HOME_URL + "?view=moments");
                    return;
                }
                if (path.startsWith("/downloads")) {
                    webView.loadUrl(HOME_URL + "?view=announcements");
                    return;
                }
                if (path.startsWith("/uploads/")) {
                    webView.loadUrl(HOME_URL);
                    return;
                }

                // 2. On main home page: close image lightbox if open, otherwise exit Android app
                if ("/".equals(path) || path.isEmpty()) {
                    webView.evaluateJavascript(
                        "(function(){ return (window.__dlCloseLightbox && window.__dlCloseLightbox()) ? 'closed' : 'exit'; })();",
                        result -> {
                            if (result == null || !result.contains("closed")) {
                                runOnUiThread(() -> finish());
                            }
                        }
                    );
                    return;
                }

                // 3. Any other route: return to home page rather than stale history/login
                webView.loadUrl(HOME_URL);
            }
        });
    }
}
