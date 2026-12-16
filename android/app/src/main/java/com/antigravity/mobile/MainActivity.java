package com.antigravity.mobile;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.DownloadManager;
import android.content.ActivityNotFoundException;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.ContentResolver;
import android.content.ContentUris;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.content.res.AssetFileDescriptor;
import android.content.res.Configuration;
import android.database.Cursor;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Insets;
import android.graphics.Matrix;
import android.graphics.Rect;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.media.ExifInterface;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.os.VibrationEffect;
import android.os.Vibrator;
import android.os.VibratorManager;
import android.provider.MediaStore;
import android.provider.Settings;
import android.util.Size;
import android.util.TypedValue;
import android.view.ActionMode;
import android.view.Display;
import android.view.Gravity;
import android.view.Menu;
import android.view.MenuItem;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.view.WindowInsets;
import android.view.WindowInsetsAnimation;
import android.view.WindowInsetsController;
import android.view.WindowManager;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.MimeTypeMap;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import java.util.regex.Pattern;

public class MainActivity extends Activity {

    private static final String PREFS_NAME = "antigravity_mobile_prefs";
    private static final String KEY_CONFIG_JSON = "config_json";
    private static final String KEY_LAST_APK_UPDATE_SIG = "last_apk_update_sig";
    private static final String KEY_PREFERRED_REFRESH_HZ = "preferred_refresh_hz";
    private static final String VIRTUAL_APP_SCHEME = "http";
    private static final String VIRTUAL_APP_HOST = "appassets.local";
    private static final String VIRTUAL_APP_ORIGIN = VIRTUAL_APP_SCHEME + "://" + VIRTUAL_APP_HOST;
    private static final String LOCAL_ENTRY_URL = VIRTUAL_APP_ORIGIN + "/www/index.html";
    private static final String MEDIA_THUMB_PATH = "/media-thumb";
    private static final String MEDIA_FULL_PATH = "/media-full";
    private static final String OFFICIAL_WEB_URL = "https://antigravity.google";
    private static final String APP_VERSION_NAME = "1.9.24";
    private static final int FILE_CHOOSER_REQUEST_CODE = 1001;
    private static final int QR_SCAN_REQUEST_CODE = 1002;
    private static final int SAVE_FILE_REQUEST_CODE = 1003;
    private static final int CAMERA_PERMISSION_REQUEST_CODE = 2001;
    private static final int MEDIA_PERMISSION_REQUEST_CODE = 2002;
    private static final int REQ_UNKNOWN_APP_SOURCES = 4207;

    private static final long MAX_APK_UPDATE_BYTES = 50L * 1024L * 1024L;
    private static final int MAX_APK_UPDATE_REDIRECTS = 3;
    private static final String DEFAULT_UPDATE_APK_NAME = "Antigravity-Mobile-Update.apk";
    private static final Pattern SAFE_UPDATE_APK_NAME = Pattern.compile("^[A-Za-z0-9._-]+\\.apk$");

    private static final long NATIVE_UPLOAD_CHUNK_THRESHOLD_BYTES = 512L * 1024L;
    private static final int NATIVE_UPLOAD_CHUNK_SIZE_BYTES = 256 * 1024;
    private static final int NATIVE_UPLOAD_MAX_CHUNK_SIZE_BYTES = 2 * 1024 * 1024;
    private static final int NATIVE_UPLOAD_MAX_CHUNKS = 512;
    private static final int NATIVE_UPLOAD_STREAM_BUFFER_BYTES = 16 * 1024;
    private static final long NATIVE_UPLOAD_COMPRESS_THRESHOLD_BYTES = 350L * 1024L;
    private static final int NATIVE_UPLOAD_DEFAULT_MAX_EDGE = 2048;
    private static final int NATIVE_UPLOAD_DEFAULT_QUALITY = 85;
    private static final long NATIVE_UPLOAD_PROGRESS_INTERVAL_MS = 150L;
    private static final String NATIVE_UPLOAD_CANCELLED_ERROR = "__CANCELLED__";

    private final ConcurrentHashMap<String, MediaUploadWorker> activeMediaUploads = new ConcurrentHashMap<>();
    private final Object imageCompressLock = new Object();
    private final ExecutorService uploadExecutor = Executors.newFixedThreadPool(2, r -> {
        Thread t = new Thread(r, "AgyUploadMedia");
        t.setDaemon(true);
        return t;
    });

    private volatile String pendingSaveUrl = null;
    private volatile String pendingSaveFilename = null;

    private final ExecutorService updateExecutor = Executors.newSingleThreadExecutor(r -> {
        Thread t = new Thread(r, "AgyApkUpdate");
        t.setDaemon(true);
        return t;
    });
    private final Object updateStateLock = new Object();
    private volatile boolean updateCancelRequested = false;
    private volatile boolean updateInFlight = false;
    private volatile String pendingInstallApkName = null;
    private volatile HttpURLConnection activeUpdateConn = null;

    private static final int COLOR_LIGHT_BG = 0xFFFFFFFF;
    private static final int COLOR_DARK_BG = 0xFF131314;

    private final Handler mainHandler = new Handler(Looper.getMainLooper());

    private FrameLayout rootLayout;
    private WebView webView;
    private WebView officialWebView;
    private TextView backToLocalPill;

    private ValueCallback<Uri[]> filePathCallback;

    private volatile String pendingPairUri = null;
    private volatile boolean inOfficialWebMode = false;
    private volatile boolean localOriginActive = false;
    private volatile boolean localPageLoaded = false;
    private boolean currentIsDark = false;
    private boolean themeSetByWeb = false;
    private Integer currentCustomBgColor = null;
    private boolean webViewTimersPaused = false;
    private boolean activityStopped = false;
    private final Runnable deferredResumeNotify = () -> {
        if (!inOfficialWebMode && webView != null && localPageLoaded && !isFinishing() && !isDestroyed()) {
            webView.evaluateJavascript("window.__onAndroidResume && window.__onAndroidResume()", null);
        }
    };

    private static final int MEDIA_THUMB_CACHE_MAX_BYTES = 4 * 1024 * 1024;
    private final MediaThumbCache mediaThumbCache = new MediaThumbCache(MEDIA_THUMB_CACHE_MAX_BYTES);
    private Vibrator cachedVibrator = null;
    private boolean vibratorResolved = false;
    private volatile String apkUpdateSig = APP_VERSION_NAME;
    private volatile boolean windowBgCleared = false;
    private final Object pairedOriginsLock = new Object();
    private String cachedPairedConfigRaw = null;
    private Set<String> cachedPairedOrigins = Collections.emptySet();
    private final ExecutorService hapticExecutor = Executors.newSingleThreadExecutor(r -> {
        Thread t = new Thread(r, "AgyHaptic");
        t.setDaemon(true);
        return t;
    });

    private static final class MediaThumbCache {
        private final int maxBytes;
        private int currentBytes = 0;
        private final LinkedHashMap<Long, byte[]> map = new LinkedHashMap<>(64, 0.75f, true);

        MediaThumbCache(int maxBytes) {
            this.maxBytes = maxBytes;
        }

        synchronized byte[] get(long key) {
            return map.get(key);
        }

        synchronized void put(long key, byte[] value) {
            if (value == null || value.length == 0 || value.length > maxBytes / 4) {
                return;
            }
            byte[] prev = map.put(key, value);
            if (prev != null) {
                currentBytes -= prev.length;
            }
            currentBytes += value.length;
            Iterator<Map.Entry<Long, byte[]>> it = map.entrySet().iterator();
            while (currentBytes > maxBytes && it.hasNext()) {
                Map.Entry<Long, byte[]> oldest = it.next();
                byte[] v = oldest.getValue();
                if (v != null) {
                    currentBytes -= v.length;
                }
                it.remove();
            }
        }

        synchronized void evictAll() {
            map.clear();
            currentBytes = 0;
        }
    }

    private int lastTopPx = 0;
    private int lastNavBottomPx = 0;
    private int lastImeBottomPx = 0;

    private int lastSentTopCss = -1;
    private int lastSentBottomCss = -1;
    private int lastSentImeCss = -1;

    @SuppressLint({"SetJavaScriptEnabled", "ClickableViewAccessibility"})
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        currentIsDark = isSystemNightMode();
        apkUpdateSig = resolveApkUpdateSignature();
        setupEdgeToEdgeWindow();

        rootLayout = new FrameLayout(this);
        rootLayout.setLayoutParams(new ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT));
        rootLayout.setBackgroundColor(currentIsDark ? COLOR_DARK_BG : COLOR_LIGHT_BG);

        webView = new SafeAreaWebView(this);
        webView.setLayoutParams(new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT));
        webView.setBackgroundColor(currentIsDark ? COLOR_DARK_BG : COLOR_LIGHT_BG);
        webView.setOverScrollMode(View.OVER_SCROLL_NEVER);
        webView.setVerticalScrollBarEnabled(false);
        webView.setHorizontalScrollBarEnabled(false);

        configureLocalWebView(webView);
        maybeClearStaleWebCacheOnApkUpdate(webView);
        rootLayout.addView(webView);

        backToLocalPill = buildBackToLocalPill();
        rootLayout.addView(backToLocalPill);

        setContentView(rootLayout);

        applySystemBarTheme(currentIsDark);
        setupWindowInsets();

        handlePairIntent(getIntent());
        localOriginActive = true;
        webView.loadUrl(LOCAL_ENTRY_URL);
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handlePairIntent(intent);
    }

    @Override
    protected void onStart() {
        super.onStart();
        if (webViewTimersPaused) {
            webViewTimersPaused = false;
            if (webView != null) {
                webView.resumeTimers();
            }
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (webViewTimersPaused && webView != null) {
            webViewTimersPaused = false;
            webView.resumeTimers();
        }
        boolean returningFromStop = activityStopped;
        activityStopped = false;
        if (inOfficialWebMode) {
            if (officialWebView != null) {
                officialWebView.onResume();
            }
        } else if (webView != null) {
            webView.onResume();
            if (localPageLoaded && returningFromStop) {
                mainHandler.removeCallbacks(deferredResumeNotify);
                mainHandler.postDelayed(deferredResumeNotify, 120L);
            }
        }
        if (rootLayout != null) {
            rootLayout.requestApplyInsets();
        }
        applyPreferredRefreshRate(getWindow(), getSavedPreferredRefreshHz());
    }

    @Override
    protected void onPause() {
        mainHandler.removeCallbacks(deferredResumeNotify);
        if (webView != null) {
            webView.onPause();
        }
        if (officialWebView != null) {
            officialWebView.onPause();
        }
        super.onPause();
    }

    @Override
    protected void onStop() {
        mainHandler.removeCallbacks(deferredResumeNotify);
        activityStopped = true;
        if (!isChangingConfigurations() && webView != null && !webViewTimersPaused) {
            webView.pauseTimers();
            webViewTimersPaused = true;
        }
        super.onStop();
    }

    @Override
    public void onConfigurationChanged(Configuration newConfig) {
        super.onConfigurationChanged(newConfig);
        if (!themeSetByWeb) {
            boolean night = (newConfig.uiMode & Configuration.UI_MODE_NIGHT_MASK)
                    == Configuration.UI_MODE_NIGHT_YES;
            applySystemBarTheme(night);
        }
        if (rootLayout != null) {
            rootLayout.requestApplyInsets();
        }
        applyPreferredRefreshRate(getWindow(), getSavedPreferredRefreshHz());
    }

    @Override
    public void onTrimMemory(int level) {
        super.onTrimMemory(level);
        if (level >= TRIM_MEMORY_UI_HIDDEN) {
            mediaThumbCache.evictAll();
        }
    }

    @Override
    public void onLowMemory() {
        super.onLowMemory();
        mediaThumbCache.evictAll();
    }

    @Override
    protected void onDestroy() {
        mainHandler.removeCallbacks(deferredResumeNotify);
        if (webViewTimersPaused && webView != null) {
            webView.resumeTimers();
            webViewTimersPaused = false;
        }
        updateCancelRequested = true;
        disconnectActiveUpdateConnAsync();
        cancelAllNativeUploads();
        updateExecutor.shutdownNow();
        uploadExecutor.shutdownNow();
        hapticExecutor.shutdownNow();
        mediaThumbCache.evictAll();
        if (filePathCallback != null) {
            filePathCallback.onReceiveValue(null);
            filePathCallback = null;
        }
        if (officialWebView != null) {
            officialWebView.stopLoading();
            officialWebView.setWebChromeClient(null);
            officialWebView.setWebViewClient(new WebViewClient());
            if (rootLayout != null) {
                rootLayout.removeView(officialWebView);
            }
            officialWebView.destroy();
            officialWebView = null;
        }
        if (webView != null) {
            webView.stopLoading();
            webView.removeJavascriptInterface("AndroidBridge");
            webView.setWebChromeClient(null);
            webView.setWebViewClient(new WebViewClient());
            if (rootLayout != null) {
                rootLayout.removeView(webView);
            }
            webView.destroy();
            webView = null;
        }
        super.onDestroy();
    }

    private boolean isSystemNightMode() {
        return (getResources().getConfiguration().uiMode & Configuration.UI_MODE_NIGHT_MASK)
                == Configuration.UI_MODE_NIGHT_YES;
    }

    @SuppressWarnings("deprecation")
    private void setupEdgeToEdgeWindow() {
        Window window = getWindow();
        window.addFlags(WindowManager.LayoutParams.FLAG_DRAWS_SYSTEM_BAR_BACKGROUNDS);
        window.clearFlags(WindowManager.LayoutParams.FLAG_TRANSLUCENT_STATUS
                | WindowManager.LayoutParams.FLAG_TRANSLUCENT_NAVIGATION);
        window.setStatusBarColor(Color.TRANSPARENT);
        window.setNavigationBarColor(Color.TRANSPARENT);

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            WindowManager.LayoutParams lp = window.getAttributes();
            lp.layoutInDisplayCutoutMode =
                    WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES;
            window.setAttributes(lp);
        }

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            window.setStatusBarContrastEnforced(false);
            window.setNavigationBarContrastEnforced(false);
        }

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            window.setDecorFitsSystemWindows(false);
        } else {
            View decor = window.getDecorView();
            decor.setSystemUiVisibility(
                    View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                            | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                            | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION);
        }
        applyPreferredRefreshRate(window, getSavedPreferredRefreshHz());
    }

    private int getSavedPreferredRefreshHz() {
        try {
            SharedPreferences prefs = getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE);
            int saved = prefs.getInt(KEY_PREFERRED_REFRESH_HZ, 0);
            return saved <= 0 ? 0 : Math.min(saved, 360);
        } catch (Throwable ignored) {
            return 0;
        }
    }

    private void savePreferredRefreshHz(int targetHz) {
        int normalized = targetHz <= 0 ? 0 : Math.min(targetHz, 360);
        try {
            SharedPreferences prefs = getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE);
            prefs.edit().putInt(KEY_PREFERRED_REFRESH_HZ, normalized).apply();
        } catch (Throwable ignored) {
        }
    }

    @SuppressWarnings("deprecation")
    private Display resolveActiveDisplay() {
        Display display = null;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            try {
                display = getDisplay();
            } catch (Throwable ignored) {
                display = null;
            }
        }
        if (display == null) {
            WindowManager wm = getWindowManager();
            if (wm != null) {
                display = wm.getDefaultDisplay();
            }
        }
        return display;
    }

    @SuppressWarnings("deprecation")
    private void applyPreferredRefreshRate(Window window, int targetHz) {
        if (window == null) {
            return;
        }
        int normalized = targetHz <= 0 ? 0 : Math.min(targetHz, 360);
        try {
            WindowManager.LayoutParams lp = window.getAttributes();
            if (lp == null) {
                return;
            }
            if (normalized == 0) {
                if (lp.preferredDisplayModeId != 0 || lp.preferredRefreshRate != 0f) {
                    lp.preferredDisplayModeId = 0;
                    lp.preferredRefreshRate = 0f;
                    window.setAttributes(lp);
                }
                return;
            }

            Display display = resolveActiveDisplay();
            if (display == null) {
                lp.preferredDisplayModeId = 0;
                lp.preferredRefreshRate = (float) normalized;
                window.setAttributes(lp);
                return;
            }
            Display.Mode cur = display.getMode();
            Display.Mode[] modes = display.getSupportedModes();
            if (cur == null || modes == null || modes.length == 0) {
                lp.preferredDisplayModeId = 0;
                lp.preferredRefreshRate = (float) normalized;
                window.setAttributes(lp);
                return;
            }

            Display.Mode best = null;
            float bestDiff = Float.MAX_VALUE;
            for (Display.Mode m : modes) {
                if (m == null
                        || m.getPhysicalWidth() != cur.getPhysicalWidth()
                        || m.getPhysicalHeight() != cur.getPhysicalHeight()) {
                    continue;
                }
                float rate = m.getRefreshRate();
                float diff = Math.abs(rate - normalized);
                if (best == null
                        || diff < bestDiff - 0.1f
                        || (Math.abs(diff - bestDiff) <= 0.1f && rate > best.getRefreshRate())) {
                    best = m;
                    bestDiff = diff;
                }
            }

            if (best != null) {
                if (lp.preferredDisplayModeId != best.getModeId()
                        || Math.abs(lp.preferredRefreshRate - best.getRefreshRate()) > 0.1f) {
                    lp.preferredDisplayModeId = best.getModeId();
                    lp.preferredRefreshRate = best.getRefreshRate();
                    window.setAttributes(lp);
                }
            } else {
                lp.preferredDisplayModeId = 0;
                lp.preferredRefreshRate = (float) normalized;
                window.setAttributes(lp);
            }
        } catch (Throwable ignored) {
            // Keep system default display mode on OEMs that restrict mode switching.
        }
    }

    private String getDisplayRefreshInfoJson() {
        int maxHz = 60;
        int currentHz = 60;
        int preferredHz = getSavedPreferredRefreshHz();
        List<Integer> supportedList = new ArrayList<>();
        try {
            Display display = resolveActiveDisplay();
            if (display != null) {
                Display.Mode cur = display.getMode();
                if (cur != null && cur.getRefreshRate() > 0f) {
                    currentHz = Math.max(1, Math.round(cur.getRefreshRate()));
                    maxHz = currentHz;
                } else if (display.getRefreshRate() > 0f) {
                    currentHz = Math.max(1, Math.round(display.getRefreshRate()));
                    maxHz = currentHz;
                }

                Display.Mode[] modes = display.getSupportedModes();
                Set<Integer> uniqueHz = new HashSet<>();
                if (cur != null && modes != null && modes.length > 0) {
                    for (Display.Mode m : modes) {
                        if (m == null
                                || m.getPhysicalWidth() != cur.getPhysicalWidth()
                                || m.getPhysicalHeight() != cur.getPhysicalHeight()) {
                            continue;
                        }
                        int hz = Math.round(m.getRefreshRate());
                        if (hz >= 24) {
                            uniqueHz.add(hz);
                            if (hz > maxHz) {
                                maxHz = hz;
                            }
                        }
                    }
                }
                if (uniqueHz.isEmpty()) {
                    uniqueHz.add(currentHz);
                }
                supportedList.addAll(uniqueHz);
                Collections.sort(supportedList, Collections.reverseOrder());
            }
        } catch (Throwable ignored) {
            // Fallback to safe 60Hz defaults.
        }
        if (supportedList.isEmpty()) {
            supportedList.add(currentHz);
        }

        try {
            JSONObject obj = new JSONObject();
            obj.put("maxHz", maxHz);
            obj.put("currentHz", currentHz);
            obj.put("preferredHz", preferredHz);
            JSONArray arr = new JSONArray();
            for (Integer hz : supportedList) {
                arr.put(hz.intValue());
            }
            obj.put("supportedHz", arr);
            return obj.toString();
        } catch (Throwable ignored) {
            return "{\"maxHz\":60,\"currentHz\":60,\"preferredHz\":0,\"supportedHz\":[60]}";
        }
    }

    private String resolveApkUpdateSignature() {
        try {
            PackageInfo pi = getPackageManager().getPackageInfo(getPackageName(), 0);
            if (pi != null) {
                return APP_VERSION_NAME + "-" + pi.lastUpdateTime;
            }
        } catch (Throwable ignored) {
        }
        return APP_VERSION_NAME;
    }

    private void maybeClearStaleWebCacheOnApkUpdate(WebView wv) {
        if (wv == null) {
            return;
        }
        try {
            SharedPreferences prefs = getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE);
            String prev = prefs.getString(KEY_LAST_APK_UPDATE_SIG, "");
            if (!apkUpdateSig.equals(prev)) {
                wv.clearCache(true);
                prefs.edit().putString(KEY_LAST_APK_UPDATE_SIG, apkUpdateSig).apply();
            }
        } catch (Throwable ignored) {
        }
    }

    private void clearSplashWindowBackgroundOnce() {
        if (windowBgCleared) {
            return;
        }
        windowBgCleared = true;
        try {
            Window window = getWindow();
            if (window != null) {
                window.setBackgroundDrawable(null);
            }
        } catch (Throwable ignored) {
        }
    }

    @SuppressWarnings("deprecation")
    private void applySystemBarTheme(boolean isDark) {
        applySystemBarTheme(isDark, null);
    }

    @SuppressWarnings("deprecation")
    private void applySystemBarTheme(boolean isDark, Integer customBgColor) {
        currentIsDark = isDark;
        if (customBgColor != null) {
            currentCustomBgColor = customBgColor;
        } else {
            currentCustomBgColor = null;
        }
        int bgColor = (customBgColor != null) ? customBgColor : (isDark ? COLOR_DARK_BG : COLOR_LIGHT_BG);

        if (rootLayout != null) {
            rootLayout.setBackgroundColor(bgColor);
        }
        if (webView != null) {
            webView.setBackgroundColor(bgColor);
        }
        if (officialWebView != null) {
            officialWebView.setBackgroundColor(bgColor);
        }
        styleBackToLocalPill(isDark);

        Window window = getWindow();
        if (window == null) {
            return;
        }

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            WindowInsetsController controller = window.getInsetsController();
            if (controller != null) {
                int lightMask = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS
                        | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
                controller.setSystemBarsAppearance(isDark ? 0 : lightMask, lightMask);
            } else {
                View decor = window.getDecorView();
                if (decor != null) {
                    decor.post(() -> {
                        WindowInsetsController c = window.getInsetsController();
                        if (c != null) {
                            int lightMask = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS
                                    | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
                            c.setSystemBarsAppearance(currentIsDark ? 0 : lightMask, lightMask);
                        }
                    });
                }
            }
        } else {
            View decor = window.getDecorView();
            int flags = View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                    | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                    | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION;
            if (!isDark) {
                flags |= View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR;
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    flags |= View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR;
                }
            }
            decor.setSystemUiVisibility(flags);
        }
    }

    @SuppressWarnings("deprecation")
    private void setupWindowInsets() {
        rootLayout.setOnApplyWindowInsetsListener((v, insets) -> {
            updateInsetsFromWindowInsets(insets);
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                return WindowInsets.CONSUMED;
            }
            return insets.consumeSystemWindowInsets();
        });

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            setupInsetsAnimationApi30();
        }

        rootLayout.requestApplyInsets();
    }

    private void setupInsetsAnimationApi30() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) {
            return;
        }
        rootLayout.setWindowInsetsAnimationCallback(new InsetsAnimationCallback(this));
    }

    private static final class InsetsAnimationCallback extends WindowInsetsAnimation.Callback {
        private final MainActivity activity;

        InsetsAnimationCallback(MainActivity activity) {
            super(WindowInsetsAnimation.Callback.DISPATCH_MODE_STOP);
            this.activity = activity;
        }

        @Override
        public WindowInsets onProgress(
                WindowInsets insets,
                List<WindowInsetsAnimation> runningAnimations) {
            // Avoid per-frame WebView evaluateJavascript / :root CSS layout storms at 120-185Hz.
            // Target insets are already applied once via OnApplyWindowInsetsListener, and onEnd()
            // reconciles the final root insets cleanly if an OEM ROM defers reporting them.
            return insets;
        }

        @Override
        public void onEnd(WindowInsetsAnimation animation) {
            activity.syncInsetsFromRoot();
        }
    }

    private void syncInsetsFromRoot() {
        if (rootLayout == null) {
            return;
        }
        WindowInsets rootInsets = rootLayout.getRootWindowInsets();
        if (rootInsets != null) {
            updateInsetsFromWindowInsets(rootInsets);
        }
    }

    @SuppressWarnings("deprecation")
    private void updateInsetsFromWindowInsets(WindowInsets insets) {
        if (insets == null) {
            return;
        }
        int topPx;
        int navBottomPx;
        int imeBottomPx;

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            Insets topInsets = insets.getInsets(
                    WindowInsets.Type.statusBars() | WindowInsets.Type.displayCutout());
            Insets navInsets = insets.getInsets(WindowInsets.Type.navigationBars());
            Insets imeInsets = insets.getInsets(WindowInsets.Type.ime());

            topPx = topInsets.top;
            navBottomPx = navInsets.bottom;
            imeBottomPx = insets.isVisible(WindowInsets.Type.ime()) ? imeInsets.bottom : 0;
        } else {
            topPx = insets.getSystemWindowInsetTop();
            int totalBottom = insets.getSystemWindowInsetBottom();
            int stableBottom = insets.getStableInsetBottom();
            navBottomPx = stableBottom;
            imeBottomPx = totalBottom > stableBottom + dpToPx(80) ? totalBottom : 0;
        }

        lastTopPx = Math.max(0, topPx);
        lastNavBottomPx = Math.max(0, navBottomPx);
        lastImeBottomPx = Math.max(0, imeBottomPx);

        updatePillPositionForInsets();
        applyWebViewInsetsOrPadding(false);
    }

    private void applyWebViewInsetsOrPadding(boolean forceInject) {
        if (inOfficialWebMode) {
            if (officialWebView != null) {
                int bottomPad = Math.max(lastNavBottomPx, lastImeBottomPx);
                if (officialWebView.getPaddingTop() != lastTopPx
                        || officialWebView.getPaddingBottom() != bottomPad) {
                    officialWebView.setPadding(0, lastTopPx, 0, bottomPad);
                }
            }
            return;
        }
        if (webView == null) {
            return;
        }

        if (webView.getPaddingTop() != 0 || webView.getPaddingBottom() != 0) {
            webView.setPadding(0, 0, 0, 0);
        }

        float density = getResources().getDisplayMetrics().density;
        if (density <= 0f) {
            density = 1f;
        }

        int topCss = Math.round(lastTopPx / density);
        int bottomCss = Math.round(lastNavBottomPx / density);
        int imeCss = lastImeBottomPx > 0 ? Math.round(lastImeBottomPx / density) : 0;

        if (!forceInject
                && topCss == lastSentTopCss
                && bottomCss == lastSentBottomCss
                && imeCss == lastSentImeCss) {
            return;
        }

        lastSentTopCss = topCss;
        lastSentBottomCss = bottomCss;
        lastSentImeCss = imeCss;

        if (localPageLoaded) {
            injectInsetsToWeb(topCss, bottomCss, imeCss);
        }
    }

    private void injectInsetsToWeb(int topCss, int bottomCss, int imeCss) {
        if (webView == null || inOfficialWebMode) {
            return;
        }
        String js = "if (typeof window.__setAndroidInsets === 'function') {"
                + "window.__setAndroidInsets(" + topCss + "," + bottomCss + "," + imeCss + ");"
                + "}";
        webView.evaluateJavascript(js, null);
    }

    @SuppressLint({"SetJavaScriptEnabled", "JavascriptInterface"})
    @SuppressWarnings("deprecation")
    private void configureLocalWebView(WebView wv) {
        WebSettings settings = wv.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setDatabaseEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(true);
        settings.setAllowFileAccessFromFileURLs(false);
        settings.setAllowUniversalAccessFromFileURLs(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setJavaScriptCanOpenWindowsAutomatically(true);
        settings.setSupportMultipleWindows(false);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setLoadWithOverviewMode(true);
        settings.setUseWideViewPort(true);
        settings.setSupportZoom(false);
        settings.setBuiltInZoomControls(false);
        settings.setDisplayZoomControls(false);
        settings.setTextZoom(100);
        settings.setCacheMode(WebSettings.LOAD_DEFAULT);
        settings.setNeedInitialFocus(false);
        settings.setOffscreenPreRaster(false);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            wv.setRendererPriorityPolicy(WebView.RENDERER_PRIORITY_IMPORTANT, true);
        }

        CookieManager cookieManager = CookieManager.getInstance();
        cookieManager.setAcceptCookie(true);
        cookieManager.setAcceptThirdPartyCookies(wv, false);

        wv.addJavascriptInterface(new AndroidBridge(this), "AndroidBridge");

        wv.setDownloadListener((url, userAgent, contentDisposition, mimetype, contentLength) -> {
            if (!isBridgeCallAllowed() || !isPairedHostOrigin(url)) {
                return;
            }
            String guessed = URLUtil.guessFileName(url, contentDisposition, mimetype);
            enqueueDownload(url, guessed);
        });

        wv.setWebViewClient(new MainWebViewClient(this));
        wv.setWebChromeClient(new MainWebChromeClient(this));
    }

    @SuppressLint("SetJavaScriptEnabled")
    @SuppressWarnings("deprecation")
    private WebView ensureOfficialWebView() {
        if (officialWebView != null) {
            return officialWebView;
        }
        WebView wv = new WebView(this);
        wv.setLayoutParams(new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT));
        wv.setBackgroundColor(currentIsDark ? COLOR_DARK_BG : COLOR_LIGHT_BG);
        wv.setOverScrollMode(View.OVER_SCROLL_NEVER);
        wv.setVerticalScrollBarEnabled(false);
        wv.setHorizontalScrollBarEnabled(false);
        wv.setVisibility(View.GONE);

        WebSettings settings = wv.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setDatabaseEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setAllowFileAccessFromFileURLs(false);
        settings.setAllowUniversalAccessFromFileURLs(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setJavaScriptCanOpenWindowsAutomatically(true);
        settings.setSupportMultipleWindows(false);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setLoadWithOverviewMode(true);
        settings.setUseWideViewPort(true);
        settings.setBuiltInZoomControls(false);
        settings.setDisplayZoomControls(false);
        settings.setTextZoom(100);
        settings.setCacheMode(WebSettings.LOAD_DEFAULT);
        settings.setNeedInitialFocus(false);
        settings.setOffscreenPreRaster(false);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            wv.setRendererPriorityPolicy(WebView.RENDERER_PRIORITY_IMPORTANT, true);
        }

        String ua = settings.getUserAgentString();
        if (ua != null) {
            ua = ua.replace("; wv)", ")")
                    .replace(" wv)", ")")
                    .replaceAll("Version/\\d+\\.\\d+\\s*", "");
            settings.setUserAgentString(ua);
        }

        CookieManager cookieManager = CookieManager.getInstance();
        cookieManager.setAcceptCookie(true);
        cookieManager.setAcceptThirdPartyCookies(wv, true);

        // SECURITY: NEVER attach AndroidBridge to officialWebView.
        wv.setDownloadListener((url, userAgent, contentDisposition, mimetype, contentLength) -> {
            if (url == null || !url.toLowerCase().startsWith("https://")) {
                return;
            }
            String guessed = URLUtil.guessFileName(url, contentDisposition, mimetype);
            enqueueDownload(url, guessed);
        });

        wv.setWebViewClient(new OfficialWebViewClient(this));
        wv.setWebChromeClient(new MainWebChromeClient(this));

        int pillIdx = rootLayout != null && backToLocalPill != null
                ? rootLayout.indexOfChild(backToLocalPill)
                : -1;
        if (rootLayout != null) {
            if (pillIdx >= 0) {
                rootLayout.addView(wv, pillIdx);
            } else {
                rootLayout.addView(wv);
            }
        }
        officialWebView = wv;
        return officialWebView;
    }

    private static boolean isLocalAppUrl(String url) {
        if (url == null || url.isEmpty()) {
            return false;
        }
        Uri uri = Uri.parse(url);
        if (uri == null) {
            return false;
        }
        String scheme = uri.getScheme();
        String host = uri.getHost();
        String path = uri.getPath();
        return VIRTUAL_APP_SCHEME.equalsIgnoreCase(scheme)
                && VIRTUAL_APP_HOST.equalsIgnoreCase(host)
                && path != null
                && (path.equals("/www") || path.equals("/www/") || path.startsWith("/www/"));
    }

    private static WebResourceResponse makeStatusResponse(int statusCode, String reason) {
        Map<String, String> headers = new HashMap<>();
        headers.put("Cache-Control", "no-store");
        headers.put("X-Content-Type-Options", "nosniff");
        return new WebResourceResponse(
                "text/plain",
                "utf-8",
                statusCode,
                reason,
                headers,
                new ByteArrayInputStream(new byte[0]));
    }

    private WebResourceResponse serveVirtualAppRequest(Uri uri) {
        if (uri == null || !VIRTUAL_APP_SCHEME.equalsIgnoreCase(uri.getScheme())) {
            return makeStatusResponse(403, "Forbidden");
        }
        String path = uri.getPath();
        if (path == null || path.isEmpty()) {
            return makeStatusResponse(404, "Not Found");
        }
        if (MEDIA_THUMB_PATH.equals(path)) {
            return serveMediaThumbnail(uri);
        }
        if (MEDIA_FULL_PATH.equals(path)) {
            return serveMediaFull(uri);
        }
        if ("/favicon.ico".equals(path)) {
            return serveLocalAsset("www/favicon.ico");
        }
        if (path.equals("/www") || path.equals("/www/") || path.startsWith("/www/")) {
            String rel = path.substring(1);
            if ("www".equals(rel) || "www/".equals(rel)) {
                rel = "www/index.html";
            }
            return serveLocalAsset(rel);
        }
        return makeStatusResponse(404, "Not Found");
    }

    private WebResourceResponse serveLocalAsset(String relPath) {
        if (relPath == null || relPath.isEmpty()
                || relPath.contains("..")
                || relPath.contains("\\")
                || relPath.indexOf('\0') >= 0
                || !relPath.startsWith("www/")) {
            return makeStatusResponse(403, "Forbidden");
        }
        String[] parts = relPath.split("/", -1);
        for (String part : parts) {
            if (part.isEmpty() || ".".equals(part) || "..".equals(part)) {
                return makeStatusResponse(403, "Forbidden");
            }
        }
        try {
            InputStream in = getAssets().open(relPath);
            String mime = guessAssetMimeType(relPath);
            String encoding = isTextMime(mime) ? "utf-8" : null;
            Map<String, String> headers = new HashMap<>();
            // Bundled APK subresources are immutable per APK install (WebView cache is cleared on APK update),
            // enabling Chromium's V8 compiled-bytecode and stylesheet cache across launches.
            if ("www/index.html".equals(relPath)) {
                headers.put("Cache-Control", "no-cache");
            } else {
                headers.put("Cache-Control", "public, max-age=31536000, immutable");
                headers.put("ETag", "\"" + apkUpdateSig + "-" + Integer.toHexString(relPath.hashCode()) + "\"");
            }
            headers.put("X-Content-Type-Options", "nosniff");
            return new WebResourceResponse(mime, encoding, 200, "OK", headers, in);
        } catch (IOException ignored) {
            return makeStatusResponse(404, "Not Found");
        }
    }

    private String guessAssetMimeType(String path) {
        String lower = path.toLowerCase();
        if (lower.endsWith(".html") || lower.endsWith(".htm")) {
            return "text/html";
        }
        if (lower.endsWith(".css")) {
            return "text/css";
        }
        if (lower.endsWith(".js") || lower.endsWith(".mjs")) {
            return "application/javascript";
        }
        if (lower.endsWith(".json") || lower.endsWith(".webmanifest")) {
            return "application/json";
        }
        if (lower.endsWith(".svg")) {
            return "image/svg+xml";
        }
        if (lower.endsWith(".png")) {
            return "image/png";
        }
        if (lower.endsWith(".jpg") || lower.endsWith(".jpeg")) {
            return "image/jpeg";
        }
        if (lower.endsWith(".webp")) {
            return "image/webp";
        }
        if (lower.endsWith(".gif")) {
            return "image/gif";
        }
        if (lower.endsWith(".ico")) {
            return "image/x-icon";
        }
        if (lower.endsWith(".woff2")) {
            return "font/woff2";
        }
        if (lower.endsWith(".woff")) {
            return "font/woff";
        }
        if (lower.endsWith(".ttf")) {
            return "font/ttf";
        }
        if (lower.endsWith(".otf")) {
            return "font/otf";
        }
        return guessMimeType(path);
    }

    private static boolean isTextMime(String mime) {
        return mime != null && (mime.startsWith("text/")
                || "application/javascript".equals(mime)
                || "application/json".equals(mime)
                || "image/svg+xml".equals(mime));
    }

    private static final class MainWebViewClient extends WebViewClient {
        private final MainActivity activity;

        MainWebViewClient(MainActivity activity) {
            this.activity = activity;
        }

        @Override
        public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
            Uri uri = request != null ? request.getUrl() : null;
            if (uri != null && VIRTUAL_APP_HOST.equalsIgnoreCase(uri.getHost())) {
                return activity.serveVirtualAppRequest(uri);
            }
            return super.shouldInterceptRequest(view, request);
        }

        @Override
        public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
            Uri uri = request != null ? request.getUrl() : null;
            if (uri == null) {
                return true;
            }
            return activity.handleLocalNavigationUri(uri);
        }

        @Override
        public void onPageStarted(WebView view, String url, Bitmap favicon) {
            super.onPageStarted(view, url, favicon);
            if (!isLocalAppUrl(url)) {
                activity.localOriginActive = false;
                view.stopLoading();
                view.loadUrl(LOCAL_ENTRY_URL);
                return;
            }
            activity.localOriginActive = true;
        }

        @Override
        public void onPageFinished(WebView view, String url) {
            super.onPageFinished(view, url);
            if (isLocalAppUrl(url)) {
                activity.localOriginActive = true;
                activity.localPageLoaded = true;
                activity.applyWebViewInsetsOrPadding(true);
                activity.clearSplashWindowBackgroundOnce();

                activity.mainHandler.postDelayed(() -> {
                    String uriStr = activity.consumePendingPairUri();
                    if (uriStr != null && !uriStr.isEmpty()
                            && activity.localPageLoaded && !activity.inOfficialWebMode) {
                        activity.deliverPairUriToWeb(uriStr);
                    }
                }, 150);
            }
        }
    }

    private static final class OfficialWebViewClient extends WebViewClient {
        private final MainActivity activity;

        OfficialWebViewClient(MainActivity activity) {
            this.activity = activity;
        }

        @Override
        public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
            Uri uri = request != null ? request.getUrl() : null;
            if (uri != null && VIRTUAL_APP_HOST.equalsIgnoreCase(uri.getHost())) {
                return makeStatusResponse(403, "Forbidden");
            }
            return super.shouldInterceptRequest(view, request);
        }

        @Override
        public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
            Uri uri = request != null ? request.getUrl() : null;
            if (uri == null) {
                return true;
            }
            return activity.handleOfficialNavigationUri(uri);
        }
    }

    private static final class MainWebChromeClient extends WebChromeClient {
        private final MainActivity activity;

        MainWebChromeClient(MainActivity activity) {
            this.activity = activity;
        }

        @Override
        public boolean onShowFileChooser(
                WebView webView,
                ValueCallback<Uri[]> callback,
                FileChooserParams params) {
            if (activity.filePathCallback != null) {
                activity.filePathCallback.onReceiveValue(null);
                activity.filePathCallback = null;
            }
            activity.filePathCallback = callback;

            boolean allowMultiple = true;
            boolean imageOnly = false;
            boolean fontPickerRequested = false;
            List<String> validTypes = new ArrayList<>();
            if (params != null) {
                allowMultiple = params.getMode() == FileChooserParams.MODE_OPEN_MULTIPLE;
                String[] acceptTypes = params.getAcceptTypes();
                if (acceptTypes != null && acceptTypes.length > 0) {
                    for (String raw : acceptTypes) {
                        if (raw != null) {
                            String t = raw.trim().toLowerCase();
                            if (t.startsWith("font/")
                                    || t.endsWith(".ttf")
                                    || t.endsWith(".otf")
                                    || t.endsWith(".woff2")
                                    || t.endsWith(".woff")
                                    || t.contains("font-sfnt")
                                    || t.contains("font-ttf")
                                    || t.contains("font-otf")) {
                                fontPickerRequested = true;
                            }
                            if (!t.isEmpty() && t.contains("/")) {
                                validTypes.add(t);
                            }
                        }
                    }
                    if (!validTypes.isEmpty() && !fontPickerRequested) {
                        imageOnly = true;
                        for (String t : validTypes) {
                            if (!t.startsWith("image/")) {
                                imageOnly = false;
                                break;
                            }
                        }
                    }
                }
            }

            // Font file picker: use ACTION_OPEN_DOCUMENT with */* so Android OEM pickers never grey out .ttf/.otf/.woff2
            if (fontPickerRequested) {
                try {
                    Intent fontIntent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
                    fontIntent.addCategory(Intent.CATEGORY_OPENABLE);
                    fontIntent.setType("*/*");
                    fontIntent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, false);
                    activity.startActivityForResult(fontIntent, FILE_CHOOSER_REQUEST_CODE);
                    return true;
                } catch (Exception ignored) {
                    validTypes.clear();
                }
            }

            // System Photo Album / Gallery Picker (for "相册" button)
            if (imageOnly) {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    try {
                        Intent pickImages = new Intent(MediaStore.ACTION_PICK_IMAGES);
                        pickImages.setType("image/*");
                        if (allowMultiple) {
                            int maxPick = Math.min(20, MediaStore.getPickImagesMaxLimit());
                            if (maxPick >= 2) {
                                pickImages.putExtra(MediaStore.EXTRA_PICK_IMAGES_MAX, maxPick);
                            }
                        }
                        activity.startActivityForResult(pickImages, FILE_CHOOSER_REQUEST_CODE);
                        return true;
                    } catch (Exception ignored) {
                        // Fall through to ACTION_PICK below
                    }
                }
                try {
                    Intent albumIntent = new Intent(Intent.ACTION_PICK, MediaStore.Images.Media.EXTERNAL_CONTENT_URI);
                    albumIntent.setType("image/*");
                    albumIntent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, allowMultiple);
                    activity.startActivityForResult(albumIntent, FILE_CHOOSER_REQUEST_CODE);
                    return true;
                } catch (Exception ignored) {
                    // Fall through to ACTION_GET_CONTENT below
                }
            }

            // System File / Folder Manager (for "打开文件夹" button)
            if (!imageOnly && validTypes.isEmpty()) {
                try {
                    Intent docIntent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
                    docIntent.addCategory(Intent.CATEGORY_OPENABLE);
                    docIntent.setType("*/*");
                    docIntent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, allowMultiple);
                    activity.startActivityForResult(docIntent, FILE_CHOOSER_REQUEST_CODE);
                    return true;
                } catch (Exception ignored) {
                    // Fall through to ACTION_GET_CONTENT below
                }
            }

            Intent intent = new Intent(Intent.ACTION_GET_CONTENT);
            intent.addCategory(Intent.CATEGORY_OPENABLE);
            if (validTypes.size() == 1) {
                intent.setType(validTypes.get(0));
            } else if (validTypes.size() > 1) {
                intent.setType("*/*");
                intent.putExtra(Intent.EXTRA_MIME_TYPES, validTypes.toArray(new String[0]));
            } else {
                intent.setType("*/*");
            }
            intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, allowMultiple);

            try {
                activity.startActivityForResult(
                        Intent.createChooser(intent, imageOnly ? "选择相册图片" : "打开文件夹选择文件"),
                        FILE_CHOOSER_REQUEST_CODE);
                return true;
            } catch (ActivityNotFoundException e) {
                if (activity.filePathCallback != null) {
                    activity.filePathCallback.onReceiveValue(null);
                    activity.filePathCallback = null;
                }
                Toast.makeText(activity, "无法打开文件选择器", Toast.LENGTH_SHORT).show();
                return false;
            }
        }
    }

    private boolean handleLocalNavigationUri(Uri uri) {
        String scheme = uri.getScheme();
        if (scheme == null) {
            return true;
        }
        String lower = scheme.toLowerCase();
        if ("agylink".equals(lower) && "pair".equalsIgnoreCase(uri.getHost())) {
            handlePairUri(uri.toString());
            return true;
        }
        if (VIRTUAL_APP_SCHEME.equals(lower) && VIRTUAL_APP_HOST.equalsIgnoreCase(uri.getHost())) {
            String path = uri.getPath();
            if (path != null && (path.equals("/www") || path.equals("/www/") || path.startsWith("/www/"))) {
                return false;
            }
            return true;
        }
        // Block non-app local/data/blob/script navigations in the privileged local WebView.
        if ("file".equals(lower) || "data".equals(lower) || "blob".equals(lower)
                || "content".equals(lower) || "about".equals(lower) || "javascript".equals(lower)) {
            return true;
        }
        // Open ALL external http/https and app-scheme links externally; NEVER load third-party sites here.
        try {
            Intent external = new Intent(Intent.ACTION_VIEW, uri);
            startActivity(external);
            return true;
        } catch (Exception ignored) {
            return true;
        }
    }

    private boolean handleOfficialNavigationUri(Uri uri) {
        String scheme = uri.getScheme();
        if (scheme == null) {
            return true;
        }
        String lower = scheme.toLowerCase();
        if ("agylink".equals(lower) && "pair".equalsIgnoreCase(uri.getHost())) {
            handlePairUri(uri.toString());
            return true;
        }
        if ("https".equals(lower)) {
            return false;
        }
        if ("file".equals(lower) || "data".equals(lower) || "blob".equals(lower)
                || "content".equals(lower) || "about".equals(lower) || "javascript".equals(lower)) {
            return true;
        }
        // Open http:// and external schemes via system browser (keep Official WebView HTTPS-only).
        try {
            Intent external = new Intent(Intent.ACTION_VIEW, uri);
            startActivity(external);
            return true;
        } catch (Exception ignored) {
            return true;
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        if (requestCode == REQ_UNKNOWN_APP_SOURCES) {
            String apkName = pendingInstallApkName;
            if (apkName != null && getPackageManager().canRequestPackageInstalls()) {
                File apkFile = new File(ApkUpdateProvider.getUpdatesDir(this), apkName);
                if (apkFile.isFile()) {
                    launchApkInstaller(apkFile);
                } else {
                    pendingInstallApkName = null;
                    emitUpdateStage("error", "更新包缓存已失效，请重新下载");
                }
            }
            return;
        }
        if (requestCode == QR_SCAN_REQUEST_CODE) {
            if (resultCode == Activity.RESULT_OK && data != null) {
                String qrText = data.getStringExtra(QrScannerActivity.EXTRA_QR_TEXT);
                if (qrText != null && !qrText.trim().isEmpty()) {
                    performHaptic("success");
                    handlePairUri(qrText.trim());
                }
            } else if (data != null) {
                String err = data.getStringExtra(QrScannerActivity.EXTRA_QR_ERROR);
                if (err != null && !err.trim().isEmpty()) {
                    Toast.makeText(this, err, Toast.LENGTH_LONG).show();
                }
            }
            return;
        }
        if (requestCode == SAVE_FILE_REQUEST_CODE) {
            String srcUrl = pendingSaveUrl;
            String fname = pendingSaveFilename;
            pendingSaveUrl = null;
            pendingSaveFilename = null;
            if (resultCode == Activity.RESULT_OK && data != null && data.getData() != null && srcUrl != null) {
                Uri destUri = data.getData();
                Toast.makeText(this, "正在保存：" + (fname != null ? fname : "文件"), Toast.LENGTH_SHORT).show();
                new Thread(new SaveFileWorker(this, srcUrl, destUri, fname != null ? fname : "download"), "AgySaveFile").start();
            }
            return;
        }
        if (requestCode == FILE_CHOOSER_REQUEST_CODE) {
            if (filePathCallback == null) {
                return;
            }
            Uri[] results = null;
            if (resultCode == Activity.RESULT_OK && data != null) {
                ClipData clipData = data.getClipData();
                if (clipData != null && clipData.getItemCount() > 0) {
                    int count = clipData.getItemCount();
                    results = new Uri[count];
                    for (int i = 0; i < count; i++) {
                        results[i] = clipData.getItemAt(i).getUri();
                    }
                } else if (data.getData() != null) {
                    results = new Uri[]{data.getData()};
                }
            }
            filePathCallback.onReceiveValue(results);
            filePathCallback = null;
            return;
        }
        super.onActivityResult(requestCode, resultCode, data);
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        if (requestCode == CAMERA_PERMISSION_REQUEST_CODE) {
            if (grantResults != null && grantResults.length > 0
                    && grantResults[0] == PackageManager.PERMISSION_GRANTED) {
                mainHandler.postDelayed(this::startQrScannerActivity, 120);
            } else {
                Toast.makeText(this, "需要相机权限才能扫码，可在系统设置中开启，或先用 6 位配对码连接", Toast.LENGTH_LONG).show();
            }
            return;
        }
        if (requestCode == MEDIA_PERMISSION_REQUEST_CODE) {
            boolean granted = hasAnyMediaPermission();
            boolean partial = granted && !hasFullMediaPermission();
            if (webView != null && localPageLoaded && !inOfficialWebMode) {
                String js = "if (typeof window.__onAndroidMediaPermissionResult === 'function') {"
                        + "window.__onAndroidMediaPermissionResult(" + granted + "," + partial + ");"
                        + "}";
                webView.evaluateJavascript(js, null);
            }
            return;
        }
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
    }

    private boolean hasFullMediaPermission() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            return checkSelfPermission(Manifest.permission.READ_MEDIA_IMAGES)
                    == PackageManager.PERMISSION_GRANTED;
        }
        return checkSelfPermission(Manifest.permission.READ_EXTERNAL_STORAGE)
                == PackageManager.PERMISSION_GRANTED;
    }

    private boolean hasAnyMediaPermission() {
        if (hasFullMediaPermission()) {
            return true;
        }
        if (Build.VERSION.SDK_INT >= 34) {
            return checkSelfPermission(Manifest.permission.READ_MEDIA_VISUAL_USER_SELECTED)
                    == PackageManager.PERMISSION_GRANTED;
        }
        return false;
    }

    private void requestMediaImagesPermission() {
        if (Build.VERSION.SDK_INT >= 34) {
            requestPermissions(
                    new String[]{
                            Manifest.permission.READ_MEDIA_IMAGES,
                            Manifest.permission.READ_MEDIA_VISUAL_USER_SELECTED
                    },
                    MEDIA_PERMISSION_REQUEST_CODE);
        } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            requestPermissions(
                    new String[]{Manifest.permission.READ_MEDIA_IMAGES},
                    MEDIA_PERMISSION_REQUEST_CODE);
        } else {
            requestPermissions(
                    new String[]{Manifest.permission.READ_EXTERNAL_STORAGE},
                    MEDIA_PERMISSION_REQUEST_CODE);
        }
    }

    private String queryRecentPhotosJson(int maxCount) {
        JSONObject out = new JSONObject();
        try {
            boolean granted = hasAnyMediaPermission();
            boolean partial = granted && !hasFullMediaPermission();
            out.put("granted", granted);
            out.put("partial", partial);
            JSONArray items = new JSONArray();
            if (!granted) {
                out.put("items", items);
                return out.toString();
            }

            int limit = Math.max(1, Math.min(100, maxCount <= 0 ? 60 : maxCount));
            Uri collection = MediaStore.Images.Media.EXTERNAL_CONTENT_URI;
            String[] projection = new String[]{
                    MediaStore.Images.Media._ID,
                    MediaStore.Images.Media.DISPLAY_NAME,
                    MediaStore.Images.Media.WIDTH,
                    MediaStore.Images.Media.HEIGHT,
                    MediaStore.Images.Media.ORIENTATION,
                    MediaStore.Images.Media.SIZE,
                    MediaStore.Images.Media.MIME_TYPE,
                    MediaStore.Images.Media.DATE_ADDED,
                    MediaStore.Images.Media.DATE_MODIFIED
            };

            Cursor cursor = null;
            try {
                ContentResolver cr = getContentResolver();
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                    // AOSP QUERY_ARG_SORT_COLUMNS with 2+ columns builds "col1, col2 DESC"
                    // (which sorts col1 ASC in SQLite!). Use explicit QUERY_ARG_SQL_SORT_ORDER
                    // so every column sorts DESC (newest first), with single-column fallback.
                    try {
                        Bundle queryArgs = new Bundle();
                        queryArgs.putString(
                                ContentResolver.QUERY_ARG_SQL_SORT_ORDER,
                                MediaStore.Images.Media.DATE_ADDED + " DESC, "
                                        + MediaStore.Images.Media.DATE_MODIFIED + " DESC, "
                                        + MediaStore.Images.Media._ID + " DESC");
                        queryArgs.putInt(ContentResolver.QUERY_ARG_LIMIT, limit);
                        cursor = cr.query(collection, projection, queryArgs, null);
                    } catch (Exception ignored) {
                        Bundle fallbackArgs = new Bundle();
                        fallbackArgs.putStringArray(
                                ContentResolver.QUERY_ARG_SORT_COLUMNS,
                                new String[]{MediaStore.Images.Media.DATE_ADDED});
                        fallbackArgs.putInt(
                                ContentResolver.QUERY_ARG_SORT_DIRECTION,
                                ContentResolver.QUERY_SORT_DIRECTION_DESCENDING);
                        fallbackArgs.putInt(ContentResolver.QUERY_ARG_LIMIT, limit);
                        cursor = cr.query(collection, projection, fallbackArgs, null);
                    }
                } else {
                    String sortOrder = MediaStore.Images.Media.DATE_ADDED + " DESC, "
                            + MediaStore.Images.Media.DATE_MODIFIED + " DESC, "
                            + MediaStore.Images.Media._ID + " DESC";
                    cursor = cr.query(collection, projection, null, null, sortOrder);
                }

                if (cursor != null) {
                    int colId = cursor.getColumnIndexOrThrow(MediaStore.Images.Media._ID);
                    int colName = cursor.getColumnIndex(MediaStore.Images.Media.DISPLAY_NAME);
                    int colW = cursor.getColumnIndex(MediaStore.Images.Media.WIDTH);
                    int colH = cursor.getColumnIndex(MediaStore.Images.Media.HEIGHT);
                    int colOrient = cursor.getColumnIndex(MediaStore.Images.Media.ORIENTATION);
                    int colSize = cursor.getColumnIndex(MediaStore.Images.Media.SIZE);
                    int colMime = cursor.getColumnIndex(MediaStore.Images.Media.MIME_TYPE);

                    int count = 0;
                    while (cursor.moveToNext() && count < limit) {
                        long id = cursor.getLong(colId);
                        long size = colSize >= 0 ? cursor.getLong(colSize) : 0L;
                        if (size <= 0L) {
                            continue;
                        }
                        String name = colName >= 0 ? cursor.getString(colName) : null;
                        if (name == null || name.trim().isEmpty()) {
                            name = "IMG_" + id + ".jpg";
                        }
                        int w = colW >= 0 ? cursor.getInt(colW) : 0;
                        int h = colH >= 0 ? cursor.getInt(colH) : 0;
                        int orient = colOrient >= 0 ? cursor.getInt(colOrient) : 0;
                        if (orient == 90 || orient == 270) {
                            int tmp = w;
                            w = h;
                            h = tmp;
                        }
                        String mime = colMime >= 0 ? cursor.getString(colMime) : null;
                        if (mime == null || mime.trim().isEmpty()) {
                            mime = "image/jpeg";
                        }

                        JSONObject item = new JSONObject();
                        item.put("id", id);
                        item.put("name", name);
                        item.put("width", w);
                        item.put("height", h);
                        item.put("size", size);
                        item.put("mime", mime);
                        item.put("thumbUrl", VIRTUAL_APP_ORIGIN + MEDIA_THUMB_PATH + "?id=" + id);
                        item.put("fullUrl", VIRTUAL_APP_ORIGIN + MEDIA_FULL_PATH + "?id=" + id);
                        items.put(item);
                        count++;
                    }
                }
            } finally {
                if (cursor != null) {
                    cursor.close();
                }
            }
            out.put("items", items);
        } catch (Throwable t) {
            try {
                out.put("error", t.getMessage() != null ? t.getMessage() : t.getClass().getSimpleName());
            } catch (Exception ignored) {
            }
        }
        return out.toString();
    }

    @SuppressWarnings("deprecation")
    private WebResourceResponse serveMediaThumbnail(Uri uri) {
        if (inOfficialWebMode || !localOriginActive) {
            return makeStatusResponse(403, "Forbidden");
        }
        try {
            String idStr = uri.getQueryParameter("id");
            if (idStr == null || idStr.isEmpty()) {
                return makeStatusResponse(404, "Not Found");
            }
            long id = Long.parseLong(idStr.trim());
            if (id < 0L) {
                return makeStatusResponse(404, "Not Found");
            }
            byte[] cachedBytes = mediaThumbCache.get(id);
            if (cachedBytes != null) {
                Map<String, String> headers = new HashMap<>();
                headers.put("Cache-Control", "private, max-age=60");
                headers.put("X-Content-Type-Options", "nosniff");
                return new WebResourceResponse(
                        "image/jpeg", null, 200, "OK", headers, new ByteArrayInputStream(cachedBytes));
            }
            Uri contentUri = ContentUris.withAppendedId(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, id);
            Bitmap bmp = null;
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                try {
                    bmp = getContentResolver().loadThumbnail(contentUri, new Size(360, 480), null);
                } catch (Exception ignored) {
                    bmp = null;
                }
            }
            if (bmp == null) {
                try {
                    bmp = MediaStore.Images.Thumbnails.getThumbnail(
                            getContentResolver(),
                            id,
                            MediaStore.Images.Thumbnails.MINI_KIND,
                            null);
                } catch (Exception ignored) {
                    bmp = null;
                }
            }
            if (bmp == null) {
                BitmapFactory.Options opts = new BitmapFactory.Options();
                opts.inJustDecodeBounds = true;
                try (InputStream is = getContentResolver().openInputStream(contentUri)) {
                    if (is != null) {
                        BitmapFactory.decodeStream(is, null, opts);
                    }
                }
                int sample = 1;
                while ((opts.outWidth / sample) > 720 || (opts.outHeight / sample) > 960) {
                    sample *= 2;
                }
                opts.inJustDecodeBounds = false;
                opts.inSampleSize = sample;
                try (InputStream is = getContentResolver().openInputStream(contentUri)) {
                    if (is != null) {
                        bmp = BitmapFactory.decodeStream(is, null, opts);
                    }
                }
            }
            if (bmp == null) {
                return makeStatusResponse(404, "Not Found");
            }
            ByteArrayOutputStream baos = new ByteArrayOutputStream();
            bmp.compress(Bitmap.CompressFormat.JPEG, 82, baos);
            bmp.recycle();
            byte[] bytes = baos.toByteArray();
            if (bytes.length > 0 && bytes.length <= MEDIA_THUMB_CACHE_MAX_BYTES / 4) {
                mediaThumbCache.put(id, bytes);
            }
            Map<String, String> headers = new HashMap<>();
            headers.put("Cache-Control", "private, max-age=60");
            headers.put("X-Content-Type-Options", "nosniff");
            return new WebResourceResponse(
                    "image/jpeg", null, 200, "OK", headers, new ByteArrayInputStream(bytes));
        } catch (Throwable ignored) {
            return makeStatusResponse(404, "Not Found");
        }
    }

    private WebResourceResponse serveMediaFull(Uri uri) {
        if (inOfficialWebMode || !localOriginActive) {
            return makeStatusResponse(403, "Forbidden");
        }
        try {
            String idStr = uri.getQueryParameter("id");
            if (idStr == null || idStr.isEmpty()) {
                return makeStatusResponse(404, "Not Found");
            }
            long id = Long.parseLong(idStr.trim());
            if (id < 0L) {
                return makeStatusResponse(404, "Not Found");
            }
            Uri contentUri = ContentUris.withAppendedId(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, id);
            InputStream is = getContentResolver().openInputStream(contentUri);
            if (is == null) {
                return makeStatusResponse(404, "Not Found");
            }
            String mime = null;
            try {
                mime = getContentResolver().getType(contentUri);
            } catch (Exception ignored) {
            }
            if (mime == null || mime.trim().isEmpty() || !mime.toLowerCase().startsWith("image/")) {
                mime = "image/jpeg";
            }
            Map<String, String> headers = new HashMap<>();
            headers.put("Cache-Control", "private, max-age=300");
            headers.put("X-Content-Type-Options", "nosniff");
            return new WebResourceResponse(mime, null, 200, "OK", headers, is);
        } catch (Throwable ignored) {
            return makeStatusResponse(404, "Not Found");
        }
    }

    private void uploadMediaImageAsync(
            long mediaId,
            String filename,
            String uploadUrl,
            String token,
            String cbId,
            boolean compress,
            int maxEdge,
            int quality,
            boolean useChunked) {
        if (uploadExecutor.isShutdown()) {
            deliverNativeUploadDone(cbId, "", "应用正在退出");
            return;
        }
        String mapKey = (cbId != null && !cbId.isEmpty()) ? cbId : ("native_" + System.nanoTime());
        MediaUploadWorker worker = new MediaUploadWorker(
                this,
                mediaId,
                filename,
                uploadUrl,
                token,
                cbId,
                mapKey,
                compress,
                maxEdge,
                quality,
                useChunked);
        MediaUploadWorker prev = activeMediaUploads.put(mapKey, worker);
        if (prev != null) {
            prev.cancel(false);
        }
        try {
            uploadExecutor.execute(worker);
        } catch (Throwable t) {
            activeMediaUploads.remove(mapKey, worker);
            deliverNativeUploadDone(cbId, "", "无法启动上传任务");
        }
    }

    private boolean cancelNativeUploadInternal(String cbId) {
        if (cbId == null || cbId.isEmpty()) {
            return false;
        }
        MediaUploadWorker worker = activeMediaUploads.remove(cbId);
        if (worker == null) {
            return false;
        }
        worker.cancel(true);
        return true;
    }

    private void cancelAllNativeUploads() {
        List<MediaUploadWorker> snapshot = new ArrayList<>(activeMediaUploads.values());
        activeMediaUploads.clear();
        for (MediaUploadWorker worker : snapshot) {
            if (worker != null) {
                worker.cancel(false);
            }
        }
    }

    private void deliverNativeUploadProgress(
            String cbId,
            long uploadedBytes,
            long totalBytes,
            long speedBps,
            String stage) {
        final long safeUploaded = Math.max(0L, uploadedBytes);
        final long safeTotal = Math.max(0L, totalBytes);
        final long safeSpeed = Math.max(0L, speedBps);
        final String safeStage = (stage != null && !stage.isEmpty()) ? stage : "uploading";
        mainHandler.post(() -> {
            if (webView == null || inOfficialWebMode || isDestroyed()) {
                return;
            }
            String js = "if (typeof window.__onNativeUploadProgress === 'function') {"
                    + "window.__onNativeUploadProgress("
                    + JSONObject.quote(cbId != null ? cbId : "") + ","
                    + safeUploaded + ","
                    + safeTotal + ","
                    + safeSpeed + ","
                    + JSONObject.quote(safeStage)
                    + ");}";
            webView.evaluateJavascript(js, null);
        });
    }

    private void deliverNativeUploadDone(String cbId, String responseJson, String errorMsg) {
        mainHandler.post(() -> {
            if (webView == null || inOfficialWebMode || isDestroyed()) {
                return;
            }
            String js = "if (typeof window.__onNativeUploadDone === 'function') {"
                    + "window.__onNativeUploadDone("
                    + JSONObject.quote(cbId != null ? cbId : "") + ","
                    + JSONObject.quote(responseJson != null ? responseJson : "") + ","
                    + JSONObject.quote(errorMsg != null ? errorMsg : "")
                    + ");}";
            webView.evaluateJavascript(js, null);
        });
    }

    private static final class UploadCancelledException extends IOException {
        UploadCancelledException() {
            super(NATIVE_UPLOAD_CANCELLED_ERROR);
        }
    }

    private static final class UploadPayload {
        final byte[] bytes;
        final Uri contentUri;
        final long totalSize;
        final String filename;
        final String mime;

        UploadPayload(byte[] bytes, Uri contentUri, long totalSize, String filename, String mime) {
            this.bytes = bytes;
            this.contentUri = contentUri;
            this.totalSize = totalSize;
            this.filename = filename;
            this.mime = mime;
        }

        InputStream openStream(ContentResolver cr) throws IOException {
            if (bytes != null) {
                return new ByteArrayInputStream(bytes);
            }
            InputStream in = cr.openInputStream(contentUri);
            if (in == null) {
                throw new IOException("无法读取原图文件");
            }
            return in;
        }
    }

    private static final class UploadProgressTracker {
        private final MediaUploadWorker worker;
        private long startElapsedMs = 0L;
        private long lastEmitElapsedMs = 0L;
        private long lastSampleElapsedMs = 0L;
        private long lastSampleWireBytes = 0L;
        private long totalWireBytes = 0L;
        private double ewmaBps = -1.0;
        private String currentStage = "";

        UploadProgressTracker(MediaUploadWorker worker) {
            this.worker = worker;
        }

        void emitStage(String stage, long uploadedBytes, long totalBytes) {
            if (worker.isCancelledOrDone()) {
                return;
            }
            long now = SystemClock.elapsedRealtime();
            if ("uploading".equals(stage) && !"uploading".equals(currentStage)) {
                startElapsedMs = now;
                lastSampleElapsedMs = now;
                lastSampleWireBytes = 0L;
                totalWireBytes = 0L;
                ewmaBps = -1.0;
            }
            currentStage = stage;
            lastEmitElapsedMs = now;
            long speed = ("uploading".equals(stage) || "finishing".equals(stage))
                    ? Math.max(0L, Math.round(ewmaBps > 0.0 ? ewmaBps : 0.0))
                    : 0L;
            worker.emitProgress(uploadedBytes, totalBytes, speed, stage);
        }

        void onBytesWritten(long logicalUploaded, long totalBytes, int deltaWireBytes, boolean force) {
            if (worker.isCancelledOrDone()) {
                return;
            }
            long now = SystemClock.elapsedRealtime();
            if (startElapsedMs == 0L) {
                startElapsedMs = now;
                lastSampleElapsedMs = now;
                lastEmitElapsedMs = now;
            }
            if (deltaWireBytes > 0) {
                totalWireBytes += deltaWireBytes;
            }
            long sampleDt = now - lastSampleElapsedMs;
            if (sampleDt >= NATIVE_UPLOAD_PROGRESS_INTERVAL_MS || (force && sampleDt > 0L)) {
                long dWire = Math.max(0L, totalWireBytes - lastSampleWireBytes);
                double instBps = ((double) dWire * 1000.0) / (double) Math.max(1L, sampleDt);
                if (ewmaBps < 0.0) {
                    long totalElapsed = Math.max(NATIVE_UPLOAD_PROGRESS_INTERVAL_MS, now - startElapsedMs);
                    ewmaBps = ((double) totalWireBytes * 1000.0) / (double) totalElapsed;
                } else {
                    ewmaBps = 0.35 * instBps + 0.65 * ewmaBps;
                }
                lastSampleElapsedMs = now;
                lastSampleWireBytes = totalWireBytes;
            } else if (force && ewmaBps < 0.0 && totalWireBytes > 0L) {
                long totalElapsed = Math.max(1L, now - startElapsedMs);
                ewmaBps = ((double) totalWireBytes * 1000.0) / (double) totalElapsed;
            }

            boolean completed = (totalBytes > 0L && logicalUploaded >= totalBytes);
            long emitDt = now - lastEmitElapsedMs;
            if (force || completed || emitDt >= NATIVE_UPLOAD_PROGRESS_INTERVAL_MS) {
                lastEmitElapsedMs = now;
                currentStage = "uploading";
                long clampedUploaded = (totalBytes > 0L)
                        ? Math.min(logicalUploaded, totalBytes)
                        : Math.max(0L, logicalUploaded);
                long speed = Math.max(0L, Math.round(ewmaBps > 0.0 ? ewmaBps : 0.0));
                worker.emitProgress(clampedUploaded, Math.max(0L, totalBytes), speed, "uploading");
            }
        }
    }

    private static final class MediaUploadWorker implements Runnable {
        private static final int CHUNKED_DONE = 0;
        private static final int CHUNKED_FALLBACK_SINGLE = 1;
        private static final int CHUNKED_CANCELLED = 2;
        private static final int CHUNKED_FAILED = 3;

        private final MainActivity activity;
        private final long mediaId;
        private final String filename;
        private final String uploadUrl;
        private final String token;
        private final String cbId;
        private final String mapKey;
        private final boolean compress;
        private final int maxEdge;
        private final int quality;
        private final boolean useChunked;

        private final AtomicBoolean cancelled = new AtomicBoolean(false);
        private final AtomicBoolean doneDelivered = new AtomicBoolean(false);
        private final AtomicReference<HttpURLConnection> activeConn = new AtomicReference<>(null);
        private final AtomicReference<Thread> workerThread = new AtomicReference<>(null);
        private String lastChunkedError = "上传失败";

        MediaUploadWorker(
                MainActivity activity,
                long mediaId,
                String filename,
                String uploadUrl,
                String token,
                String cbId,
                String mapKey,
                boolean compress,
                int maxEdge,
                int quality,
                boolean useChunked) {
            this.activity = activity;
            this.mediaId = mediaId;
            this.filename = filename;
            this.uploadUrl = uploadUrl;
            this.token = token;
            this.cbId = cbId;
            this.mapKey = mapKey;
            this.compress = compress;
            this.maxEdge = (maxEdge <= 0)
                    ? NATIVE_UPLOAD_DEFAULT_MAX_EDGE
                    : Math.max(256, Math.min(maxEdge, 8192));
            this.quality = (quality <= 0)
                    ? NATIVE_UPLOAD_DEFAULT_QUALITY
                    : Math.max(60, Math.min(95, quality));
            this.useChunked = useChunked;
        }

        boolean isCancelled() {
            return cancelled.get() || Thread.currentThread().isInterrupted();
        }

        boolean isCancelledOrDone() {
            return cancelled.get() || doneDelivered.get();
        }

        void emitProgress(long uploadedBytes, long totalBytes, long speedBps, String stage) {
            if (isCancelledOrDone()) {
                return;
            }
            activity.deliverNativeUploadProgress(cbId, uploadedBytes, totalBytes, speedBps, stage);
        }

        private void deliverDoneOnce(String responseJson, String errorMsg) {
            if (doneDelivered.compareAndSet(false, true)) {
                activity.deliverNativeUploadDone(cbId, responseJson, errorMsg);
            }
        }

        void cancel(boolean notifyWeb) {
            cancelled.set(true);
            final HttpURLConnection conn = activeConn.getAndSet(null);
            if (conn != null) {
                Thread t = new Thread(() -> {
                    try {
                        conn.disconnect();
                    } catch (Throwable ignored) {
                    }
                }, "AgyUploadCancel");
                t.setDaemon(true);
                t.start();
            }
            Thread wt = workerThread.get();
            if (wt != null) {
                wt.interrupt();
            }
            if (notifyWeb) {
                deliverDoneOnce("", NATIVE_UPLOAD_CANCELLED_ERROR);
            } else {
                doneDelivered.set(true);
            }
        }

        private long resolveContentLength(Uri contentUri) {
            ContentResolver cr = activity.getContentResolver();
            try (AssetFileDescriptor afd = cr.openAssetFileDescriptor(contentUri, "r")) {
                if (afd != null) {
                    long len = afd.getLength();
                    if (len >= 0L) {
                        return len;
                    }
                }
            } catch (Throwable ignored) {
            }
            try (Cursor cursor = cr.query(
                    contentUri,
                    new String[]{MediaStore.Images.Media.SIZE},
                    null,
                    null,
                    null)) {
                if (cursor != null && cursor.moveToFirst()) {
                    long len = cursor.getLong(0);
                    if (len > 0L) {
                        return len;
                    }
                }
            } catch (Throwable ignored) {
            }
            return -1L;
        }

        private static String ensureJpegExtension(String name) {
            if (name == null || name.trim().isEmpty()) {
                return "image.jpg";
            }
            int dot = name.lastIndexOf('.');
            if (dot > 0 && dot < name.length() - 1) {
                String ext = name.substring(dot + 1).toLowerCase(Locale.US);
                if ("jpg".equals(ext) || "jpeg".equals(ext)) {
                    return name;
                }
                return name.substring(0, dot) + ".jpg";
            }
            return name + ".jpg";
        }

        private static boolean isAnimatedOrGifImage(
                ContentResolver cr,
                Uri contentUri,
                String mime,
                String outMimeType,
                String safeName) {
            String lowerMime = mime != null ? mime.toLowerCase(Locale.US) : "";
            String lowerOutMime = outMimeType != null ? outMimeType.toLowerCase(Locale.US) : "";
            String lowerName = safeName != null ? safeName.toLowerCase(Locale.US) : "";
            if ("image/gif".equals(lowerMime)
                    || "image/gif".equals(lowerOutMime)
                    || lowerName.endsWith(".gif")) {
                return true;
            }
            try (InputStream is = cr.openInputStream(contentUri)) {
                if (is == null) {
                    return false;
                }
                byte[] head = new byte[4096];
                int n = 0;
                while (n < head.length) {
                    int r = is.read(head, n, head.length - n);
                    if (r == -1) {
                        break;
                    }
                    n += r;
                }
                if (n >= 6
                        && head[0] == 'G' && head[1] == 'I' && head[2] == 'F'
                        && head[3] == '8' && (head[4] == '7' || head[4] == '9') && head[5] == 'a') {
                    return true;
                }
                if (n >= 16
                        && head[0] == 'R' && head[1] == 'I' && head[2] == 'F' && head[3] == 'F'
                        && head[8] == 'W' && head[9] == 'E' && head[10] == 'B' && head[11] == 'P') {
                    // Check for VP8X animation flag or ANIM chunk in WebP header
                    if (n >= 21
                            && head[12] == 'V' && head[13] == 'P' && head[14] == '8' && head[15] == 'X'
                            && (head[20] & 0x02) != 0) {
                        return true;
                    }
                    for (int i = 12; i <= n - 4; i++) {
                        if (head[i] == 'A' && head[i + 1] == 'N'
                                && head[i + 2] == 'I' && head[i + 3] == 'M') {
                            return true;
                        }
                    }
                }
                if (n >= 24
                        && (head[0] & 0xFF) == 0x89 && head[1] == 'P' && head[2] == 'N' && head[3] == 'G'
                        && head[4] == 0x0D && head[5] == 0x0A && head[6] == 0x1A && head[7] == 0x0A) {
                    int pos = 8;
                    while (pos + 8 <= n) {
                        int chunkLen = ((head[pos] & 0xFF) << 24)
                                | ((head[pos + 1] & 0xFF) << 16)
                                | ((head[pos + 2] & 0xFF) << 8)
                                | (head[pos + 3] & 0xFF);
                        if (chunkLen < 0) {
                            break;
                        }
                        if (head[pos + 4] == 'a' && head[pos + 5] == 'c'
                                && head[pos + 6] == 'T' && head[pos + 7] == 'L') {
                            return true;
                        }
                        if ((head[pos + 4] == 'I' && head[pos + 5] == 'D'
                                && head[pos + 6] == 'A' && head[pos + 7] == 'T')
                                || (head[pos + 4] == 'I' && head[pos + 5] == 'E'
                                && head[pos + 6] == 'N' && head[pos + 7] == 'D')) {
                            break;
                        }
                        long nextPos = (long) pos + 12L + (long) chunkLen;
                        if (nextPos > n || nextPos <= pos) {
                            break;
                        }
                        pos = (int) nextPos;
                    }
                }
            } catch (Throwable ignored) {
            }
            return false;
        }

        private static Matrix buildExifMatrix(int orientation) {
            Matrix m = new Matrix();
            switch (orientation) {
                case ExifInterface.ORIENTATION_FLIP_HORIZONTAL:
                    m.setScale(-1f, 1f);
                    return m;
                case ExifInterface.ORIENTATION_ROTATE_180:
                    m.setRotate(180f);
                    return m;
                case ExifInterface.ORIENTATION_FLIP_VERTICAL:
                    m.setRotate(180f);
                    m.postScale(-1f, 1f);
                    return m;
                case ExifInterface.ORIENTATION_TRANSPOSE:
                    m.setRotate(90f);
                    m.postScale(-1f, 1f);
                    return m;
                case ExifInterface.ORIENTATION_ROTATE_90:
                    m.setRotate(90f);
                    return m;
                case ExifInterface.ORIENTATION_TRANSVERSE:
                    m.setRotate(-90f);
                    m.postScale(-1f, 1f);
                    return m;
                case ExifInterface.ORIENTATION_ROTATE_270:
                    m.setRotate(-90f);
                    return m;
                default:
                    return null;
            }
        }

        private static Bitmap decodeBitmapWithSample(ContentResolver cr, Uri contentUri, int sampleSize) {
            int currentSample = Math.max(1, sampleSize);
            for (int attempt = 0; attempt < 2; attempt++) {
                BitmapFactory.Options opts = new BitmapFactory.Options();
                opts.inJustDecodeBounds = false;
                opts.inSampleSize = currentSample;
                opts.inPreferredConfig = Bitmap.Config.ARGB_8888;
                try (InputStream is = cr.openInputStream(contentUri)) {
                    if (is == null) {
                        return null;
                    }
                    return BitmapFactory.decodeStream(is, null, opts);
                } catch (OutOfMemoryError oom) {
                    currentSample *= 2;
                } catch (Throwable ignored) {
                    return null;
                }
            }
            return null;
        }

        private UploadPayload prepareUploadPayload(
                Uri contentUri,
                String safeName,
                String origMime,
                long origFileSize,
                UploadProgressTracker tracker) throws UploadCancelledException {
            UploadPayload rawPayload = new UploadPayload(null, contentUri, origFileSize, safeName, origMime);
            if (!compress) {
                return rawPayload;
            }
            if (isCancelled()) {
                throw new UploadCancelledException();
            }

            ContentResolver cr = activity.getContentResolver();
            BitmapFactory.Options boundsOpts = new BitmapFactory.Options();
            boundsOpts.inJustDecodeBounds = true;
            try (InputStream is = cr.openInputStream(contentUri)) {
                if (is != null) {
                    BitmapFactory.decodeStream(is, null, boundsOpts);
                }
            } catch (Throwable ignored) {
                return rawPayload;
            }

            int origW = boundsOpts.outWidth;
            int origH = boundsOpts.outHeight;
            if (origW <= 0 || origH <= 0) {
                return rawPayload;
            }

            if (isAnimatedOrGifImage(cr, contentUri, origMime, boundsOpts.outMimeType, safeName)) {
                return rawPayload;
            }

            boolean needsResize = Math.max(origW, origH) > maxEdge;
            boolean largeFile = (origFileSize < 0L) || (origFileSize > NATIVE_UPLOAD_COMPRESS_THRESHOLD_BYTES);
            if (!needsResize && !largeFile) {
                return rawPayload;
            }

            tracker.emitStage("preparing", 0L, Math.max(0L, origFileSize));

            synchronized (activity.imageCompressLock) {
                if (isCancelled()) {
                    throw new UploadCancelledException();
                }

                int exifOrientation = ExifInterface.ORIENTATION_NORMAL;
                try (InputStream exifIn = cr.openInputStream(contentUri)) {
                    if (exifIn != null) {
                        ExifInterface exif = new ExifInterface(exifIn);
                        exifOrientation = exif.getAttributeInt(
                                ExifInterface.TAG_ORIENTATION,
                                ExifInterface.ORIENTATION_NORMAL);
                    }
                } catch (Throwable ignored) {
                    exifOrientation = ExifInterface.ORIENTATION_NORMAL;
                }

                int sampleSize = 1;
                int halfW = origW / 2;
                int halfH = origH / 2;
                while ((halfW / sampleSize) >= maxEdge || (halfH / sampleSize) >= maxEdge) {
                    sampleSize *= 2;
                }

                Bitmap decoded = null;
                Bitmap transformed = null;
                Bitmap jpegInput = null;
                try {
                    decoded = decodeBitmapWithSample(cr, contentUri, sampleSize);
                    if (decoded == null) {
                        return rawPayload;
                    }
                    if (isCancelled()) {
                        throw new UploadCancelledException();
                    }

                    int bw = decoded.getWidth();
                    int bh = decoded.getHeight();
                    int maxDim = Math.max(bw, bh);
                    float scale = (maxDim > maxEdge) ? ((float) maxEdge / (float) maxDim) : 1.0f;
                    if (scale < 1.0f && Math.round(maxDim * scale) > maxEdge) {
                        scale = ((float) maxEdge - 0.01f) / (float) maxDim;
                    }

                    Matrix matrix = buildExifMatrix(exifOrientation);
                    boolean needsTransform = (matrix != null) || (scale < 1.0f);
                    if (needsTransform) {
                        if (matrix == null) {
                            matrix = new Matrix();
                        }
                        if (scale < 1.0f) {
                            matrix.postScale(scale, scale);
                        }
                        transformed = Bitmap.createBitmap(decoded, 0, 0, bw, bh, matrix, true);
                        if (transformed != decoded) {
                            decoded.recycle();
                            decoded = null;
                        }
                    } else {
                        transformed = decoded;
                        decoded = null;
                    }

                    if (isCancelled()) {
                        throw new UploadCancelledException();
                    }

                    jpegInput = transformed;
                    transformed = null;
                    if (jpegInput.hasAlpha()) {
                        try {
                            Bitmap opaque = Bitmap.createBitmap(
                                    jpegInput.getWidth(),
                                    jpegInput.getHeight(),
                                    Bitmap.Config.ARGB_8888);
                            Canvas canvas = new Canvas(opaque);
                            canvas.drawColor(Color.WHITE);
                            canvas.drawBitmap(jpegInput, 0f, 0f, null);
                            jpegInput.recycle();
                            jpegInput = opaque;
                        } catch (OutOfMemoryError ignored) {
                            // Continue encoding jpegInput directly when heap is tight.
                        }
                    }

                    int initCap = (origFileSize > 0L)
                            ? (int) Math.min(origFileSize, 256L * 1024L)
                            : 65536;
                    ByteArrayOutputStream baos = new ByteArrayOutputStream(Math.max(16384, initCap));
                    boolean compressedOk = jpegInput.compress(Bitmap.CompressFormat.JPEG, quality, baos);
                    jpegInput.recycle();
                    jpegInput = null;
                    if (!compressedOk) {
                        return rawPayload;
                    }
                    if (isCancelled()) {
                        throw new UploadCancelledException();
                    }

                    byte[] compressedBytes = baos.toByteArray();
                    if (compressedBytes.length == 0
                            || (origFileSize > 0L && (long) compressedBytes.length >= origFileSize)) {
                        return rawPayload;
                    }

                    String jpegName = ensureJpegExtension(safeName);
                    return new UploadPayload(
                            compressedBytes,
                            null,
                            compressedBytes.length,
                            jpegName,
                            "image/jpeg");
                } catch (UploadCancelledException uce) {
                    throw uce;
                } catch (Throwable ignored) {
                    return rawPayload;
                } finally {
                    if (decoded != null && !decoded.isRecycled()) {
                        decoded.recycle();
                    }
                    if (transformed != null && !transformed.isRecycled()) {
                        transformed.recycle();
                    }
                    if (jpegInput != null && !jpegInput.isRecycled()) {
                        jpegInput.recycle();
                    }
                }
            }
        }

        private static String deriveChunkEndpointUrl(String rawUploadUrl, String suffix) {
            if (rawUploadUrl == null) {
                return null;
            }
            String trimmed = rawUploadUrl.trim();
            int cut = trimmed.length();
            int qIdx = trimmed.indexOf('?');
            int hIdx = trimmed.indexOf('#');
            if (qIdx >= 0 && qIdx < cut) {
                cut = qIdx;
            }
            if (hIdx >= 0 && hIdx < cut) {
                cut = hIdx;
            }
            String base = trimmed.substring(0, cut);
            while (base.endsWith("/")) {
                base = base.substring(0, base.length() - 1);
            }
            if (!base.endsWith("/api/upload")) {
                return null;
            }
            return base + suffix;
        }

        private static String readResponseBody(HttpURLConnection conn, int code) throws IOException {
            InputStream respIn = (code >= 200 && code < 300)
                    ? conn.getInputStream()
                    : conn.getErrorStream();
            if (respIn == null) {
                return "";
            }
            ByteArrayOutputStream respBuf = new ByteArrayOutputStream();
            try (InputStream rin = respIn) {
                byte[] buf = new byte[8192];
                int n;
                while ((n = rin.read(buf)) != -1) {
                    respBuf.write(buf, 0, n);
                }
            }
            return respBuf.toString("UTF-8");
        }

        private static boolean isRetryableHttpCode(int code) {
            return code == 408 || code == 429 || (code >= 500 && code < 600);
        }

        private boolean sleepBeforeRetry(int attempt) {
            long delayMs = (attempt == 1) ? 600L : 1400L;
            try {
                Thread.sleep(delayMs);
                return !isCancelled();
            } catch (InterruptedException ie) {
                Thread.currentThread().interrupt();
                return false;
            }
        }

        private int uploadChunked(UploadPayload payload, UploadProgressTracker tracker) {
            String chunkBaseUrl = deriveChunkEndpointUrl(uploadUrl, "/chunk");
            String finishUrl = deriveChunkEndpointUrl(uploadUrl, "/finish");
            if (chunkBaseUrl == null || finishUrl == null
                    || !activity.isPairedHostOrigin(chunkBaseUrl)
                    || !activity.isPairedHostOrigin(finishUrl)) {
                return CHUNKED_FALLBACK_SINGLE;
            }

            int chunkSize = NATIVE_UPLOAD_CHUNK_SIZE_BYTES;
            while (payload.totalSize > (long) NATIVE_UPLOAD_MAX_CHUNKS * (long) chunkSize
                    && chunkSize < NATIVE_UPLOAD_MAX_CHUNK_SIZE_BYTES) {
                chunkSize *= 2;
            }
            int totalChunks = (int) ((payload.totalSize + (long) chunkSize - 1L) / (long) chunkSize);
            if (totalChunks <= 0 || totalChunks > NATIVE_UPLOAD_MAX_CHUNKS) {
                return CHUNKED_FALLBACK_SINGLE;
            }

            String uploadId = "and_"
                    + Long.toString(System.currentTimeMillis(), 36)
                    + "_"
                    + UUID.randomUUID().toString().replace("-", "").substring(0, 12);

            tracker.emitStage("uploading", 0L, payload.totalSize);

            ContentResolver cr = activity.getContentResolver();
            byte[] chunkBuf = new byte[chunkSize];
            long uploadedBase = 0L;

            try (InputStream in = payload.openStream(cr)) {
                for (int chunkIndex = 0; chunkIndex < totalChunks; chunkIndex++) {
                    if (isCancelled()) {
                        return CHUNKED_CANCELLED;
                    }
                    int expectedLen = (int) Math.min((long) chunkSize, payload.totalSize - uploadedBase);
                    int chunkLen = 0;
                    while (chunkLen < expectedLen) {
                        if (isCancelled()) {
                            return CHUNKED_CANCELLED;
                        }
                        int r = in.read(chunkBuf, chunkLen, expectedLen - chunkLen);
                        if (r == -1) {
                            break;
                        }
                        chunkLen += r;
                    }
                    if (chunkLen != expectedLen) {
                        if (chunkIndex == 0) {
                            return CHUNKED_FALLBACK_SINGLE;
                        }
                        lastChunkedError = "读取原图分片长度不一致";
                        return CHUNKED_FAILED;
                    }

                    String chunkUrl = Uri.parse(chunkBaseUrl).buildUpon()
                            .appendQueryParameter("upload_id", uploadId)
                            .appendQueryParameter("chunk_index", String.valueOf(chunkIndex))
                            .appendQueryParameter("total_chunks", String.valueOf(totalChunks))
                            .build()
                            .toString();

                    final int maxAttempts = 3;
                    boolean chunkDone = false;
                    String chunkErr = "分片上传失败";

                    for (int attempt = 1; attempt <= maxAttempts; attempt++) {
                        if (isCancelled()) {
                            return CHUNKED_CANCELLED;
                        }
                        HttpURLConnection conn = null;
                        boolean keepAliveSafe = false;
                        try {
                            conn = (HttpURLConnection) new URL(chunkUrl).openConnection();
                            conn.setInstanceFollowRedirects(false);
                            conn.setDoOutput(true);
                            conn.setUseCaches(false);
                            conn.setRequestMethod("POST");
                            conn.setConnectTimeout(20000);
                            conn.setReadTimeout(90000);
                            if (attempt > 1) {
                                conn.setRequestProperty("Connection", "close");
                            }
                            conn.setRequestProperty("Accept", "application/json");
                            conn.setRequestProperty("Content-Type", "application/octet-stream");
                            if (token != null && !token.isEmpty()) {
                                conn.setRequestProperty("Authorization", "Bearer " + token);
                            }
                            conn.setFixedLengthStreamingMode(chunkLen);

                            activeConn.set(conn);
                            if (isCancelled()) {
                                throw new UploadCancelledException();
                            }

                            try (OutputStream out = conn.getOutputStream()) {
                                int off = 0;
                                while (off < chunkLen) {
                                    if (isCancelled()) {
                                        throw new UploadCancelledException();
                                    }
                                    int slice = Math.min(NATIVE_UPLOAD_STREAM_BUFFER_BYTES, chunkLen - off);
                                    out.write(chunkBuf, off, slice);
                                    off += slice;
                                    tracker.onBytesWritten(
                                            uploadedBase + off,
                                            payload.totalSize,
                                            slice,
                                            false);
                                }
                                out.flush();
                            }

                            int code = conn.getResponseCode();
                            String body = readResponseBody(conn, code);
                            if (code >= 200 && code < 300) {
                                keepAliveSafe = (attempt == 1 && !isCancelled());
                                chunkDone = true;
                                break;
                            }
                            if (chunkIndex == 0 && code == 404) {
                                return CHUNKED_FALLBACK_SINGLE;
                            }
                            chunkErr = "分片 " + (chunkIndex + 1) + "/" + totalChunks
                                    + " HTTP " + code + (body.isEmpty() ? "" : (": " + body));
                            if (!isRetryableHttpCode(code) || attempt >= maxAttempts) {
                                lastChunkedError = chunkErr;
                                return CHUNKED_FAILED;
                            }
                        } catch (UploadCancelledException uce) {
                            return CHUNKED_CANCELLED;
                        } catch (Throwable t) {
                            if (isCancelled()) {
                                return CHUNKED_CANCELLED;
                            }
                            chunkErr = t.getMessage() != null ? t.getMessage() : t.getClass().getSimpleName();
                            boolean nonRetryable = (t instanceof SecurityException)
                                    || (t instanceof IllegalArgumentException);
                            if (nonRetryable || attempt >= maxAttempts) {
                                lastChunkedError = chunkErr;
                                return CHUNKED_FAILED;
                            }
                        } finally {
                            activeConn.compareAndSet(conn, null);
                            if (conn != null && !keepAliveSafe) {
                                try {
                                    conn.disconnect();
                                } catch (Throwable ignored) {
                                }
                            }
                        }
                        if (!sleepBeforeRetry(attempt)) {
                            return CHUNKED_CANCELLED;
                        }
                    }

                    if (!chunkDone) {
                        lastChunkedError = chunkErr;
                        return CHUNKED_FAILED;
                    }
                    uploadedBase += chunkLen;
                    if (chunkIndex == totalChunks - 1) {
                        tracker.onBytesWritten(uploadedBase, payload.totalSize, 0, true);
                    }
                }
            } catch (Throwable t) {
                if (isCancelled()) {
                    return CHUNKED_CANCELLED;
                }
                lastChunkedError = t.getMessage() != null ? t.getMessage() : t.getClass().getSimpleName();
                return CHUNKED_FAILED;
            }

            if (isCancelled()) {
                return CHUNKED_CANCELLED;
            }

            tracker.emitStage("finishing", payload.totalSize, payload.totalSize);

            byte[] finishBytes;
            try {
                JSONObject finishObj = new JSONObject();
                finishObj.put("upload_id", uploadId);
                finishObj.put("filename", payload.filename);
                finishObj.put("total_chunks", totalChunks);
                finishObj.put("total_size", payload.totalSize);
                finishBytes = finishObj.toString().getBytes(StandardCharsets.UTF_8);
            } catch (Throwable t) {
                lastChunkedError = "构建合并请求失败";
                return CHUNKED_FAILED;
            }

            final int maxFinishAttempts = 3;
            String finishErr = "合并分片失败";
            for (int attempt = 1; attempt <= maxFinishAttempts; attempt++) {
                if (isCancelled()) {
                    return CHUNKED_CANCELLED;
                }
                HttpURLConnection conn = null;
                boolean keepAliveSafe = false;
                try {
                    conn = (HttpURLConnection) new URL(finishUrl).openConnection();
                    conn.setInstanceFollowRedirects(false);
                    conn.setDoOutput(true);
                    conn.setUseCaches(false);
                    conn.setRequestMethod("POST");
                    conn.setConnectTimeout(20000);
                    conn.setReadTimeout(120000);
                    if (attempt > 1) {
                        conn.setRequestProperty("Connection", "close");
                    }
                    conn.setRequestProperty("Accept", "application/json");
                    conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                    if (token != null && !token.isEmpty()) {
                        conn.setRequestProperty("Authorization", "Bearer " + token);
                    }
                    conn.setFixedLengthStreamingMode(finishBytes.length);

                    activeConn.set(conn);
                    if (isCancelled()) {
                        throw new UploadCancelledException();
                    }

                    try (OutputStream out = conn.getOutputStream()) {
                        out.write(finishBytes);
                        out.flush();
                    }

                    int code = conn.getResponseCode();
                    String body = readResponseBody(conn, code);
                    if (code >= 200 && code < 300) {
                        keepAliveSafe = (attempt == 1 && !isCancelled());
                        deliverDoneOnce(body, "");
                        return CHUNKED_DONE;
                    }
                    finishErr = "HTTP " + code + (body.isEmpty() ? "" : (": " + body));
                    if (!isRetryableHttpCode(code) || attempt >= maxFinishAttempts) {
                        lastChunkedError = finishErr;
                        return CHUNKED_FAILED;
                    }
                } catch (UploadCancelledException uce) {
                    return CHUNKED_CANCELLED;
                } catch (Throwable t) {
                    if (isCancelled()) {
                        return CHUNKED_CANCELLED;
                    }
                    finishErr = t.getMessage() != null ? t.getMessage() : t.getClass().getSimpleName();
                    boolean nonRetryable = (t instanceof SecurityException)
                            || (t instanceof IllegalArgumentException);
                    if (nonRetryable || attempt >= maxFinishAttempts) {
                        lastChunkedError = finishErr;
                        return CHUNKED_FAILED;
                    }
                } finally {
                    activeConn.compareAndSet(conn, null);
                    if (conn != null && !keepAliveSafe) {
                        try {
                            conn.disconnect();
                        } catch (Throwable ignored) {
                        }
                    }
                }
                if (!sleepBeforeRetry(attempt)) {
                    return CHUNKED_CANCELLED;
                }
            }

            lastChunkedError = finishErr;
            return CHUNKED_FAILED;
        }

        private void uploadSingleMultipart(UploadPayload payload, UploadProgressTracker tracker) {
            final int maxAttempts = 3;
            String lastErr = "上传失败";
            ContentResolver cr = activity.getContentResolver();

            for (int attempt = 1; attempt <= maxAttempts; attempt++) {
                if (isCancelled()) {
                    deliverDoneOnce("", NATIVE_UPLOAD_CANCELLED_ERROR);
                    return;
                }
                tracker.emitStage("uploading", 0L, Math.max(0L, payload.totalSize));

                HttpURLConnection conn = null;
                boolean keepAliveSafe = false;
                try {
                    String boundary = "----AgyMobileBoundary" + System.currentTimeMillis() + "_" + attempt;
                    byte[] headerBytes = (
                            "--" + boundary + "\r\n"
                                    + "Content-Disposition: form-data; name=\"file\"; filename=\"" + payload.filename + "\"\r\n"
                                    + "Content-Type: " + payload.mime + "\r\n\r\n"
                    ).getBytes(StandardCharsets.UTF_8);
                    byte[] footerBytes = ("\r\n--" + boundary + "--\r\n").getBytes(StandardCharsets.UTF_8);

                    conn = (HttpURLConnection) new URL(uploadUrl).openConnection();
                    conn.setInstanceFollowRedirects(false);
                    conn.setDoOutput(true);
                    conn.setUseCaches(false);
                    conn.setRequestMethod("POST");
                    conn.setConnectTimeout(20000);
                    conn.setReadTimeout(120000);
                    if (attempt > 1) {
                        conn.setRequestProperty("Connection", "close");
                    }
                    conn.setRequestProperty("Accept", "application/json");
                    conn.setRequestProperty("Content-Type", "multipart/form-data; boundary=" + boundary);
                    if (token != null && !token.isEmpty()) {
                        conn.setRequestProperty("Authorization", "Bearer " + token);
                    }

                    long totalHttpLen = (payload.totalSize >= 0L)
                            ? ((long) headerBytes.length + payload.totalSize + (long) footerBytes.length)
                            : -1L;
                    if (totalHttpLen >= 0L) {
                        conn.setFixedLengthStreamingMode(totalHttpLen);
                    } else {
                        conn.setChunkedStreamingMode(65536);
                    }

                    activeConn.set(conn);
                    if (isCancelled()) {
                        throw new UploadCancelledException();
                    }

                    long sentPayloadBytes = 0L;
                    try (InputStream in = payload.openStream(cr);
                         OutputStream out = conn.getOutputStream()) {
                        out.write(headerBytes);
                        byte[] buf = new byte[NATIVE_UPLOAD_STREAM_BUFFER_BYTES];
                        int n;
                        while ((n = in.read(buf)) != -1) {
                            if (isCancelled()) {
                                throw new UploadCancelledException();
                            }
                            out.write(buf, 0, n);
                            sentPayloadBytes += n;
                            tracker.onBytesWritten(
                                    sentPayloadBytes,
                                    Math.max(0L, payload.totalSize),
                                    n,
                                    false);
                        }
                        if (isCancelled()) {
                            throw new UploadCancelledException();
                        }
                        out.write(footerBytes);
                        out.flush();
                    }

                    tracker.onBytesWritten(
                            sentPayloadBytes,
                            payload.totalSize > 0L ? payload.totalSize : sentPayloadBytes,
                            0,
                            true);

                    int code = conn.getResponseCode();
                    String body = readResponseBody(conn, code);
                    if (code >= 200 && code < 300) {
                        keepAliveSafe = (attempt == 1 && !isCancelled());
                        deliverDoneOnce(body, "");
                        return;
                    }
                    lastErr = "HTTP " + code + (body.isEmpty() ? "" : (": " + body));
                    if (!isRetryableHttpCode(code) || attempt >= maxAttempts) {
                        deliverDoneOnce("", lastErr);
                        return;
                    }
                } catch (UploadCancelledException uce) {
                    deliverDoneOnce("", NATIVE_UPLOAD_CANCELLED_ERROR);
                    return;
                } catch (Throwable t) {
                    if (isCancelled()) {
                        deliverDoneOnce("", NATIVE_UPLOAD_CANCELLED_ERROR);
                        return;
                    }
                    lastErr = t.getMessage() != null ? t.getMessage() : t.getClass().getSimpleName();
                    boolean nonRetryable = (t instanceof SecurityException)
                            || (t instanceof IllegalArgumentException);
                    if (nonRetryable || attempt >= maxAttempts) {
                        deliverDoneOnce("", lastErr);
                        return;
                    }
                } finally {
                    activeConn.compareAndSet(conn, null);
                    if (conn != null && !keepAliveSafe) {
                        try {
                            conn.disconnect();
                        } catch (Throwable ignored) {
                        }
                    }
                }
                if (!sleepBeforeRetry(attempt)) {
                    deliverDoneOnce("", NATIVE_UPLOAD_CANCELLED_ERROR);
                    return;
                }
            }
            deliverDoneOnce("", lastErr);
        }

        @Override
        public void run() {
            workerThread.set(Thread.currentThread());
            try {
                if (isCancelled()) {
                    deliverDoneOnce("", NATIVE_UPLOAD_CANCELLED_ERROR);
                    return;
                }
                Uri contentUri = ContentUris.withAppendedId(
                        MediaStore.Images.Media.EXTERNAL_CONTENT_URI, mediaId);
                String safeName = (filename == null || filename.trim().isEmpty())
                        ? ("IMG_" + mediaId + ".jpg")
                        : filename.trim().replace("\"", "_").replace("\r", "").replace("\n", "");
                String mime = activity.getContentResolver().getType(contentUri);
                if (mime == null || mime.trim().isEmpty()) {
                    mime = activity.guessMimeType(safeName);
                }
                long origFileLen = resolveContentLength(contentUri);

                UploadProgressTracker tracker = new UploadProgressTracker(this);
                UploadPayload payload = prepareUploadPayload(
                        contentUri, safeName, mime, origFileLen, tracker);

                if (isCancelled()) {
                    deliverDoneOnce("", NATIVE_UPLOAD_CANCELLED_ERROR);
                    return;
                }

                if (useChunked && payload.totalSize > NATIVE_UPLOAD_CHUNK_THRESHOLD_BYTES) {
                    int outcome = uploadChunked(payload, tracker);
                    if (outcome == CHUNKED_DONE) {
                        return;
                    }
                    if (outcome == CHUNKED_CANCELLED) {
                        deliverDoneOnce("", NATIVE_UPLOAD_CANCELLED_ERROR);
                        return;
                    }
                    if (outcome == CHUNKED_FAILED) {
                        deliverDoneOnce("", lastChunkedError);
                        return;
                    }
                    // CHUNKED_FALLBACK_SINGLE falls through cleanly to single-POST below.
                }

                uploadSingleMultipart(payload, tracker);
            } catch (UploadCancelledException uce) {
                deliverDoneOnce("", NATIVE_UPLOAD_CANCELLED_ERROR);
            } catch (Throwable t) {
                if (isCancelled()) {
                    deliverDoneOnce("", NATIVE_UPLOAD_CANCELLED_ERROR);
                } else {
                    String msg = t.getMessage() != null ? t.getMessage() : t.getClass().getSimpleName();
                    deliverDoneOnce("", msg);
                }
            } finally {
                workerThread.compareAndSet(Thread.currentThread(), null);
                activity.activeMediaUploads.remove(mapKey, this);
            }
        }
    }

    private void launchQrScannerWithPermission() {
        if (checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
            startQrScannerActivity();
        } else {
            requestPermissions(new String[]{Manifest.permission.CAMERA}, CAMERA_PERMISSION_REQUEST_CODE);
        }
    }

    private void startQrScannerActivity() {
        try {
            Intent intent = new Intent(this, QrScannerActivity.class);
            startActivityForResult(intent, QR_SCAN_REQUEST_CODE);
        } catch (Exception e) {
            Toast.makeText(this, "无法启动扫码器：" + e.getMessage(), Toast.LENGTH_SHORT).show();
        }
    }

    private void handlePairIntent(Intent intent) {
        if (intent == null || !Intent.ACTION_VIEW.equals(intent.getAction())) {
            return;
        }
        Uri uri = intent.getData();
        if (uri == null) {
            return;
        }
        if ("agylink".equalsIgnoreCase(uri.getScheme())
                && "pair".equalsIgnoreCase(uri.getHost())) {
            handlePairUri(uri.toString());
        }
    }

    private void handlePairUri(String uriStr) {
        if (uriStr == null || uriStr.isEmpty()) {
            return;
        }
        synchronized (this) {
            pendingPairUri = uriStr;
        }
        mainHandler.post(() -> {
            if (inOfficialWebMode) {
                exitOfficialWeb();
                return;
            }
            if (localPageLoaded && webView != null) {
                String consumed = consumePendingPairUri();
                if (consumed != null && !consumed.isEmpty()) {
                    deliverPairUriToWeb(consumed);
                }
            }
        });
    }

    private synchronized String consumePendingPairUri() {
        String uri = pendingPairUri;
        pendingPairUri = null;
        return uri;
    }

    private void deliverPairUriToWeb(String uriStr) {
        if (webView == null || uriStr == null || uriStr.isEmpty()) {
            return;
        }
        String quoted = JSONObject.quote(uriStr);
        String js = "if (typeof window.__onAndroidPairUri === 'function') {"
                + "window.__onAndroidPairUri(" + quoted + ");"
                + "}";
        webView.evaluateJavascript(js, null);
    }

    @SuppressLint("ClickableViewAccessibility")
    private TextView buildBackToLocalPill() {
        TextView pill = new TextView(this);
        pill.setText(getString(R.string.back_to_local));
        pill.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13f);
        pill.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        pill.setPadding(dpToPx(14), dpToPx(8), dpToPx(14), dpToPx(8));
        pill.setElevation(dpToPx(6));
        pill.setVisibility(View.GONE);

        FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT,
                Gravity.TOP | Gravity.END);
        lp.topMargin = dpToPx(42);
        lp.rightMargin = dpToPx(12);
        pill.setLayoutParams(lp);

        final float dragThresholdPx = dpToPx(8);
        pill.setOnTouchListener(new PillDragTouchListener(this, dragThresholdPx));

        return pill;
    }

    private static final class PillDragTouchListener implements View.OnTouchListener {
        private final MainActivity activity;
        private final float dragThresholdPx;
        private float downRawX;
        private float downRawY;
        private float startTx;
        private float startTy;
        private boolean dragged;

        PillDragTouchListener(MainActivity activity, float dragThresholdPx) {
            this.activity = activity;
            this.dragThresholdPx = dragThresholdPx;
        }

        @SuppressLint("ClickableViewAccessibility")
        @Override
        public boolean onTouch(View v, MotionEvent event) {
            switch (event.getActionMasked()) {
                case MotionEvent.ACTION_DOWN:
                    downRawX = event.getRawX();
                    downRawY = event.getRawY();
                    startTx = v.getTranslationX();
                    startTy = v.getTranslationY();
                    dragged = false;
                    v.setAlpha(0.82f);
                    return true;
                case MotionEvent.ACTION_MOVE:
                    float dx = event.getRawX() - downRawX;
                    float dy = event.getRawY() - downRawY;
                    if (Math.hypot(dx, dy) > dragThresholdPx) {
                        dragged = true;
                    }
                    if (dragged) {
                        v.setTranslationX(startTx + dx);
                        v.setTranslationY(startTy + dy);
                    }
                    return true;
                case MotionEvent.ACTION_UP:
                    v.setAlpha(1f);
                    if (!dragged) {
                        activity.performHaptic("light");
                        activity.exitOfficialWeb();
                    }
                    return true;
                case MotionEvent.ACTION_CANCEL:
                    v.setAlpha(1f);
                    return true;
                default:
                    return false;
            }
        }
    }

    private void styleBackToLocalPill(boolean isDark) {
        if (backToLocalPill == null) {
            return;
        }
        GradientDrawable bg = new GradientDrawable();
        bg.setShape(GradientDrawable.RECTANGLE);
        bg.setCornerRadius(dpToPx(999));
        if (isDark) {
            bg.setColor(0xF21E1F20);
            bg.setStroke(dpToPx(1), 0xFF3C4043);
            backToLocalPill.setTextColor(0xFFA8C7FA);
        } else {
            bg.setColor(0xF2F0F4F9);
            bg.setStroke(dpToPx(1), 0xFFDFE3EB);
            backToLocalPill.setTextColor(0xFF0B57D0);
        }
        backToLocalPill.setBackground(bg);
    }

    private void updatePillPositionForInsets() {
        if (backToLocalPill == null) {
            return;
        }
        ViewGroup.LayoutParams rawLp = backToLocalPill.getLayoutParams();
        if (rawLp instanceof FrameLayout.LayoutParams) {
            FrameLayout.LayoutParams lp = (FrameLayout.LayoutParams) rawLp;
            int desiredTop = lastTopPx + dpToPx(10);
            if (lp.topMargin != desiredTop) {
                lp.topMargin = desiredTop;
                backToLocalPill.setLayoutParams(lp);
            }
        }
    }

    private void enterOfficialWeb() {
        if (webView == null) {
            return;
        }
        WebView official = ensureOfficialWebView();
        inOfficialWebMode = true;

        webView.setVisibility(View.GONE);
        webView.onPause();

        official.setVisibility(View.VISIBLE);
        official.onResume();
        applyWebViewInsetsOrPadding(false);

        if (backToLocalPill != null) {
            backToLocalPill.setTranslationX(0f);
            backToLocalPill.setTranslationY(0f);
            updatePillPositionForInsets();
            backToLocalPill.setAlpha(0f);
            backToLocalPill.setVisibility(View.VISIBLE);
            backToLocalPill.animate().alpha(1f).setDuration(200).start();
        }
        String currentUrl = official.getUrl();
        if (currentUrl == null || currentUrl.isEmpty() || !currentUrl.toLowerCase().startsWith("https://")) {
            official.loadUrl(OFFICIAL_WEB_URL);
        }
    }

    private void exitOfficialWeb() {
        if (webView == null) {
            return;
        }
        inOfficialWebMode = false;

        if (backToLocalPill != null) {
            backToLocalPill.setVisibility(View.GONE);
        }
        if (officialWebView != null) {
            officialWebView.setVisibility(View.GONE);
            officialWebView.onPause();
        }

        webView.setVisibility(View.VISIBLE);
        webView.onResume();
        applyWebViewInsetsOrPadding(true);

        if (localPageLoaded) {
            String pending = consumePendingPairUri();
            if (pending != null && !pending.isEmpty()) {
                deliverPairUriToWeb(pending);
            }
        }
    }

    private void performHaptic(String kind) {
        if (hapticExecutor.isShutdown()) {
            return;
        }
        final String reqKind = kind;
        try {
            hapticExecutor.execute(() -> performHapticInternal(reqKind));
        } catch (Throwable ignored) {
        }
    }

    @SuppressWarnings("deprecation")
    private void performHapticInternal(String kind) {
        try {
            if (!vibratorResolved) {
                vibratorResolved = true;
                Vibrator v;
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                    VibratorManager vm = (VibratorManager) getSystemService(Context.VIBRATOR_MANAGER_SERVICE);
                    v = vm != null ? vm.getDefaultVibrator() : null;
                } else {
                    v = (Vibrator) getSystemService(Context.VIBRATOR_SERVICE);
                }
                cachedVibrator = (v != null && v.hasVibrator()) ? v : null;
            }
            Vibrator vibrator = cachedVibrator;
            if (vibrator == null) {
                return;
            }

            String k = kind == null ? "light" : kind.trim().toLowerCase();
            if ("success".equals(k)) {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    vibrator.vibrate(VibrationEffect.createPredefined(VibrationEffect.EFFECT_DOUBLE_CLICK));
                } else {
                    vibrator.vibrate(VibrationEffect.createWaveform(
                            new long[]{0, 14, 38, 22},
                            new int[]{0, 100, 0, 170},
                            -1));
                }
            } else if ("error".equals(k)) {
                vibrator.vibrate(VibrationEffect.createWaveform(
                        new long[]{0, 24, 42, 24},
                        new int[]{0, 170, 0, 170},
                        -1));
            } else if ("medium".equals(k) || "heavy".equals(k)) {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    vibrator.vibrate(VibrationEffect.createPredefined(VibrationEffect.EFFECT_CLICK));
                } else {
                    vibrator.vibrate(VibrationEffect.createOneShot(18, 120));
                }
            } else {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    vibrator.vibrate(VibrationEffect.createPredefined(VibrationEffect.EFFECT_TICK));
                } else {
                    vibrator.vibrate(VibrationEffect.createOneShot(10, 60));
                }
            }
        } catch (Exception ignored) {
            // Device may restrict or lack vibration hardware.
        }
    }

    private void enqueueDownload(String url, String filename) {
        enqueueDownloadWithOptions(url, filename, "Antigravity", false);
    }

    private boolean launchSafSave(String url, String safeName) {
        try {
            pendingSaveUrl = url;
            pendingSaveFilename = safeName;
            Intent intent = new Intent(Intent.ACTION_CREATE_DOCUMENT);
            intent.addCategory(Intent.CATEGORY_OPENABLE);
            intent.setType(guessMimeType(safeName));
            intent.putExtra(Intent.EXTRA_TITLE, safeName);
            startActivityForResult(intent, SAVE_FILE_REQUEST_CODE);
            return true;
        } catch (Exception e) {
            pendingSaveUrl = null;
            pendingSaveFilename = null;
            return false;
        }
    }

    @SuppressWarnings("deprecation")
    private void enqueueDownloadWithOptions(String url, String filename, String subdir, boolean askFolder) {
        if (url == null || !(url.startsWith("http://") || url.startsWith("https://"))) {
            Toast.makeText(this, "不支持的下载链接", Toast.LENGTH_SHORT).show();
            return;
        }
        String safeName = sanitizeFilename(filename, url);

        if (askFolder) {
            if (launchSafSave(url, safeName)) {
                return;
            }
            Toast.makeText(this, "无法打开文件夹选择器，改为默认下载", Toast.LENGTH_SHORT).show();
        }

        // On Android 8-9 (API 26-28), DownloadManager.setDestinationInExternalPublicDir requires
        // WRITE_EXTERNAL_STORAGE at runtime. Fall back cleanly to SAF when not granted.
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q
                && checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE)
                != PackageManager.PERMISSION_GRANTED) {
            if (launchSafSave(url, safeName)) {
                return;
            }
            Toast.makeText(this, "缺少存储权限且无法打开系统保存器", Toast.LENGTH_LONG).show();
            return;
        }

        String cleanSub = sanitizeSubdir(subdir);
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q && !cleanSub.isEmpty()) {
            try {
                File dlRoot = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS);
                File targetDir = new File(dlRoot, cleanSub);
                if (!targetDir.exists() && !targetDir.mkdirs()) {
                    cleanSub = cleanSub.replace('/', '_');
                }
            } catch (Exception ignored) {
                cleanSub = cleanSub.replace('/', '_');
            }
        }

        DownloadManager dm = (DownloadManager) getSystemService(Context.DOWNLOAD_SERVICE);
        if (dm == null) {
            if (launchSafSave(url, safeName)) {
                return;
            }
            Toast.makeText(this, "系统下载服务不可用", Toast.LENGTH_SHORT).show();
            return;
        }

        String usedSub = cleanSub;
        String relDest = usedSub.isEmpty() ? safeName : (usedSub + "/" + safeName);
        try {
            enqueueDownloadRequest(dm, url, safeName, relDest);
            String folderDisp = usedSub.isEmpty() ? "Download/" : ("Download/" + usedSub + "/");
            Toast.makeText(this, "开始下载到 " + folderDisp + safeName, Toast.LENGTH_SHORT).show();
        } catch (Exception firstErr) {
            // Some Android 10+ OEM ROMs reject multi-segment subdirs under Downloads; retry flattened.
            if (usedSub.contains("/")) {
                String flatSub = usedSub.replace('/', '_');
                String flatDest = flatSub.isEmpty() ? safeName : (flatSub + "/" + safeName);
                try {
                    enqueueDownloadRequest(dm, url, safeName, flatDest);
                    String folderDisp = flatSub.isEmpty() ? "Download/" : ("Download/" + flatSub + "/");
                    Toast.makeText(this, "开始下载到 " + folderDisp + safeName, Toast.LENGTH_SHORT).show();
                    return;
                } catch (Exception ignored) {
                    // Fall through to SAF fallback below
                }
            }
            if (launchSafSave(url, safeName)) {
                return;
            }
            Toast.makeText(this, "下载失败：" + firstErr.getMessage(), Toast.LENGTH_SHORT).show();
        }
    }

    private void enqueueDownloadRequest(DownloadManager dm, String url, String safeName, String relDest) {
        DownloadManager.Request req = new DownloadManager.Request(Uri.parse(url));
        req.setTitle(safeName);
        req.setDescription("Antigravity");
        req.setNotificationVisibility(
                DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
        req.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, relDest);

        String cookies = CookieManager.getInstance().getCookie(url);
        if (cookies != null && !cookies.isEmpty()) {
            req.addRequestHeader("Cookie", cookies);
        }
        dm.enqueue(req);
    }

    private String sanitizeSubdir(String raw) {
        if (raw == null) {
            return "";
        }
        String s = raw.trim().replace('\\', '/');
        String[] rawParts = s.split("/");
        StringBuilder sb = new StringBuilder();
        for (String part : rawParts) {
            String clean = part.trim().replaceAll("[<>:\"|?*\\r\\n\\u0000]+", "_");
            while (clean.startsWith(".")) {
                clean = clean.substring(1);
            }
            while (clean.endsWith(".")) {
                clean = clean.substring(0, clean.length() - 1);
            }
            clean = clean.trim();
            if (clean.isEmpty() || ".".equals(clean) || "..".equals(clean)) {
                continue;
            }
            if (clean.length() > 48) {
                clean = clean.substring(0, 48);
            }
            if (sb.length() > 0) {
                sb.append('/');
            }
            sb.append(clean);
        }
        return sb.toString();
    }

    private String guessMimeType(String filename) {
        int dot = filename.lastIndexOf('.');
        if (dot > 0 && dot < filename.length() - 1) {
            String ext = filename.substring(dot + 1).toLowerCase();
            String mime = MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext);
            if (mime != null && !mime.isEmpty()) {
                return mime;
            }
        }
        return "application/octet-stream";
    }

    private static final class SaveFileWorker implements Runnable {
        private final MainActivity activity;
        private final String srcUrl;
        private final Uri destUri;
        private final String filename;

        SaveFileWorker(MainActivity activity, String srcUrl, Uri destUri, String filename) {
            this.activity = activity;
            this.srcUrl = srcUrl;
            this.destUri = destUri;
            this.filename = filename;
        }

        @Override
        public void run() {
            HttpURLConnection conn = null;
            try {
                conn = (HttpURLConnection) new URL(srcUrl).openConnection();
                conn.setConnectTimeout(15000);
                conn.setReadTimeout(60000);
                conn.setInstanceFollowRedirects(false);
                int code = conn.getResponseCode();
                if (code >= 300 && code < 400) {
                    throw new RuntimeException("已阻止下载重定向 (HTTP " + code + ")");
                }
                if (code < 200 || code >= 300) {
                    throw new RuntimeException("HTTP " + code);
                }
                try (InputStream in = conn.getInputStream();
                     OutputStream out = activity.getContentResolver().openOutputStream(destUri)) {
                    if (out == null) {
                        throw new RuntimeException("无法写入目标文件");
                    }
                    byte[] buf = new byte[16384];
                    int n;
                    while ((n = in.read(buf)) != -1) {
                        out.write(buf, 0, n);
                    }
                    out.flush();
                }
                activity.mainHandler.post(() -> {
                    activity.performHaptic("success");
                    Toast.makeText(activity, "已保存到所选目录：" + filename, Toast.LENGTH_LONG).show();
                });
            } catch (Throwable t) {
                String msg = t.getMessage() != null ? t.getMessage() : t.getClass().getSimpleName();
                activity.mainHandler.post(() ->
                        Toast.makeText(activity, "保存失败：" + msg, Toast.LENGTH_LONG).show());
            } finally {
                if (conn != null) {
                    conn.disconnect();
                }
            }
        }
    }

    private String sanitizeFilename(String filename, String url) {
        String name = filename;
        if (name == null || name.trim().isEmpty()) {
            name = URLUtil.guessFileName(url, null, null);
        }
        if (name == null) {
            name = "download";
        }
        name = name.trim().replaceAll("[\\\\/:*?\"<>|\\r\\n]+", "_");
        while (name.startsWith(".")) {
            name = name.substring(1);
        }
        if (name.isEmpty()) {
            name = "download";
        }
        if (name.length() > 120) {
            int dot = name.lastIndexOf('.');
            if (dot > 0 && name.length() - dot <= 16) {
                String ext = name.substring(dot);
                name = name.substring(0, 120 - ext.length()) + ext;
            } else {
                name = name.substring(0, 120);
            }
        }
        return name;
    }

    @Override
    @SuppressWarnings("deprecation")
    public void onBackPressed() {
        if (inOfficialWebMode) {
            if (officialWebView != null && officialWebView.canGoBack()) {
                officialWebView.goBack();
            } else {
                exitOfficialWeb();
            }
            return;
        }
        if (webView == null) {
            super.onBackPressed();
            return;
        }

        webView.evaluateJavascript(
                "(function(){ return typeof window.__handleAndroidBack === 'function' ? !!window.__handleAndroidBack() : false; })()",
                result -> {
                    if ("true".equals(result)) {
                        return;
                    }
                    if (webView != null && webView.canGoBack()) {
                        webView.goBack();
                    } else {
                        finish();
                    }
                });
    }

    private void clampFloatingSelectionRect(View view, Rect outRect) {
        if (view == null || outRect == null || inOfficialWebMode) {
            return;
        }
        int viewH = view.getHeight();
        if (viewH <= 0) {
            return;
        }
        if (outRect.left == 0 && outRect.top == 0 && outRect.right == 0 && outRect.bottom == 0) {
            return;
        }
        int safeTop = Math.min(viewH / 2, lastTopPx + dpToPx(64));
        int bottomInset = Math.max(lastNavBottomPx, lastImeBottomPx);
        int safeBottom = Math.max(safeTop, viewH - bottomInset);
        if (outRect.top < safeTop) {
            outRect.top = safeTop;
        }
        if (outRect.bottom > safeBottom) {
            outRect.bottom = safeBottom;
        }
        if (outRect.bottom < outRect.top) {
            outRect.bottom = outRect.top;
        }
    }

    private static final class SafeAreaWebView extends WebView {
        private final MainActivity activity;

        SafeAreaWebView(MainActivity activity) {
            super(activity);
            this.activity = activity;
        }

        @Override
        public ActionMode startActionMode(ActionMode.Callback callback, int type) {
            if (type == ActionMode.TYPE_FLOATING && callback instanceof ActionMode.Callback2) {
                return super.startActionMode(
                        new SafeAreaActionModeCallback2((ActionMode.Callback2) callback, activity),
                        type);
            }
            return super.startActionMode(callback, type);
        }
    }

    private static final class SafeAreaActionModeCallback2 extends ActionMode.Callback2 {
        private final ActionMode.Callback2 delegate;
        private final MainActivity activity;

        SafeAreaActionModeCallback2(ActionMode.Callback2 delegate, MainActivity activity) {
            this.delegate = delegate;
            this.activity = activity;
        }

        @Override
        public boolean onCreateActionMode(ActionMode mode, Menu menu) {
            return delegate.onCreateActionMode(mode, menu);
        }

        @Override
        public boolean onPrepareActionMode(ActionMode mode, Menu menu) {
            return delegate.onPrepareActionMode(mode, menu);
        }

        @Override
        public boolean onActionItemClicked(ActionMode mode, MenuItem item) {
            return delegate.onActionItemClicked(mode, item);
        }

        @Override
        public void onDestroyActionMode(ActionMode mode) {
            delegate.onDestroyActionMode(mode);
        }

        @Override
        public void onGetContentRect(ActionMode mode, View view, Rect outRect) {
            delegate.onGetContentRect(mode, view, outRect);
            activity.clampFloatingSelectionRect(view, outRect);
        }
    }

    private int dpToPx(int dp) {
        return Math.round(dp * getResources().getDisplayMetrics().density);
    }

    private boolean isBridgeCallAllowed() {
        return !inOfficialWebMode && localOriginActive;
    }

    private static String extractOrigin(String rawUrl) {
        if (rawUrl == null || rawUrl.trim().isEmpty()) {
            return null;
        }
        try {
            Uri u = Uri.parse(rawUrl.trim());
            if (u == null) {
                return null;
            }
            String scheme = u.getScheme();
            String host = u.getHost();
            if (scheme == null || host == null || host.isEmpty()) {
                return null;
            }
            String lowerScheme = scheme.toLowerCase();
            if (!"http".equals(lowerScheme) && !"https".equals(lowerScheme)) {
                return null;
            }
            int port = u.getPort();
            if (port == -1) {
                port = "https".equals(lowerScheme) ? 443 : 80;
            }
            return lowerScheme + "://" + host.toLowerCase() + ":" + port;
        } catch (Exception ignored) {
            return null;
        }
    }

    private void invalidatePairedHostOriginsCache() {
        synchronized (pairedOriginsLock) {
            cachedPairedConfigRaw = null;
            cachedPairedOrigins = Collections.emptySet();
        }
    }

    private Set<String> getPairedHostOrigins() {
        SharedPreferences prefs = getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE);
        String raw = prefs.getString(KEY_CONFIG_JSON, "");
        if (raw == null) {
            raw = "";
        }
        synchronized (pairedOriginsLock) {
            if (raw.equals(cachedPairedConfigRaw) && cachedPairedOrigins != null) {
                return cachedPairedOrigins;
            }
            if (raw.trim().isEmpty()) {
                cachedPairedOrigins = Collections.emptySet();
                cachedPairedConfigRaw = raw;
                return cachedPairedOrigins;
            }
            Set<String> origins = new HashSet<>();
            try {
                JSONObject cfg = new JSONObject(raw);
                JSONArray hosts = cfg.optJSONArray("hosts");
                if (hosts != null) {
                    for (int i = 0; i < hosts.length(); i++) {
                        JSONObject h = hosts.optJSONObject(i);
                        if (h != null) {
                            String hostOrigin = extractOrigin(h.optString("url", ""));
                            if (hostOrigin != null) {
                                origins.add(hostOrigin);
                            }
                        }
                    }
                }
                String legacyUrl = cfg.optString("serverUrl", "");
                if (!legacyUrl.isEmpty()) {
                    String legOrigin = extractOrigin(legacyUrl);
                    if (legOrigin != null) {
                        origins.add(legOrigin);
                    }
                }
            } catch (Exception ignored) {
                return Collections.emptySet();
            }
            Set<String> immutable = Collections.unmodifiableSet(origins);
            cachedPairedOrigins = immutable;
            cachedPairedConfigRaw = raw;
            return immutable;
        }
    }

    private boolean isPairedHostOrigin(String targetUrl) {
        String targetOrigin = extractOrigin(targetUrl);
        if (targetOrigin == null) {
            return false;
        }
        return getPairedHostOrigins().contains(targetOrigin);
    }

    private void emitUpdateEvent(JSONObject payload) {
        if (payload == null) {
            return;
        }
        final String json = payload.toString();
        mainHandler.post(() -> {
            if (webView == null || inOfficialWebMode || isDestroyed()) {
                return;
            }
            webView.evaluateJavascript(
                    "window.__agyUpdateEvent && window.__agyUpdateEvent(" + json + ");",
                    null);
        });
    }

    private void emitUpdateStage(String stage, String message) {
        try {
            JSONObject payload = new JSONObject();
            payload.put("stage", stage);
            if (message != null && !message.isEmpty()) {
                payload.put("message", message);
            }
            emitUpdateEvent(payload);
        } catch (Throwable ignored) {
        }
    }

    private void emitUpdateProgress(long bytes, long total) {
        try {
            JSONObject payload = new JSONObject();
            payload.put("stage", "downloading");
            payload.put("bytes", Math.max(0L, bytes));
            long safeTotal = Math.max(0L, total);
            payload.put("total", safeTotal);
            int percent = safeTotal > 0L
                    ? (int) Math.min(100L, Math.max(0L, (bytes * 100L) / safeTotal))
                    : 0;
            payload.put("percent", percent);
            emitUpdateEvent(payload);
        } catch (Throwable ignored) {
        }
    }

    @SuppressWarnings("deprecation")
    private PackageInfo getSelfPackageInfo() throws PackageManager.NameNotFoundException {
        PackageManager pm = getPackageManager();
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            return pm.getPackageInfo(getPackageName(), PackageManager.PackageInfoFlags.of(0L));
        }
        return pm.getPackageInfo(getPackageName(), 0);
    }

    @SuppressWarnings("deprecation")
    private PackageInfo parseApkArchiveInfo(String archivePath) {
        PackageManager pm = getPackageManager();
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            return pm.getPackageArchiveInfo(archivePath, PackageManager.PackageInfoFlags.of(0L));
        }
        return pm.getPackageArchiveInfo(archivePath, 0);
    }

    @SuppressWarnings("deprecation")
    private String getAppVersionInfoJson() {
        JSONObject out = new JSONObject();
        try {
            long versionCode = 0L;
            String versionName = APP_VERSION_NAME;
            try {
                PackageInfo info = getSelfPackageInfo();
                if (info != null) {
                    versionCode = Build.VERSION.SDK_INT >= 28
                            ? info.getLongVersionCode()
                            : (long) info.versionCode;
                    if (info.versionName != null && !info.versionName.trim().isEmpty()) {
                        versionName = info.versionName;
                    }
                }
            } catch (Throwable ignored) {
            }
            boolean canInstall = false;
            try {
                canInstall = getPackageManager().canRequestPackageInstalls();
            } catch (Throwable ignored) {
            }
            boolean hasPending = false;
            String apkName = pendingInstallApkName;
            if (apkName != null && !apkName.isEmpty()) {
                File f = new File(ApkUpdateProvider.getUpdatesDir(this), apkName);
                if (f.isFile()) {
                    hasPending = true;
                } else {
                    pendingInstallApkName = null;
                }
            }
            out.put("versionCode", versionCode);
            out.put("versionName", versionName);
            out.put("packageName", getPackageName());
            out.put("canInstallPackages", canInstall);
            out.put("pendingInstall", hasPending);
        } catch (Throwable ignored) {
        }
        return out.toString();
    }

    private boolean isValidApkUpdateUrl(String downloadUrl) {
        if (downloadUrl == null || downloadUrl.trim().isEmpty()) {
            return false;
        }
        String trimmed = downloadUrl.trim();
        if (!isPairedHostOrigin(trimmed)) {
            return false;
        }
        try {
            Uri uri = Uri.parse(trimmed);
            if (uri == null || uri.getUserInfo() != null) {
                return false;
            }
            String path = uri.getPath();
            if (path == null || path.isEmpty()
                    || path.contains("..")
                    || path.indexOf('\\') >= 0
                    || path.indexOf('\0') >= 0) {
                return false;
            }
            return path.endsWith("/download/apk");
        } catch (Exception ignored) {
            return false;
        }
    }

    private static String sanitizeUpdateApkFilename(String rawName) {
        if (rawName == null || rawName.trim().isEmpty()) {
            return DEFAULT_UPDATE_APK_NAME;
        }
        String name = rawName.trim().replaceAll("[^A-Za-z0-9._-]+", "_");
        while (name.contains("..")) {
            name = name.replace("..", "_");
        }
        while (name.startsWith(".")) {
            name = name.substring(1);
        }
        if (name.isEmpty()) {
            return DEFAULT_UPDATE_APK_NAME;
        }
        if (name.toLowerCase(Locale.US).endsWith(".apk")) {
            name = name.substring(0, name.length() - 4) + ".apk";
        } else {
            name = name + ".apk";
        }
        if (name.length() <= 4) {
            return DEFAULT_UPDATE_APK_NAME;
        }
        if (name.length() > 96) {
            name = name.substring(0, 92) + ".apk";
        }
        if (!SAFE_UPDATE_APK_NAME.matcher(name).matches() || name.startsWith(".")) {
            return DEFAULT_UPDATE_APK_NAME;
        }
        return name;
    }

    private static String toHexLower(byte[] bytes) {
        if (bytes == null) {
            return "";
        }
        char[] hexChars = "0123456789abcdef".toCharArray();
        char[] out = new char[bytes.length * 2];
        for (int i = 0; i < bytes.length; i++) {
            int v = bytes[i] & 0xFF;
            out[i * 2] = hexChars[v >>> 4];
            out[i * 2 + 1] = hexChars[v & 0x0F];
        }
        return new String(out);
    }

    private static void safeDeleteFile(File f) {
        if (f != null && f.exists()) {
            try {
                //noinspection ResultOfMethodCallIgnored
                f.delete();
            } catch (Throwable ignored) {
            }
        }
    }

    private static boolean moveFileAtomically(File src, File dst) {
        safeDeleteFile(dst);
        if (src.renameTo(dst)) {
            return true;
        }
        try {
            Files.move(src.toPath(), dst.toPath(), StandardCopyOption.REPLACE_EXISTING);
            return dst.isFile();
        } catch (Throwable ignored) {
            return false;
        }
    }

    private void disconnectActiveUpdateConnAsync() {
        final HttpURLConnection conn = activeUpdateConn;
        if (conn == null) {
            return;
        }
        Thread t = new Thread(() -> {
            try {
                conn.disconnect();
            } catch (Throwable ignored) {
            }
        }, "AgyApkCancel");
        t.setDaemon(true);
        t.start();
    }

    private void cancelApkUpdateDownloadInternal() {
        updateCancelRequested = true;
        disconnectActiveUpdateConnAsync();
    }

    private boolean startApkUpdateDownloadInternal(
            String downloadUrl,
            String bearerToken,
            String expectedSha256,
            String apkFileName) {
        if (!isValidApkUpdateUrl(downloadUrl)) {
            emitUpdateStage("error", "更新下载地址未通过配对主机或路径安全校验");
            return false;
        }
        final String safeFileName = sanitizeUpdateApkFilename(apkFileName);
        final String trimmedUrl = downloadUrl.trim();
        final String cleanToken = bearerToken != null ? bearerToken.trim() : "";
        final String cleanExpectedSha = expectedSha256 != null ? expectedSha256.trim().toLowerCase(Locale.US) : "";

        synchronized (updateStateLock) {
            if (updateInFlight || updateExecutor.isShutdown()) {
                return false;
            }
            updateInFlight = true;
            updateCancelRequested = false;
        }

        try {
            updateExecutor.execute(() -> runApkUpdateDownload(
                    trimmedUrl, cleanToken, cleanExpectedSha, safeFileName));
            return true;
        } catch (Throwable t) {
            synchronized (updateStateLock) {
                updateInFlight = false;
            }
            emitUpdateStage("error", "无法启动更新下载任务");
            return false;
        }
    }

    private void runApkUpdateDownload(
            String initialUrl,
            String bearerToken,
            String expectedSha256,
            String safeFileName) {
        HttpURLConnection conn = null;
        File partFile = null;
        File verifyFile = null;
        try {
            File updatesDir = ApkUpdateProvider.getUpdatesDir(this);
            if (!updatesDir.exists() && !updatesDir.mkdirs()) {
                throw new IOException("无法创建更新缓存目录");
            }
            pendingInstallApkName = null;

            File[] existing = updatesDir.listFiles();
            if (existing != null) {
                for (File f : existing) {
                    if (f != null && f.isFile()) {
                        String n = f.getName();
                        if (n.endsWith(".apk") || n.endsWith(".part")) {
                            safeDeleteFile(f);
                        }
                    }
                }
            }

            String initialOrigin = extractOrigin(initialUrl);
            if (initialOrigin == null) {
                throw new SecurityException("无效的更新源地址");
            }

            String currentUrl = initialUrl;
            int statusCode = -1;
            for (int hop = 0; hop <= MAX_APK_UPDATE_REDIRECTS; hop++) {
                if (updateCancelRequested || Thread.currentThread().isInterrupted()) {
                    emitUpdateStage("cancelled", null);
                    return;
                }
                HttpURLConnection nextConn = (HttpURLConnection) new URL(currentUrl).openConnection();
                nextConn.setInstanceFollowRedirects(false);
                nextConn.setRequestMethod("GET");
                nextConn.setConnectTimeout(15000);
                nextConn.setReadTimeout(30000);
                nextConn.setUseCaches(false);
                nextConn.setRequestProperty("Connection", "close");
                nextConn.setRequestProperty("Accept", ApkUpdateProvider.APK_MIME_TYPE + ", application/octet-stream");
                if (!bearerToken.isEmpty()) {
                    nextConn.setRequestProperty("Authorization", "Bearer " + bearerToken);
                }
                conn = nextConn;
                activeUpdateConn = nextConn;

                statusCode = conn.getResponseCode();
                if (statusCode == HttpURLConnection.HTTP_MOVED_PERM
                        || statusCode == HttpURLConnection.HTTP_MOVED_TEMP
                        || statusCode == HttpURLConnection.HTTP_SEE_OTHER
                        || statusCode == 307
                        || statusCode == 308) {
                    String location = conn.getHeaderField("Location");
                    conn.disconnect();
                    activeUpdateConn = null;
                    conn = null;
                    if (location == null || location.trim().isEmpty() || hop == MAX_APK_UPDATE_REDIRECTS) {
                        throw new IOException("更新下载重定向无效或次数过多");
                    }
                    String resolvedUrl = new URL(new URL(currentUrl), location.trim()).toString();
                    String nextOrigin = extractOrigin(resolvedUrl);
                    if (nextOrigin == null
                            || !nextOrigin.equals(initialOrigin)
                            || !isPairedHostOrigin(resolvedUrl)) {
                        throw new SecurityException("已阻止跨源更新下载重定向");
                    }
                    currentUrl = resolvedUrl;
                    continue;
                }
                break;
            }

            if (conn == null || statusCode != HttpURLConnection.HTTP_OK) {
                throw new IOException("更新包下载失败 (HTTP " + statusCode + ")");
            }

            long contentLength = conn.getContentLengthLong();
            if (contentLength > MAX_APK_UPDATE_BYTES) {
                throw new IOException("更新包体积超过 50MB 安全限制");
            }
            String headerSha256 = conn.getHeaderField("X-APK-SHA256");
            String cleanHeaderSha = headerSha256 != null ? headerSha256.trim().toLowerCase(Locale.US) : "";

            partFile = new File(updatesDir, safeFileName + ".part");
            // Hidden .apk staging path ensures Android 11+ ParsingPackageUtils.isApkFile() succeeds
            // while remaining strictly inaccessible through ApkUpdateProvider (rejects leading '.').
            verifyFile = new File(updatesDir, ".verify-" + safeFileName);
            File finalFile = new File(updatesDir, safeFileName);
            safeDeleteFile(partFile);
            safeDeleteFile(verifyFile);

            emitUpdateProgress(0L, Math.max(0L, contentLength));

            MessageDigest sha256 = MessageDigest.getInstance("SHA-256");
            long downloaded = 0L;
            long lastEmitTime = SystemClock.elapsedRealtime();
            long lastEmitBytes = 0L;

            try (InputStream in = conn.getInputStream();
                 FileOutputStream out = new FileOutputStream(partFile)) {
                byte[] buf = new byte[16384];
                int read;
                while ((read = in.read(buf)) != -1) {
                    if (updateCancelRequested || Thread.currentThread().isInterrupted()) {
                        break;
                    }
                    downloaded += read;
                    if (downloaded > MAX_APK_UPDATE_BYTES) {
                        throw new IOException("更新包体积超过 50MB 安全限制");
                    }
                    out.write(buf, 0, read);
                    sha256.update(buf, 0, read);

                    long now = SystemClock.elapsedRealtime();
                    if (now - lastEmitTime >= 120L || downloaded - lastEmitBytes >= 32768L) {
                        emitUpdateProgress(downloaded, contentLength > 0L ? contentLength : 0L);
                        lastEmitTime = now;
                        lastEmitBytes = downloaded;
                    }
                }
                out.flush();
            }

            if (updateCancelRequested || Thread.currentThread().isInterrupted()) {
                safeDeleteFile(partFile);
                emitUpdateStage("cancelled", null);
                return;
            }
            if (downloaded <= 0L) {
                safeDeleteFile(partFile);
                emitUpdateStage("error", "下载的更新包为空");
                return;
            }
            if (contentLength > 0L && downloaded != contentLength) {
                safeDeleteFile(partFile);
                emitUpdateStage("error", "更新包下载不完整，请重试");
                return;
            }

            emitUpdateProgress(downloaded, downloaded);
            emitUpdateStage("verifying", null);

            String computedSha256 = toHexLower(sha256.digest());
            if (!expectedSha256.isEmpty() && !computedSha256.equals(expectedSha256)) {
                safeDeleteFile(partFile);
                emitUpdateStage("error", "安装包校验失败（SHA-256 不匹配）");
                return;
            }
            if (!cleanHeaderSha.isEmpty() && !computedSha256.equals(cleanHeaderSha)) {
                safeDeleteFile(partFile);
                emitUpdateStage("error", "安装包传输校验失败（响应头 SHA-256 不匹配）");
                return;
            }

            if (!moveFileAtomically(partFile, verifyFile)) {
                safeDeleteFile(partFile);
                safeDeleteFile(verifyFile);
                emitUpdateStage("error", "无法校验更新包文件");
                return;
            }

            PackageInfo archiveInfo = parseApkArchiveInfo(verifyFile.getAbsolutePath());
            if (archiveInfo == null
                    || !"com.antigravity.mobile".equals(archiveInfo.packageName)
                    || !getPackageName().equals(archiveInfo.packageName)) {
                safeDeleteFile(verifyFile);
                emitUpdateStage("error", "更新包解析失败或应用包名不匹配");
                return;
            }

            if (updateCancelRequested || Thread.currentThread().isInterrupted()) {
                safeDeleteFile(verifyFile);
                emitUpdateStage("cancelled", null);
                return;
            }

            if (!moveFileAtomically(verifyFile, finalFile)) {
                safeDeleteFile(verifyFile);
                emitUpdateStage("error", "无法保存更新包文件");
                return;
            }

            pendingInstallApkName = safeFileName;
            mainHandler.post(() -> launchApkInstaller(finalFile));
        } catch (Throwable t) {
            safeDeleteFile(partFile);
            safeDeleteFile(verifyFile);
            if (updateCancelRequested || Thread.currentThread().isInterrupted()) {
                emitUpdateStage("cancelled", null);
            } else {
                String msg = t.getMessage();
                if (msg == null || msg.trim().isEmpty()) {
                    msg = t.getClass().getSimpleName();
                }
                emitUpdateStage("error", msg);
            }
        } finally {
            activeUpdateConn = null;
            if (conn != null) {
                try {
                    conn.disconnect();
                } catch (Throwable ignored) {
                }
            }
            synchronized (updateStateLock) {
                updateInFlight = false;
            }
        }
    }

    private void launchApkInstaller(File apkFile) {
        if (isFinishing() || isDestroyed()) {
            return;
        }
        if (apkFile == null || !apkFile.isFile()) {
            pendingInstallApkName = null;
            emitUpdateStage("error", "更新包文件不存在，请重新下载");
            return;
        }
        if (!getPackageManager().canRequestPackageInstalls()) {
            emitUpdateStage("permission_required", "请在系统设置中允许安装未知应用，返回后将自动继续安装");
            try {
                Intent permIntent = new Intent(
                        Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        Uri.parse("package:" + getPackageName()));
                startActivityForResult(permIntent, REQ_UNKNOWN_APP_SOURCES);
            } catch (Exception e) {
                emitUpdateStage("error", "无法打开安装未知应用权限设置：" + e.getMessage());
            }
            return;
        }
        try {
            Uri contentUri = new Uri.Builder()
                    .scheme("content")
                    .authority(ApkUpdateProvider.AUTHORITY)
                    .appendPath(apkFile.getName())
                    .build();
            emitUpdateStage("installing", null);
            Intent installIntent = new Intent(Intent.ACTION_VIEW);
            installIntent.setDataAndType(contentUri, ApkUpdateProvider.APK_MIME_TYPE);
            installIntent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
            startActivity(installIntent);
        } catch (Exception e) {
            emitUpdateStage("error", "无法启动系统安装程序：" + e.getMessage());
        }
    }

    private boolean triggerPendingApkInstallInternal() {
        String apkName = pendingInstallApkName;
        if (apkName == null || apkName.isEmpty()) {
            return false;
        }
        File apkFile = new File(ApkUpdateProvider.getUpdatesDir(this), apkName);
        if (!apkFile.isFile()) {
            pendingInstallApkName = null;
            emitUpdateStage("error", "更新包缓存已失效，请重新下载");
            return false;
        }
        mainHandler.post(() -> launchApkInstaller(apkFile));
        return true;
    }

    private static final class AndroidBridge {
        private final MainActivity activity;

        AndroidBridge(MainActivity activity) {
            this.activity = activity;
        }

        @JavascriptInterface
        public String getConfig() {
            if (!activity.isBridgeCallAllowed()) {
                return "";
            }
            SharedPreferences prefs = activity.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE);
            return prefs.getString(KEY_CONFIG_JSON, "");
        }

        @JavascriptInterface
        public void saveConfig(String json) {
            if (!activity.isBridgeCallAllowed()) {
                return;
            }
            String safeJson = json == null ? "" : json;
            SharedPreferences prefs = activity.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE);
            prefs.edit().putString(KEY_CONFIG_JSON, safeJson).apply();
            activity.invalidatePairedHostOriginsCache();
        }

        @JavascriptInterface
        public void setSystemBarTheme(boolean isDark) {
            if (!activity.isBridgeCallAllowed()) {
                return;
            }
            activity.mainHandler.post(() -> {
                if (activity.themeSetByWeb && activity.currentIsDark == isDark && activity.currentCustomBgColor == null) {
                    return;
                }
                activity.themeSetByWeb = true;
                activity.applySystemBarTheme(isDark);
            });
        }

        @JavascriptInterface
        public void setSystemBarColor(final boolean isDark, final String hexBg) {
            if (!activity.isBridgeCallAllowed()) {
                return;
            }
            Integer parsed = null;
            if (hexBg != null) {
                String cleaned = hexBg.trim();
                if (cleaned.length() == 4 && cleaned.charAt(0) == '#') {
                    cleaned = "#" + cleaned.charAt(1) + cleaned.charAt(1)
                            + cleaned.charAt(2) + cleaned.charAt(2)
                            + cleaned.charAt(3) + cleaned.charAt(3);
                }
                if (cleaned.startsWith("#") && (cleaned.length() == 7 || cleaned.length() == 9)) {
                    try {
                        parsed = Color.parseColor(cleaned);
                    } catch (IllegalArgumentException ignored) {
                        parsed = null;
                    }
                }
            }
            final Integer finalBg = parsed;
            activity.mainHandler.post(() -> {
                if (activity.themeSetByWeb
                        && activity.currentIsDark == isDark
                        && ((finalBg == null && activity.currentCustomBgColor == null)
                        || (finalBg != null && finalBg.equals(activity.currentCustomBgColor)))) {
                    return;
                }
                activity.themeSetByWeb = true;
                activity.applySystemBarTheme(isDark, finalBg);
            });
        }

        @JavascriptInterface
        public void vibrate(String kind) {
            if (!activity.isBridgeCallAllowed()) {
                return;
            }
            activity.performHaptic(kind);
        }

        @JavascriptInterface
        public void copyText(String text) {
            if (!activity.isBridgeCallAllowed()) {
                return;
            }
            activity.mainHandler.post(() -> {
                try {
                    ClipboardManager cm = (ClipboardManager) activity.getSystemService(Context.CLIPBOARD_SERVICE);
                    if (cm != null) {
                        cm.setPrimaryClip(ClipData.newPlainText(
                                "Antigravity", text == null ? "" : text));
                    }
                } catch (Exception ignored) {
                    // Clipboard access can be restricted in background.
                }
            });
        }

        @JavascriptInterface
        public void downloadFile(String url, String filename) {
            if (!activity.isBridgeCallAllowed() || !activity.isPairedHostOrigin(url)) {
                return;
            }
            activity.mainHandler.post(() -> activity.enqueueDownload(url, filename));
        }

        @JavascriptInterface
        public void downloadFileWithOptions(String url, String filename, String subdir, boolean askFolder) {
            if (!activity.isBridgeCallAllowed() || !activity.isPairedHostOrigin(url)) {
                return;
            }
            activity.mainHandler.post(() -> activity.enqueueDownloadWithOptions(url, filename, subdir, askFolder));
        }

        @JavascriptInterface
        public void openOfficialWeb() {
            if (!activity.isBridgeCallAllowed()) {
                return;
            }
            activity.mainHandler.post(activity::enterOfficialWeb);
        }

        @JavascriptInterface
        public void openQrScanner() {
            if (!activity.isBridgeCallAllowed()) {
                return;
            }
            activity.mainHandler.post(activity::launchQrScannerWithPermission);
        }

        @JavascriptInterface
        public boolean hasQrScanner() {
            return true;
        }

        @JavascriptInterface
        public String getInitialPairUri() {
            if (!activity.isBridgeCallAllowed()) {
                return "";
            }
            String uri = activity.consumePendingPairUri();
            return uri == null ? "" : uri;
        }

        @JavascriptInterface
        public String getRecentPhotosJson(int limit) {
            if (!activity.isBridgeCallAllowed()) {
                return "{\"granted\":false,\"partial\":false,\"items\":[]}";
            }
            return activity.queryRecentPhotosJson(limit);
        }

        @JavascriptInterface
        public void requestMediaPermission() {
            if (!activity.isBridgeCallAllowed()) {
                return;
            }
            activity.mainHandler.post(activity::requestMediaImagesPermission);
        }

        @JavascriptInterface
        public void uploadMediaImage(long mediaId, String filename, String uploadUrl, String token, String cbId) {
            uploadMediaImageEx(
                    mediaId,
                    filename,
                    uploadUrl,
                    token,
                    cbId,
                    false,
                    NATIVE_UPLOAD_DEFAULT_MAX_EDGE,
                    NATIVE_UPLOAD_DEFAULT_QUALITY,
                    true);
        }

        @JavascriptInterface
        public void uploadMediaImageEx(
                long mediaId,
                String filename,
                String uploadUrl,
                String token,
                String cbId,
                boolean compress,
                int maxEdge,
                int quality,
                boolean useChunked) {
            if (!activity.isBridgeCallAllowed()) {
                activity.deliverNativeUploadDone(cbId, "", "仅允许在本地应用内上传");
                return;
            }
            if (!activity.isPairedHostOrigin(uploadUrl)) {
                activity.deliverNativeUploadDone(cbId, "", "上传目标不在已配对主机列表中");
                return;
            }
            activity.uploadMediaImageAsync(
                    mediaId,
                    filename,
                    uploadUrl,
                    token,
                    cbId,
                    compress,
                    maxEdge,
                    quality,
                    useChunked);
        }

        @JavascriptInterface
        public boolean cancelNativeUpload(String cbId) {
            if (!activity.isBridgeCallAllowed()) {
                return false;
            }
            return activity.cancelNativeUploadInternal(cbId);
        }

        @JavascriptInterface
        public String getAppVersion() {
            return APP_VERSION_NAME;
        }

        @JavascriptInterface
        public String getAppVersionInfo() {
            if (!activity.isBridgeCallAllowed()) {
                return "{}";
            }
            return activity.getAppVersionInfoJson();
        }

        @JavascriptInterface
        public boolean startApkUpdateDownload(
                String downloadUrl,
                String bearerToken,
                String expectedSha256,
                String apkFileName) {
            if (!activity.isBridgeCallAllowed()) {
                activity.emitUpdateStage("error", "仅允许在本地应用内更新");
                return false;
            }
            return activity.startApkUpdateDownloadInternal(
                    downloadUrl, bearerToken, expectedSha256, apkFileName);
        }

        @JavascriptInterface
        public boolean triggerPendingApkInstall() {
            if (!activity.isBridgeCallAllowed()) {
                return false;
            }
            return activity.triggerPendingApkInstallInternal();
        }

        @JavascriptInterface
        public void cancelApkUpdateDownload() {
            if (!activity.isBridgeCallAllowed()) {
                return;
            }
            activity.cancelApkUpdateDownloadInternal();
        }

        @JavascriptInterface
        public String getDisplayRefreshInfo() {
            if (!activity.isBridgeCallAllowed()) {
                return "{\"maxHz\":60,\"currentHz\":60,\"preferredHz\":0,\"supportedHz\":[60]}";
            }
            return activity.getDisplayRefreshInfoJson();
        }

        @JavascriptInterface
        public boolean setPreferredRefreshRate(int targetHz) {
            if (!activity.isBridgeCallAllowed() || activity.isFinishing() || activity.isDestroyed()) {
                return false;
            }
            final int normalized = targetHz <= 0 ? 0 : Math.min(targetHz, 360);
            activity.savePreferredRefreshHz(normalized);
            activity.mainHandler.post(() -> activity.applyPreferredRefreshRate(activity.getWindow(), normalized));
            return true;
        }

        @JavascriptInterface
        public boolean isNativeApp() {
            return true;
        }
    }
}
