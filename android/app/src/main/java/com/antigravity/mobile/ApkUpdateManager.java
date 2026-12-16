package com.antigravity.mobile;

import android.annotation.SuppressLint;
import android.app.DownloadManager;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.database.Cursor;
import android.net.Uri;
import android.os.Build;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.os.ParcelFileDescriptor;
import android.os.SystemClock;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.lang.ref.WeakReference;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashSet;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Process-scoped, floating-window- and background-immune APK self-update manager.
 *
 * Uses Android's system DownloadManager as primary engine for public GitHub/mirror
 * candidates (100% immune to OEM floating-window/background process throttling),
 * with automatic stall/error failover and a resumable HTTP Range fallback engine
 * for authenticated paired-host downloads (or when DownloadManager is unavailable).
 */
public final class ApkUpdateManager {

    static final long MAX_APK_UPDATE_BYTES = 50L * 1024L * 1024L;
    static final int MAX_REDIRECT_HOPS = 5;
    static final String DEFAULT_UPDATE_APK_NAME = "Antigravity-Mobile-Update.apk";

    private static final String EXPECTED_PACKAGE_NAME = "com.antigravity.mobile";
    private static final String OFFICIAL_REPO_PREFIX = "/jij793053-prog/antigravity-mobile-workbench/";
    private static final String OFFICIAL_RELEASES_PREFIX = OFFICIAL_REPO_PREFIX + "releases/download/";
    private static final String GITHUB_HOST = "github.com";
    private static final String RAW_GITHUB_HOST = "raw.githubusercontent.com";
    private static final Set<String> ALLOWED_MIRROR_HOSTS = Collections.unmodifiableSet(
            new HashSet<>(Arrays.asList("ghfast.top", "gh-proxy.com")));
    private static final Set<String> ALLOWED_REDIRECT_CDN_HOSTS = Collections.unmodifiableSet(
            new HashSet<>(Arrays.asList(
                    "objects.githubusercontent.com",
                    "release-assets.githubusercontent.com",
                    "github-releases.githubusercontent.com",
                    "codeload.githubusercontent.com")));

    private static final Pattern SAFE_UPDATE_APK_NAME = Pattern.compile("^[A-Za-z0-9._-]+\\.apk$");
    private static final Pattern SHA256_HEX_PATTERN = Pattern.compile("^[0-9a-f]{64}$");
    private static final Pattern CONTENT_RANGE_PATTERN = Pattern.compile(
            "^bytes\\s+(\\d+)-(\\d+)/(\\d+|\\*)$", Pattern.CASE_INSENSITIVE);

    private static final long DM_POLL_INTERVAL_MS = 450L;
    private static final long DM_PENDING_ZERO_TIMEOUT_MS = 15_000L;
    private static final long DM_STALL_THRESHOLD_MS = 20_000L;
    private static final double DM_STALL_MIN_BPS = 2048.0;
    private static final int HTTP_CONNECT_TIMEOUT_MS = 15_000;
    private static final int HTTP_READ_TIMEOUT_MS = 45_000;
    private static final int PREFLIGHT_TIMEOUT_MS = 8_000;
    private static final int HTTP_MAX_ATTEMPTS = 3;

    private static volatile ApkUpdateManager instance;

    private final Context appContext;
    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private final ExecutorService executor = Executors.newSingleThreadExecutor(r -> {
        Thread t = new Thread(r, "AgyApkUpdateMgr");
        t.setDaemon(true);
        return t;
    });

    private final Object stateLock = new Object();
    private final Object dmWaitLock = new Object();

    private volatile WeakReference<MainActivity> activityRef = new WeakReference<>(null);
    private volatile boolean activityResumed = false;

    private volatile boolean cancelRequested = false;
    private volatile boolean active = false;
    private volatile String stage = "idle";
    private volatile long bytes = 0L;
    private volatile long total = 0L;
    private volatile int percent = 0;
    private volatile long speedBps = 0L;
    private volatile String source = "";
    private volatile String sourceLabel = "";
    private volatile String message = "";
    private volatile String apkFileName = "";
    private volatile String expectedSha256 = "";
    private volatile boolean readyToInstall = false;
    private volatile String readyApkFileName = null;

    private volatile HttpURLConnection activeConn = null;
    private volatile long activeDownloadManagerId = -1L;
    private volatile File activeDmTempFile = null;

    private static final class Candidate {
        final String url;
        final String source;
        final String label;
        final boolean requiresAuth;
        final boolean isPairedHost;

        Candidate(String url, String source, String label, boolean requiresAuth, boolean isPairedHost) {
            this.url = url;
            this.source = source;
            this.label = label;
            this.requiresAuth = requiresAuth;
            this.isPairedHost = isPairedHost;
        }
    }

    private ApkUpdateManager(Context appContext) {
        this.appContext = appContext;
    }

    public static ApkUpdateManager getInstance(Context context) {
        if (context == null) {
            throw new IllegalArgumentException("Context must not be null");
        }
        ApkUpdateManager local = instance;
        if (local == null) {
            synchronized (ApkUpdateManager.class) {
                local = instance;
                if (local == null) {
                    local = new ApkUpdateManager(context.getApplicationContext());
                    instance = local;
                }
            }
        }
        return local;
    }

    public void attachActivity(MainActivity activity) {
        if (activity == null) {
            return;
        }
        activityRef = new WeakReference<>(activity);
    }

    public void onActivityResumed(MainActivity activity) {
        if (activity == null) {
            return;
        }
        activityRef = new WeakReference<>(activity);
        activityResumed = true;
    }

    public void onActivityPaused(MainActivity activity) {
        MainActivity current = activityRef.get();
        if (current == null || current == activity) {
            activityResumed = false;
        }
    }

    /**
     * Detaches a destroying MainActivity WITHOUT cancelling or shutting down an active download.
     */
    public void detachActivity(MainActivity activity) {
        MainActivity current = activityRef.get();
        if (current == activity) {
            activityResumed = false;
            activityRef = new WeakReference<>(null);
        }
    }

    private boolean isActivityForeground() {
        MainActivity act = activityRef.get();
        return activityResumed && act != null && !act.isFinishing() && !act.isDestroyed();
    }

    // -------------------------------------------------------------------------
    // Security-Hardened URL & Redirect Allowlist Validation
    // -------------------------------------------------------------------------

    static boolean isValidSha256Hex(String sha) {
        return sha != null && SHA256_HEX_PATTERN.matcher(sha.trim().toLowerCase(Locale.US)).matches();
    }

    private static boolean hasUnsafeUrlParts(String rawUrl, Uri uri, URL parsedUrl) {
        if (rawUrl == null || rawUrl.isEmpty() || uri == null || parsedUrl == null) {
            return true;
        }
        for (int i = 0; i < rawUrl.length(); i++) {
            char ch = rawUrl.charAt(i);
            if (ch <= 0x20 || ch == 0x7F || ch == '\\') {
                return true;
            }
        }
        if (uri.getUserInfo() != null || parsedUrl.getUserInfo() != null) {
            return true;
        }
        String uriScheme = uri.getScheme();
        String urlProto = parsedUrl.getProtocol();
        String uriHost = uri.getHost();
        String urlHost = parsedUrl.getHost();
        if (uriScheme == null || urlProto == null || !uriScheme.equalsIgnoreCase(urlProto)) {
            return true;
        }
        if (uriHost == null || urlHost == null || uriHost.isEmpty() || !uriHost.equalsIgnoreCase(urlHost)) {
            return true;
        }
        // Guard against userinfo '@' before the path separator
        int schemeIdx = rawUrl.indexOf("://");
        if (schemeIdx < 0) {
            return true;
        }
        int pathStart = rawUrl.indexOf('/', schemeIdx + 3);
        String authorityPart = (pathStart >= 0)
                ? rawUrl.substring(schemeIdx + 3, pathStart)
                : rawUrl.substring(schemeIdx + 3);
        if (authorityPart.indexOf('@') >= 0) {
            return true;
        }
        String decodedPath = uri.getPath();
        String encodedPath = uri.getEncodedPath();
        String urlPath = parsedUrl.getPath();
        if (decodedPath == null || decodedPath.isEmpty() || encodedPath == null || urlPath == null) {
            return true;
        }
        if (decodedPath.contains("..") || urlPath.contains("..")
                || decodedPath.indexOf('\\') >= 0 || decodedPath.indexOf('\0') >= 0) {
            return true;
        }
        String lowerEncoded = encodedPath.toLowerCase(Locale.US);
        if (lowerEncoded.contains("..")
                || lowerEncoded.contains("%2e")
                || lowerEncoded.contains("%2f")
                || lowerEncoded.contains("%5c")
                || lowerEncoded.contains("%00")) {
            return true;
        }
        return false;
    }

    static String extractOrigin(String rawUrl) {
        if (rawUrl == null || rawUrl.trim().isEmpty()) {
            return null;
        }
        try {
            String trimmed = rawUrl.trim();
            Uri uri = Uri.parse(trimmed);
            URL parsedUrl = new URL(trimmed);
            if (hasUnsafeUrlParts(trimmed, uri, parsedUrl)) {
                return null;
            }
            String scheme = uri.getScheme().toLowerCase(Locale.US);
            if (!"http".equals(scheme) && !"https".equals(scheme)) {
                return null;
            }
            int port = uri.getPort();
            int urlPort = parsedUrl.getPort();
            if (port != urlPort) {
                return null;
            }
            if (port == -1) {
                port = "https".equals(scheme) ? 443 : 80;
            }
            return scheme + "://" + uri.getHost().toLowerCase(Locale.US) + ":" + port;
        } catch (Throwable ignored) {
            return null;
        }
    }

    static boolean isValidPairedHostApkUrl(String rawUrl, Set<String> pairedOrigins) {
        if (rawUrl == null || pairedOrigins == null || pairedOrigins.isEmpty()) {
            return false;
        }
        String trimmed = rawUrl.trim();
        String origin = extractOrigin(trimmed);
        if (origin == null || !pairedOrigins.contains(origin)) {
            return false;
        }
        try {
            Uri uri = Uri.parse(trimmed);
            String path = uri.getPath();
            return path != null && path.endsWith("/download/apk");
        } catch (Throwable ignored) {
            return false;
        }
    }

    static boolean isValidOfficialGithubRepoApkUrl(String rawUrl) {
        if (rawUrl == null || rawUrl.trim().isEmpty()) {
            return false;
        }
        String trimmed = rawUrl.trim();
        try {
            Uri uri = Uri.parse(trimmed);
            URL parsedUrl = new URL(trimmed);
            if (hasUnsafeUrlParts(trimmed, uri, parsedUrl)) {
                return false;
            }
            if (!"https".equalsIgnoreCase(uri.getScheme())) {
                return false;
            }
            int port = uri.getPort();
            if (port != -1 && port != 443) {
                return false;
            }
            String host = uri.getHost().toLowerCase(Locale.US);
            String path = uri.getPath();
            if (path == null || !path.toLowerCase(Locale.US).endsWith(".apk")) {
                return false;
            }
            if (GITHUB_HOST.equals(host)) {
                if (!path.startsWith(OFFICIAL_RELEASES_PREFIX)) {
                    return false;
                }
                String rest = path.substring(OFFICIAL_RELEASES_PREFIX.length());
                // Must contain <tag>/<filename>.apk with no empty/hidden segments
                int slash = rest.indexOf('/');
                int lastSlash = rest.lastIndexOf('/');
                String fileSeg = (lastSlash >= 0) ? rest.substring(lastSlash + 1) : "";
                return slash > 0 && lastSlash < rest.length() - 4
                        && !rest.contains("//")
                        && fileSeg.length() > 4
                        && !fileSeg.startsWith(".");
            }
            if (RAW_GITHUB_HOST.equals(host)) {
                if (!path.startsWith(OFFICIAL_REPO_PREFIX)) {
                    return false;
                }
                String rest = path.substring(OFFICIAL_REPO_PREFIX.length());
                int slash = rest.indexOf('/');
                int lastSlash = rest.lastIndexOf('/');
                String fileSeg = (lastSlash >= 0) ? rest.substring(lastSlash + 1) : "";
                return slash > 0 && lastSlash < rest.length() - 4
                        && !rest.contains("//")
                        && fileSeg.length() > 4
                        && !fileSeg.startsWith(".");
            }
            return false;
        } catch (Throwable ignored) {
            return false;
        }
    }

    static boolean isValidOfficialMirrorApkUrl(String rawUrl) {
        if (rawUrl == null || rawUrl.trim().isEmpty()) {
            return false;
        }
        String trimmed = rawUrl.trim();
        try {
            Uri uri = Uri.parse(trimmed);
            URL parsedUrl = new URL(trimmed);
            if (hasUnsafeUrlParts(trimmed, uri, parsedUrl)) {
                return false;
            }
            if (!"https".equalsIgnoreCase(uri.getScheme())) {
                return false;
            }
            int port = uri.getPort();
            if (port != -1 && port != 443) {
                return false;
            }
            String host = uri.getHost().toLowerCase(Locale.US);
            if (!ALLOWED_MIRROR_HOSTS.contains(host)) {
                return false;
            }
            String prefixDefault = "https://" + host + "/";
            String prefixPort = "https://" + host + ":443/";
            String lower = trimmed.toLowerCase(Locale.US);
            String inner;
            if (lower.startsWith(prefixDefault)) {
                inner = trimmed.substring(prefixDefault.length());
            } else if (lower.startsWith(prefixPort)) {
                inner = trimmed.substring(prefixPort.length());
            } else {
                return false;
            }
            if (!inner.startsWith("https://")) {
                return false;
            }
            return isValidOfficialGithubRepoApkUrl(inner);
        } catch (Throwable ignored) {
            return false;
        }
    }

    static boolean isValidGithubCdnRedirectUrl(String rawUrl) {
        if (rawUrl == null || rawUrl.trim().isEmpty()) {
            return false;
        }
        String trimmed = rawUrl.trim();
        try {
            Uri uri = Uri.parse(trimmed);
            URL parsedUrl = new URL(trimmed);
            if (hasUnsafeUrlParts(trimmed, uri, parsedUrl)) {
                return false;
            }
            if (!"https".equalsIgnoreCase(uri.getScheme())) {
                return false;
            }
            int port = uri.getPort();
            if (port != -1 && port != 443) {
                return false;
            }
            String host = uri.getHost().toLowerCase(Locale.US);
            return ALLOWED_REDIRECT_CDN_HOSTS.contains(host);
        } catch (Throwable ignored) {
            return false;
        }
    }

    public static boolean isValidExternalBrowserApkUrl(String rawUrl) {
        return isValidOfficialGithubRepoApkUrl(rawUrl) || isValidOfficialMirrorApkUrl(rawUrl);
    }

    private static boolean isValidRedirectTarget(
            String fromUrl,
            String toUrl,
            boolean isPairedHostCandidate,
            String initialOrigin,
            Set<String> pairedOrigins) {
        if (fromUrl == null || toUrl == null || toUrl.trim().isEmpty()) {
            return false;
        }
        String fromLower = fromUrl.trim().toLowerCase(Locale.US);
        String toTrimmed = toUrl.trim();
        String toLower = toTrimmed.toLowerCase(Locale.US);
        // Forbid HTTPS -> HTTP downgrade
        if (fromLower.startsWith("https://") && !toLower.startsWith("https://")) {
            return false;
        }
        if (isPairedHostCandidate) {
            String nextOrigin = extractOrigin(toTrimmed);
            return nextOrigin != null
                    && initialOrigin != null
                    && nextOrigin.equals(initialOrigin)
                    && pairedOrigins != null
                    && pairedOrigins.contains(nextOrigin);
        }
        // Public candidate: must stay HTTPS and strictly match repo / mirror / GitHub CDN redirect hosts
        if (!toLower.startsWith("https://")) {
            return false;
        }
        return isValidOfficialGithubRepoApkUrl(toTrimmed)
                || isValidOfficialMirrorApkUrl(toTrimmed)
                || isValidGithubCdnRedirectUrl(toTrimmed);
    }

    static String sanitizeUpdateApkFilename(String rawName) {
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

    private static String sanitizePartStem(String raw) {
        if (raw == null || raw.trim().isEmpty()) {
            return "update_part";
        }
        String cleaned = raw.trim().replaceAll("[^A-Za-z0-9_-]+", "_");
        if (cleaned.length() > 32) {
            cleaned = cleaned.substring(0, 32);
        }
        return cleaned.isEmpty() ? "update_part" : cleaned;
    }

    // -------------------------------------------------------------------------
    // Public Entry Points (called from MainActivity / AndroidBridge)
    // -------------------------------------------------------------------------

    public boolean startDownloadSingle(
            String downloadUrl,
            String bearerToken,
            String expectedSha256,
            String apkFileName,
            Set<String> pairedOrigins) {
        String trimmed = downloadUrl != null ? downloadUrl.trim() : "";
        boolean paired = isValidPairedHostApkUrl(trimmed, pairedOrigins);
        boolean mirror = !paired && isValidOfficialMirrorApkUrl(trimmed);
        JSONArray arr = new JSONArray();
        try {
            JSONObject obj = new JSONObject();
            obj.put("url", trimmed);
            obj.put("source", paired ? "local_host" : (mirror ? "github_mirror" : "github_direct"));
            obj.put("label", paired ? "本机中转" : (mirror ? "GitHub 国内加速" : "GitHub 直连"));
            obj.put("requires_auth", paired);
            arr.put(obj);
        } catch (Throwable ignored) {
        }
        return startDownloadEx(arr.toString(), bearerToken, expectedSha256, apkFileName, pairedOrigins);
    }

    public boolean startDownloadEx(
            String candidatesJson,
            String bearerToken,
            String expectedSha256,
            String apkFileName,
            Set<String> pairedOrigins) {
        final String safeFileName = sanitizeUpdateApkFilename(apkFileName);
        final String cleanToken = bearerToken != null ? bearerToken.trim() : "";
        final String cleanSha = expectedSha256 != null ? expectedSha256.trim().toLowerCase(Locale.US) : "";
        final boolean hasValidSha = isValidSha256Hex(cleanSha);
        final Set<String> safePairedOrigins = (pairedOrigins != null)
                ? Collections.unmodifiableSet(new HashSet<>(pairedOrigins))
                : Collections.emptySet();

        List<Candidate> validated = new ArrayList<>();
        Set<String> seenUrls = new LinkedHashSet<>();
        boolean rejectedPublicDueToMissingSha = false;

        if (candidatesJson != null && !candidatesJson.trim().isEmpty()) {
            try {
                JSONArray arr = new JSONArray(candidatesJson);
                for (int i = 0; i < arr.length(); i++) {
                    JSONObject item = arr.optJSONObject(i);
                    if (item == null) {
                        continue;
                    }
                    String url = item.optString("url", "").trim();
                    if (url.isEmpty() || seenUrls.contains(url)) {
                        continue;
                    }
                    String reqSource = item.optString("source", "").trim();
                    String reqLabel = item.optString("label", "").trim();
                    boolean reqAuth = item.optBoolean("requires_auth", false);

                    if (isValidPairedHostApkUrl(url, safePairedOrigins)) {
                        seenUrls.add(url);
                        String effSource = reqSource.isEmpty() ? "local_host" : reqSource;
                        String effLabel = reqLabel.isEmpty() ? "本机中转" : reqLabel;
                        boolean effAuth = reqAuth || "local_host".equals(effSource);
                        validated.add(new Candidate(url, effSource, effLabel, effAuth, true));
                    } else if (isValidOfficialMirrorApkUrl(url)) {
                        if (!hasValidSha) {
                            rejectedPublicDueToMissingSha = true;
                            continue;
                        }
                        seenUrls.add(url);
                        String effSource = reqSource.isEmpty() ? "github_mirror" : reqSource;
                        String effLabel = reqLabel.isEmpty() ? "GitHub 国内加速" : reqLabel;
                        // Hard security invariant: NEVER attach Bearer auth to non-paired-host URLs
                        validated.add(new Candidate(url, effSource, effLabel, false, false));
                    } else if (isValidOfficialGithubRepoApkUrl(url)) {
                        if (!hasValidSha) {
                            rejectedPublicDueToMissingSha = true;
                            continue;
                        }
                        seenUrls.add(url);
                        String effSource = reqSource.isEmpty() ? "github_direct" : reqSource;
                        String effLabel = reqLabel.isEmpty() ? "GitHub 直连" : reqLabel;
                        // Hard security invariant: NEVER attach Bearer auth to non-paired-host URLs
                        validated.add(new Candidate(url, effSource, effLabel, false, false));
                    }
                }
            } catch (Throwable ignored) {
                emitSimpleError("更新候选源 JSON 解析失败");
                return false;
            }
        }

        if (validated.isEmpty()) {
            String errMsg = rejectedPublicDueToMissingSha
                    ? "直连/镜像更新缺少有效的 64 位 SHA-256 校验值，已拒绝下载"
                    : "更新下载地址未通过安全白名单校验";
            emitSimpleError(errMsg);
            return false;
        }

        synchronized (stateLock) {
            if (active) {
                boolean sameTarget = (hasValidSha && cleanSha.equals(this.expectedSha256))
                        || (!hasValidSha && safeFileName.equals(this.apkFileName));
                if (sameTarget) {
                    emitCurrentSnapshot();
                    return true;
                }
                return false;
            }
            active = true;
            cancelRequested = false;
            readyToInstall = false;
            readyApkFileName = null;
            this.apkFileName = safeFileName;
            this.expectedSha256 = cleanSha;
            this.bytes = 0L;
            this.total = 0L;
            this.percent = 0;
            this.speedBps = 0L;
            this.source = validated.get(0).source;
            this.sourceLabel = validated.get(0).label;
            this.stage = "connecting";
            this.message = "";
        }

        emitCurrentSnapshot();

        try {
            executor.execute(() -> runDownloadPipeline(
                    validated, cleanToken, cleanSha, hasValidSha, safeFileName, safePairedOrigins));
            return true;
        } catch (Throwable t) {
            synchronized (stateLock) {
                active = false;
                stage = "error";
                message = "无法启动更新下载任务";
            }
            emitCurrentSnapshot();
            return false;
        }
    }

    public void cancelDownload() {
        cancelRequested = true;
        disconnectActiveConnAsync();
        removeActiveDownloadManagerTaskAsync();
        synchronized (dmWaitLock) {
            dmWaitLock.notifyAll();
        }
    }

    public boolean hasReadyUpdateApk() {
        String name = readyApkFileName;
        if (!readyToInstall || name == null || name.isEmpty()) {
            return false;
        }
        File f = new File(ApkUpdateProvider.getUpdatesDir(appContext), name);
        if (f.isFile()) {
            return true;
        }
        synchronized (stateLock) {
            readyToInstall = false;
            readyApkFileName = null;
        }
        return false;
    }

    public boolean installReadyUpdateApk(MainActivity activity) {
        if (activity == null || activity.isFinishing() || activity.isDestroyed()) {
            return false;
        }
        String name = readyApkFileName;
        if (!readyToInstall || name == null || name.isEmpty()) {
            return false;
        }
        File apkFile = new File(ApkUpdateProvider.getUpdatesDir(appContext), name);
        if (!apkFile.isFile()) {
            synchronized (stateLock) {
                readyToInstall = false;
                readyApkFileName = null;
                stage = "error";
                message = "更新包缓存已失效，请重新下载";
            }
            emitCurrentSnapshot();
            return false;
        }
        mainHandler.post(() -> activity.launchApkInstallerFromManager(apkFile));
        return true;
    }

    public void onUnknownSourcesResult(MainActivity activity) {
        if (activity == null || activity.isFinishing() || activity.isDestroyed()) {
            return;
        }
        String name = readyApkFileName;
        if (name != null && !name.isEmpty() && activity.getPackageManager().canRequestPackageInstalls()) {
            File apkFile = new File(ApkUpdateProvider.getUpdatesDir(appContext), name);
            if (apkFile.isFile()) {
                activity.launchApkInstallerFromManager(apkFile);
            } else {
                synchronized (stateLock) {
                    readyToInstall = false;
                    readyApkFileName = null;
                    stage = "error";
                    message = "更新包缓存已失效，请重新下载";
                }
                emitCurrentSnapshot();
            }
        }
    }

    void notifyInstallerState(String newStage, String msg, boolean clearReady) {
        synchronized (stateLock) {
            this.stage = newStage;
            this.message = msg != null ? msg : "";
            if (clearReady) {
                this.readyToInstall = false;
                this.readyApkFileName = null;
            }
        }
        emitCurrentSnapshot();
    }

    public String getUpdateDownloadStateJson() {
        // Revalidate ready APK on disk before returning snapshot
        synchronized (stateLock) {
            if (readyToInstall) {
                String name = readyApkFileName;
                File f = (name != null && !name.isEmpty())
                        ? new File(ApkUpdateProvider.getUpdatesDir(appContext), name)
                        : null;
                if (f == null || !f.isFile()) {
                    readyToInstall = false;
                    readyApkFileName = null;
                    if ("ready".equals(stage) || "installing".equals(stage)) {
                        stage = "idle";
                    }
                }
            }
            return buildSnapshotJsonLocked().toString();
        }
    }

    // -------------------------------------------------------------------------
    // Core Download Pipeline
    // -------------------------------------------------------------------------

    private void runDownloadPipeline(
            List<Candidate> candidates,
            String bearerToken,
            String expectedSha,
            boolean hasValidSha,
            String safeFileName,
            Set<String> pairedOrigins) {
        try {
            File updatesDir = ApkUpdateProvider.getUpdatesDir(appContext);
            if (!updatesDir.exists() && !updatesDir.mkdirs()) {
                throw new IOException("无法创建更新缓存目录");
            }

            // Fast path: if an already verified APK with matching SHA-256 exists on disk, skip downloading!
            if (hasValidSha) {
                File cachedApk = findVerifiedCachedApk(updatesDir, safeFileName, expectedSha);
                if (cachedApk != null) {
                    completeVerifiedApk(cachedApk, candidates.get(0));
                    return;
                }
            }

            String partStem = hasValidSha ? expectedSha.substring(0, 16) : sanitizePartStem(safeFileName);
            File partFile = new File(updatesDir, partStem + ".part");
            cleanupStaleFiles(updatesDir, safeFileName, partFile.getName());

            String lastError = "所有更新下载源均不可用";
            for (int idx = 0; idx < candidates.size(); idx++) {
                if (cancelRequested || Thread.currentThread().isInterrupted()) {
                    markCancelled(partFile);
                    return;
                }
                Candidate cand = candidates.get(idx);
                if (idx > 0) {
                    updateStateAndEmit(
                            "fallback",
                            bytes,
                            total,
                            percent,
                            0L,
                            cand.source,
                            cand.label,
                            "正在切换备用源（" + cand.label + "）…");
                }
                updateStateAndEmit(
                        "connecting",
                        0L,
                        0L,
                        0,
                        0L,
                        cand.source,
                        cand.label,
                        "");

                try {
                    File verifiedFile = null;
                    boolean useDm = !cand.isPairedHost && !cand.requiresAuth && isDownloadManagerAvailable();
                    if (useDm) {
                        try {
                            verifiedFile = downloadCandidateViaDownloadManager(
                                    cand, expectedSha, safeFileName, updatesDir);
                        } catch (DmUnavailableException dmErr) {
                            verifiedFile = downloadCandidateViaResumableHttp(
                                    cand, "", expectedSha, hasValidSha,
                                    safeFileName, updatesDir, partFile, pairedOrigins);
                        }
                    } else {
                        verifiedFile = downloadCandidateViaResumableHttp(
                                cand,
                                cand.isPairedHost ? bearerToken : "",
                                expectedSha,
                                hasValidSha,
                                safeFileName,
                                updatesDir,
                                partFile,
                                pairedOrigins);
                    }
                    if (cancelRequested || Thread.currentThread().isInterrupted()) {
                        safeDeleteFile(verifiedFile);
                        markCancelled(partFile);
                        return;
                    }
                    if (verifiedFile != null && verifiedFile.isFile()) {
                        safeDeleteFile(partFile);
                        completeVerifiedApk(verifiedFile, cand);
                        return;
                    }
                } catch (CancelException ce) {
                    markCancelled(partFile);
                    return;
                } catch (Throwable t) {
                    if (cancelRequested || Thread.currentThread().isInterrupted()) {
                        markCancelled(partFile);
                        return;
                    }
                    String msg = t.getMessage();
                    lastError = (msg != null && !msg.trim().isEmpty())
                            ? (cand.label + "：" + msg.trim())
                            : (cand.label + "：" + t.getClass().getSimpleName());
                }
            }

            synchronized (stateLock) {
                active = false;
                stage = "error";
                speedBps = 0L;
                message = lastError;
            }
            emitCurrentSnapshot();
        } catch (Throwable t) {
            if (cancelRequested || Thread.currentThread().isInterrupted()) {
                synchronized (stateLock) {
                    active = false;
                    stage = "cancelled";
                    speedBps = 0L;
                    message = "";
                }
                emitCurrentSnapshot();
            } else {
                String msg = t.getMessage();
                synchronized (stateLock) {
                    active = false;
                    stage = "error";
                    speedBps = 0L;
                    message = (msg != null && !msg.trim().isEmpty()) ? msg : t.getClass().getSimpleName();
                }
                emitCurrentSnapshot();
            }
        } finally {
            activeConn = null;
            activeDownloadManagerId = -1L;
            activeDmTempFile = null;
        }
    }

    private void markCancelled(File partFile) {
        safeDeleteFile(partFile);
        synchronized (stateLock) {
            active = false;
            stage = "cancelled";
            speedBps = 0L;
            message = "";
        }
        emitCurrentSnapshot();
    }

    private void completeVerifiedApk(File finalApkFile, Candidate cand) {
        long size = finalApkFile.length();
        synchronized (stateLock) {
            active = false;
            bytes = size;
            total = size;
            percent = 100;
            speedBps = 0L;
            source = cand != null ? cand.source : source;
            sourceLabel = cand != null ? cand.label : sourceLabel;
            stage = "ready";
            message = "";
            apkFileName = finalApkFile.getName();
            readyToInstall = true;
            readyApkFileName = finalApkFile.getName();
        }
        emitCurrentSnapshot();

        if (isActivityForeground()) {
            final MainActivity act = activityRef.get();
            if (act != null && !act.isFinishing() && !act.isDestroyed()) {
                mainHandler.post(() -> {
                    if (!act.isFinishing() && !act.isDestroyed() && isActivityForeground()) {
                        act.launchApkInstallerFromManager(finalApkFile);
                    }
                });
            }
        }
    }

    private File findVerifiedCachedApk(File updatesDir, String safeFileName, String expectedSha) {
        File direct = new File(updatesDir, safeFileName);
        if (direct.isFile() && direct.length() > 0L && direct.length() <= MAX_APK_UPDATE_BYTES) {
            if (verifyFileShaAndPackage(direct, expectedSha)) {
                return direct;
            }
            safeDeleteFile(direct);
        }
        return null;
    }

    private boolean verifyFileShaAndPackage(File apkFile, String expectedSha) {
        if (apkFile == null || !apkFile.isFile()) {
            return false;
        }
        try {
            if (expectedSha != null && !expectedSha.isEmpty()) {
                String sha = computeFileSha256(apkFile);
                if (!expectedSha.equals(sha)) {
                    return false;
                }
            }
            PackageInfo info = parseApkArchiveInfo(apkFile.getAbsolutePath());
            return info != null
                    && EXPECTED_PACKAGE_NAME.equals(info.packageName)
                    && appContext.getPackageName().equals(info.packageName);
        } catch (Throwable ignored) {
            return false;
        }
    }

    // -------------------------------------------------------------------------
    // Primary Engine: System DownloadManager (Public GitHub & Mirrors)
    // -------------------------------------------------------------------------

    private boolean isDownloadManagerAvailable() {
        try {
            DownloadManager dm = (DownloadManager) appContext.getSystemService(Context.DOWNLOAD_SERVICE);
            if (dm == null) {
                return false;
            }
            int state = appContext.getPackageManager()
                    .getApplicationEnabledSetting("com.android.providers.downloads");
            return state != PackageManager.COMPONENT_ENABLED_STATE_DISABLED
                    && state != PackageManager.COMPONENT_ENABLED_STATE_DISABLED_USER
                    && state != PackageManager.COMPONENT_ENABLED_STATE_DISABLED_UNTIL_USED;
        } catch (Throwable ignored) {
            return appContext.getSystemService(Context.DOWNLOAD_SERVICE) != null;
        }
    }

    private void preflightPublicCandidate(Candidate cand) throws IOException, CancelException {
        String currentUrl = cand.url;
        HttpURLConnection conn = null;
        try {
            for (int hop = 0; hop <= MAX_REDIRECT_HOPS; hop++) {
                if (cancelRequested || Thread.currentThread().isInterrupted()) {
                    throw new CancelException();
                }
                HttpURLConnection next = (HttpURLConnection) new URL(currentUrl).openConnection();
                next.setInstanceFollowRedirects(false);
                next.setRequestMethod("GET");
                next.setConnectTimeout(PREFLIGHT_TIMEOUT_MS);
                next.setReadTimeout(PREFLIGHT_TIMEOUT_MS);
                next.setUseCaches(false);
                next.setRequestProperty("Connection", "close");
                next.setRequestProperty("Range", "bytes=0-0");
                next.setRequestProperty("Accept", ApkUpdateProvider.APK_MIME_TYPE + ", application/octet-stream, */*");
                // NEVER attach Authorization header to public candidates
                conn = next;
                activeConn = next;

                int code = conn.getResponseCode();
                if (isRedirectCode(code)) {
                    String loc = conn.getHeaderField("Location");
                    conn.disconnect();
                    activeConn = null;
                    conn = null;
                    if (loc == null || loc.trim().isEmpty() || hop == MAX_REDIRECT_HOPS) {
                        throw new IOException("重定向无效或次数过多");
                    }
                    String resolved = new URL(new URL(currentUrl), loc.trim()).toString();
                    if (!isValidRedirectTarget(currentUrl, resolved, false, null, null)) {
                        throw new SecurityException("已阻止不安全的下载重定向");
                    }
                    currentUrl = resolved;
                    continue;
                }
                if (code == HttpURLConnection.HTTP_OK
                        || code == HttpURLConnection.HTTP_PARTIAL
                        || code == 416) {
                    long len = conn.getContentLengthLong();
                    if (code == HttpURLConnection.HTTP_OK && len > MAX_APK_UPDATE_BYTES) {
                        throw new IOException("更新包体积超过 50MB 安全限制");
                    }
                    return;
                }
                throw new IOException("HTTP " + code);
            }
            throw new IOException("重定向次数过多");
        } finally {
            activeConn = null;
            if (conn != null) {
                try {
                    conn.disconnect();
                } catch (Throwable ignored) {
                }
            }
        }
    }

    @SuppressLint("UnspecifiedRegisterReceiverFlag")
    private static void registerDownloadReceiver(
            Context ctx, BroadcastReceiver receiver, IntentFilter filter) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            ctx.registerReceiver(receiver, filter, Context.RECEIVER_EXPORTED);
        } else {
            ctx.registerReceiver(receiver, filter);
        }
    }

    private File downloadCandidateViaDownloadManager(
            Candidate cand,
            String expectedSha,
            String safeFileName,
            File updatesDir) throws IOException, CancelException, DmUnavailableException {
        // Pre-flight check validates redirect allowlist & detects 404/dead mirrors in <8s
        preflightPublicCandidate(cand);

        if (cancelRequested || Thread.currentThread().isInterrupted()) {
            throw new CancelException();
        }

        DownloadManager dm = (DownloadManager) appContext.getSystemService(Context.DOWNLOAD_SERVICE);
        if (dm == null) {
            throw new DmUnavailableException("系统下载服务不可用");
        }

        File extDlDir = appContext.getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS);
        if (extDlDir == null) {
            throw new DmUnavailableException("应用外部下载目录不可用");
        }
        File extApkDir = new File(extDlDir, "apk_updates");
        if (!extApkDir.exists() && !extApkDir.mkdirs()) {
            throw new DmUnavailableException("无法创建外部下载临时目录");
        }
        cleanupExternalDmTempDir(extApkDir);

        String shaPrefix = isValidSha256Hex(expectedSha) ? expectedSha.substring(0, 12) : "apk";
        String tempName = "dm_" + shaPrefix + "_" + System.currentTimeMillis() + ".apk";
        File expectedExtFile = new File(extApkDir, tempName);
        activeDmTempFile = expectedExtFile;

        DownloadManager.Request req = new DownloadManager.Request(Uri.parse(cand.url));
        req.setTitle(safeFileName);
        req.setDescription(cand.label);
        req.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE);
        req.setAllowedOverMetered(true);
        req.setAllowedOverRoaming(true);
        req.setDestinationInExternalFilesDir(
                appContext, Environment.DIRECTORY_DOWNLOADS, "apk_updates/" + tempName);
        // Hard invariant: NEVER attach Authorization header to DownloadManager public requests

        final long dmId;
        try {
            dmId = dm.enqueue(req);
        } catch (Throwable t) {
            activeDmTempFile = null;
            throw new DmUnavailableException("无法加入系统下载队列: " + t.getMessage());
        }
        activeDownloadManagerId = dmId;

        DownloadCompleteReceiver receiver = new DownloadCompleteReceiver(dmId, dmWaitLock);

        boolean receiverRegistered = false;
        boolean finishedOk = false;
        String localUriStr = null;
        try {
            registerDownloadReceiver(
                    appContext, receiver, new IntentFilter(DownloadManager.ACTION_DOWNLOAD_COMPLETE));
            receiverRegistered = true;

            long startMs = SystemClock.elapsedRealtime();
            long prevSampleMs = startMs;
            long prevBytes = 0L;
            double ewmaBps = -1.0;
            long windowStartMs = startMs;
            long windowStartBytes = 0L;
            long lowSpeedStartMs = 0L;

            while (true) {
                if (cancelRequested || Thread.currentThread().isInterrupted()) {
                    removeDmEntryQuietly(dm, dmId);
                    safeDeleteFile(expectedExtFile);
                    throw new CancelException();
                }

                int status = -1;
                long dlBytes = 0L;
                long totalBytes = 0L;
                int reason = 0;

                DownloadManager.Query q = new DownloadManager.Query().setFilterById(dmId);
                try (Cursor c = dm.query(q)) {
                    if (c == null || !c.moveToFirst()) {
                        throw new IOException("系统下载任务已中断");
                    }
                    int colStatus = c.getColumnIndex(DownloadManager.COLUMN_STATUS);
                    int colDl = c.getColumnIndex(DownloadManager.COLUMN_BYTES_DOWNLOADED_SO_FAR);
                    int colTot = c.getColumnIndex(DownloadManager.COLUMN_TOTAL_SIZE_BYTES);
                    int colReason = c.getColumnIndex(DownloadManager.COLUMN_REASON);
                    int colLocalUri = c.getColumnIndex(DownloadManager.COLUMN_LOCAL_URI);

                    status = colStatus >= 0 ? c.getInt(colStatus) : -1;
                    dlBytes = colDl >= 0 ? Math.max(0L, c.getLong(colDl)) : 0L;
                    totalBytes = colTot >= 0 ? Math.max(0L, c.getLong(colTot)) : 0L;
                    reason = colReason >= 0 ? c.getInt(colReason) : 0;
                    if (colLocalUri >= 0) {
                        localUriStr = c.getString(colLocalUri);
                    }
                }

                if (totalBytes > MAX_APK_UPDATE_BYTES || dlBytes > MAX_APK_UPDATE_BYTES) {
                    removeDmEntryQuietly(dm, dmId);
                    safeDeleteFile(expectedExtFile);
                    throw new IOException("更新包体积超过 50MB 安全限制");
                }

                long now = SystemClock.elapsedRealtime();

                if (status == DownloadManager.STATUS_SUCCESSFUL) {
                    long finalLen = Math.max(dlBytes, totalBytes);
                    updateStateAndEmit(
                            "downloading",
                            finalLen,
                            finalLen,
                            100,
                            Math.max(0L, Math.round(ewmaBps > 0.0 ? ewmaBps : 0.0)),
                            cand.source,
                            cand.label,
                            "");
                    finishedOk = true;
                    break;
                }

                if (status == DownloadManager.STATUS_FAILED) {
                    removeDmEntryQuietly(dm, dmId);
                    safeDeleteFile(expectedExtFile);
                    throw new IOException("下载失败 (code " + reason + ")");
                }

                // Compute EWMA speed
                long dt = now - prevSampleMs;
                if (dt >= 250L) {
                    long delta = Math.max(0L, dlBytes - prevBytes);
                    double instBps = ((double) delta * 1000.0) / (double) Math.max(1L, dt);
                    if (ewmaBps < 0.0) {
                        if (dlBytes > 0L) {
                            ewmaBps = instBps;
                        }
                    } else {
                        ewmaBps = 0.35 * instBps + 0.65 * ewmaBps;
                    }
                    prevBytes = dlBytes;
                    prevSampleMs = now;
                }

                // Watchdog 1: stuck at 0 bytes (PENDING/PAUSED/RUNNING) > 15s
                if (dlBytes <= 0L && (now - startMs) > DM_PENDING_ZERO_TIMEOUT_MS) {
                    removeDmEntryQuietly(dm, dmId);
                    safeDeleteFile(expectedExtFile);
                    throw new IOException("连接超时，无下载响应");
                }

                // Watchdog 2: stalled < 2 KB/s for > 20s (evaluated over >= 2s sliding windows)
                long winDt = now - windowStartMs;
                if (winDt >= 2_000L) {
                    double winBps = ((double) Math.max(0L, dlBytes - windowStartBytes) * 1000.0)
                            / (double) winDt;
                    if (winBps < DM_STALL_MIN_BPS) {
                        if (lowSpeedStartMs == 0L) {
                            lowSpeedStartMs = windowStartMs;
                        } else if ((now - lowSpeedStartMs) > DM_STALL_THRESHOLD_MS) {
                            removeDmEntryQuietly(dm, dmId);
                            safeDeleteFile(expectedExtFile);
                            throw new IOException("下载速度过慢或停滞");
                        }
                    } else {
                        lowSpeedStartMs = 0L;
                    }
                    windowStartMs = now;
                    windowStartBytes = dlBytes;
                }

                int pct = (totalBytes > 0L)
                        ? (int) Math.min(99L, Math.max(0L, (dlBytes * 100L) / totalBytes))
                        : 0;
                long dispSpeed = Math.max(0L, Math.round(ewmaBps > 0.0 ? ewmaBps : 0.0));
                String curStage = (dlBytes > 0L || status == DownloadManager.STATUS_RUNNING)
                        ? "downloading"
                        : "connecting";
                updateStateAndEmit(curStage, dlBytes, totalBytes, pct, dispSpeed, cand.source, cand.label, "");

                synchronized (dmWaitLock) {
                    if (!cancelRequested) {
                        try {
                            dmWaitLock.wait(DM_POLL_INTERVAL_MS);
                        } catch (InterruptedException ie) {
                            Thread.currentThread().interrupt();
                            removeDmEntryQuietly(dm, dmId);
                            safeDeleteFile(expectedExtFile);
                            throw new CancelException();
                        }
                    }
                }
            }
        } finally {
            if (receiverRegistered) {
                try {
                    appContext.unregisterReceiver(receiver);
                } catch (Throwable ignored) {
                }
            }
        }

        if (!finishedOk) {
            removeDmEntryQuietly(dm, dmId);
            safeDeleteFile(expectedExtFile);
            throw new IOException("系统下载未完成");
        }

        // Verify downloaded APK & copy into private ApkUpdateProvider cache directory
        updateStateAndEmit("verifying", bytes, total, 100, 0L, cand.source, cand.label, "");

        File verifyFile = new File(updatesDir, ".verify-" + safeFileName);
        File finalFile = new File(updatesDir, safeFileName);
        safeDeleteFile(verifyFile);

        try {
            long copiedBytes = copyDownloadedDmFileToTarget(dm, dmId, localUriStr, expectedExtFile, verifyFile);
            if (copiedBytes <= 0L || copiedBytes > MAX_APK_UPDATE_BYTES) {
                throw new IOException("下载的更新包大小异常");
            }

            if (cancelRequested || Thread.currentThread().isInterrupted()) {
                throw new CancelException();
            }

            String computedSha = computeFileSha256(verifyFile);
            if (!expectedSha.equals(computedSha)) {
                throw new IOException("安装包校验失败（SHA-256 不匹配）");
            }

            PackageInfo archiveInfo = parseApkArchiveInfo(verifyFile.getAbsolutePath());
            if (archiveInfo == null
                    || !EXPECTED_PACKAGE_NAME.equals(archiveInfo.packageName)
                    || !appContext.getPackageName().equals(archiveInfo.packageName)) {
                throw new IOException("更新包解析失败或应用包名不匹配");
            }

            if (cancelRequested || Thread.currentThread().isInterrupted()) {
                throw new CancelException();
            }

            if (!moveFileAtomically(verifyFile, finalFile)) {
                throw new IOException("无法保存已校验的更新包文件");
            }
            return finalFile;
        } catch (CancelException ce) {
            safeDeleteFile(verifyFile);
            throw ce;
        } catch (Throwable t) {
            safeDeleteFile(verifyFile);
            if (t instanceof IOException) {
                throw (IOException) t;
            }
            throw new IOException(t.getMessage() != null ? t.getMessage() : t.getClass().getSimpleName(), t);
        } finally {
            removeDmEntryQuietly(dm, dmId);
            safeDeleteFile(expectedExtFile);
            activeDownloadManagerId = -1L;
            activeDmTempFile = null;
        }
    }

    private long copyDownloadedDmFileToTarget(
            DownloadManager dm,
            long dmId,
            String localUriStr,
            File expectedExtFile,
            File dstFile) throws IOException, CancelException {
        InputStream in = null;
        ParcelFileDescriptor pfd = null;
        try {
            if (expectedExtFile != null && expectedExtFile.isFile() && expectedExtFile.length() > 0L) {
                in = new FileInputStream(expectedExtFile);
            } else if (localUriStr != null && !localUriStr.trim().isEmpty()) {
                Uri localUri = Uri.parse(localUriStr.trim());
                if ("file".equalsIgnoreCase(localUri.getScheme()) && localUri.getPath() != null) {
                    File f = new File(localUri.getPath());
                    if (f.isFile()) {
                        in = new FileInputStream(f);
                    }
                } else {
                    in = appContext.getContentResolver().openInputStream(localUri);
                }
            }
            if (in == null) {
                pfd = dm.openDownloadedFile(dmId);
                if (pfd != null) {
                    in = new ParcelFileDescriptor.AutoCloseInputStream(pfd);
                    pfd = null;
                }
            }
            if (in == null) {
                throw new IOException("无法读取系统下载的更新包文件");
            }

            long totalCopied = 0L;
            try (InputStream src = in; FileOutputStream out = new FileOutputStream(dstFile)) {
                byte[] buf = new byte[32768];
                int n;
                while ((n = src.read(buf)) != -1) {
                    if (cancelRequested || Thread.currentThread().isInterrupted()) {
                        throw new CancelException();
                    }
                    totalCopied += n;
                    if (totalCopied > MAX_APK_UPDATE_BYTES) {
                        throw new IOException("更新包体积超过 50MB 安全限制");
                    }
                    out.write(buf, 0, n);
                }
                out.flush();
            }
            return totalCopied;
        } finally {
            if (pfd != null) {
                try {
                    pfd.close();
                } catch (Throwable ignored) {
                }
            }
        }
    }

    // -------------------------------------------------------------------------
    // Secondary / Fallback Engine: Resumable HTTP Range HttpURLConnection
    // -------------------------------------------------------------------------

    private File downloadCandidateViaResumableHttp(
            Candidate cand,
            String bearerToken,
            String expectedSha,
            boolean hasValidSha,
            String safeFileName,
            File updatesDir,
            File partFile,
            Set<String> pairedOrigins) throws IOException, CancelException {
        String initialOrigin = extractOrigin(cand.url);
        if (initialOrigin == null) {
            throw new SecurityException("无效的更新源地址");
        }

        boolean retried416 = false;
        String lastErr = "下载失败";

        for (int attempt = 1; attempt <= HTTP_MAX_ATTEMPTS; attempt++) {
            if (cancelRequested || Thread.currentThread().isInterrupted()) {
                throw new CancelException();
            }

            long existingBytes = 0L;
            if (partFile.isFile()) {
                long len = partFile.length();
                if (len > 0L && len < MAX_APK_UPDATE_BYTES) {
                    existingBytes = len;
                } else if (len >= MAX_APK_UPDATE_BYTES) {
                    safeDeleteFile(partFile);
                }
            }

            HttpURLConnection conn = null;
            try {
                String currentUrl = cand.url;
                int statusCode = -1;

                for (int hop = 0; hop <= MAX_REDIRECT_HOPS; hop++) {
                    if (cancelRequested || Thread.currentThread().isInterrupted()) {
                        throw new CancelException();
                    }
                    HttpURLConnection nextConn = (HttpURLConnection) new URL(currentUrl).openConnection();
                    nextConn.setInstanceFollowRedirects(false);
                    nextConn.setRequestMethod("GET");
                    nextConn.setConnectTimeout(HTTP_CONNECT_TIMEOUT_MS);
                    nextConn.setReadTimeout(HTTP_READ_TIMEOUT_MS);
                    nextConn.setUseCaches(false);
                    if (attempt > 1) {
                        nextConn.setRequestProperty("Connection", "close");
                    }
                    nextConn.setRequestProperty(
                            "Accept", ApkUpdateProvider.APK_MIME_TYPE + ", application/octet-stream");
                    if (existingBytes > 0L) {
                        nextConn.setRequestProperty("Range", "bytes=" + existingBytes + "-");
                    }
                    // Hard security invariant: ONLY send Bearer token to original paired-host origin
                    String curOrigin = extractOrigin(currentUrl);
                    if (cand.isPairedHost
                            && cand.requiresAuth
                            && bearerToken != null
                            && !bearerToken.isEmpty()
                            && curOrigin != null
                            && curOrigin.equals(initialOrigin)) {
                        nextConn.setRequestProperty("Authorization", "Bearer " + bearerToken);
                    }

                    conn = nextConn;
                    activeConn = nextConn;

                    statusCode = conn.getResponseCode();
                    if (isRedirectCode(statusCode)) {
                        String location = conn.getHeaderField("Location");
                        conn.disconnect();
                        activeConn = null;
                        conn = null;
                        if (location == null || location.trim().isEmpty() || hop == MAX_REDIRECT_HOPS) {
                            throw new IOException("更新下载重定向无效或次数过多");
                        }
                        String resolvedUrl = new URL(new URL(currentUrl), location.trim()).toString();
                        if (!isValidRedirectTarget(
                                currentUrl, resolvedUrl, cand.isPairedHost, initialOrigin, pairedOrigins)) {
                            throw new SecurityException("已阻止不安全的跨源或降级重定向");
                        }
                        currentUrl = resolvedUrl;
                        continue;
                    }
                    break;
                }

                if (statusCode == 416) {
                    safeDeleteFile(partFile);
                    if (!retried416) {
                        retried416 = true;
                        // Retry once from byte 0 without consuming a failure attempt
                        attempt = Math.max(0, attempt - 1);
                        continue;
                    }
                    throw new IOException("HTTP 416 Range Not Satisfiable");
                }

                if (statusCode != HttpURLConnection.HTTP_OK && statusCode != HttpURLConnection.HTTP_PARTIAL) {
                    boolean retryable = (statusCode == 408 || statusCode == 429
                            || (statusCode >= 500 && statusCode < 600));
                    lastErr = "HTTP " + statusCode;
                    if (!retryable || attempt >= HTTP_MAX_ATTEMPTS) {
                        throw new IOException("更新包下载失败 (" + lastErr + ")");
                    }
                    sleepInterruptibly(attempt == 1 ? 800L : 1800L);
                    continue;
                }

                boolean appendMode = false;
                long expectedTotalBytes = -1L;
                long startOffset = 0L;

                if (statusCode == HttpURLConnection.HTTP_PARTIAL && existingBytes > 0L) {
                    String contentRange = conn.getHeaderField("Content-Range");
                    Matcher m = contentRange != null
                            ? CONTENT_RANGE_PATTERN.matcher(contentRange.trim())
                            : null;
                    if (m != null && m.matches()) {
                        long rangeStart = Long.parseLong(m.group(1));
                        long rangeEnd = Long.parseLong(m.group(2));
                        String totalStr = m.group(3);
                        long parsedTotal = "*".equals(totalStr) ? -1L : Long.parseLong(totalStr);
                        if (rangeStart == existingBytes && rangeEnd >= rangeStart) {
                            appendMode = true;
                            startOffset = existingBytes;
                            expectedTotalBytes = parsedTotal > 0L
                                    ? parsedTotal
                                    : (rangeEnd + 1L);
                        }
                    }
                    if (!appendMode) {
                        // Server returned unexpected 206 range; restart cleanly from 0
                        safeDeleteFile(partFile);
                        if (!retried416) {
                            retried416 = true;
                            attempt = Math.max(0, attempt - 1);
                            continue;
                        }
                        throw new IOException("服务端断点续传响应范围异常");
                    }
                } else {
                    long contentLength = conn.getContentLengthLong();
                    expectedTotalBytes = contentLength > 0L ? contentLength : -1L;
                }

                if (expectedTotalBytes > MAX_APK_UPDATE_BYTES) {
                    safeDeleteFile(partFile);
                    throw new IOException("更新包体积超过 50MB 安全限制");
                }

                String headerSha = conn.getHeaderField("X-APK-SHA256");
                String cleanHeaderSha = (headerSha != null) ? headerSha.trim().toLowerCase(Locale.US) : "";

                long downloaded = startOffset;
                long lastEmitMs = SystemClock.elapsedRealtime();
                long lastSampleMs = lastEmitMs;
                long lastSampleBytes = downloaded;
                double ewmaBps = -1.0;

                int initPct = (expectedTotalBytes > 0L)
                        ? (int) Math.min(99L, Math.max(0L, (downloaded * 100L) / expectedTotalBytes))
                        : 0;
                updateStateAndEmit(
                        "downloading",
                        downloaded,
                        Math.max(0L, expectedTotalBytes),
                        initPct,
                        0L,
                        cand.source,
                        cand.label,
                        "");

                try (InputStream in = conn.getInputStream();
                     FileOutputStream out = new FileOutputStream(partFile, appendMode)) {
                    byte[] buf = new byte[16384];
                    int read;
                    while ((read = in.read(buf)) != -1) {
                        if (cancelRequested || Thread.currentThread().isInterrupted()) {
                            throw new CancelException();
                        }
                        downloaded += read;
                        if (downloaded > MAX_APK_UPDATE_BYTES) {
                            safeDeleteFile(partFile);
                            throw new IOException("更新包体积超过 50MB 安全限制");
                        }
                        out.write(buf, 0, read);

                        long now = SystemClock.elapsedRealtime();
                        long dt = now - lastSampleMs;
                        if (dt >= 200L) {
                            long dBytes = Math.max(0L, downloaded - lastSampleBytes);
                            double instBps = ((double) dBytes * 1000.0) / (double) Math.max(1L, dt);
                            ewmaBps = (ewmaBps < 0.0) ? instBps : (0.35 * instBps + 0.65 * ewmaBps);
                            lastSampleMs = now;
                            lastSampleBytes = downloaded;
                        }
                        if (now - lastEmitMs >= 200L) {
                            lastEmitMs = now;
                            int pct = (expectedTotalBytes > 0L)
                                    ? (int) Math.min(99L, Math.max(0L, (downloaded * 100L) / expectedTotalBytes))
                                    : 0;
                            long dispSpeed = Math.max(0L, Math.round(ewmaBps > 0.0 ? ewmaBps : 0.0));
                            updateStateAndEmit(
                                    "downloading",
                                    downloaded,
                                    Math.max(0L, expectedTotalBytes),
                                    pct,
                                    dispSpeed,
                                    cand.source,
                                    cand.label,
                                    "");
                        }
                    }
                    out.flush();
                }

                if (cancelRequested || Thread.currentThread().isInterrupted()) {
                    throw new CancelException();
                }

                if (downloaded <= 0L) {
                    safeDeleteFile(partFile);
                    throw new IOException("下载的更新包为空");
                }

                // Short read -> keep partFile intact so next attempt resumes via HTTP Range!
                if (expectedTotalBytes > 0L && downloaded < expectedTotalBytes) {
                    lastErr = "连接提前中断 (" + downloaded + "/" + expectedTotalBytes + ")";
                    if (attempt < HTTP_MAX_ATTEMPTS) {
                        sleepInterruptibly(attempt == 1 ? 800L : 1800L);
                        continue;
                    }
                    throw new IOException("更新包下载不完整，请重试");
                }

                if (expectedTotalBytes > 0L && downloaded > expectedTotalBytes) {
                    safeDeleteFile(partFile);
                    throw new IOException("下载字节数超出预期长度");
                }

                updateStateAndEmit("verifying", downloaded, downloaded, 100, 0L, cand.source, cand.label, "");

                String computedSha = computeFileSha256(partFile);
                if (hasValidSha && !expectedSha.equals(computedSha)) {
                    safeDeleteFile(partFile);
                    throw new IOException("安装包校验失败（SHA-256 不匹配）");
                }
                if (!cleanHeaderSha.isEmpty() && isValidSha256Hex(cleanHeaderSha) && !cleanHeaderSha.equals(computedSha)) {
                    safeDeleteFile(partFile);
                    throw new IOException("安装包传输校验失败（响应头 SHA-256 不匹配）");
                }

                File verifyFile = new File(updatesDir, ".verify-" + safeFileName);
                File finalFile = new File(updatesDir, safeFileName);
                safeDeleteFile(verifyFile);

                if (!moveFileAtomically(partFile, verifyFile)) {
                    safeDeleteFile(verifyFile);
                    throw new IOException("无法校验更新包文件");
                }

                PackageInfo archiveInfo = parseApkArchiveInfo(verifyFile.getAbsolutePath());
                if (archiveInfo == null
                        || !EXPECTED_PACKAGE_NAME.equals(archiveInfo.packageName)
                        || !appContext.getPackageName().equals(archiveInfo.packageName)) {
                    safeDeleteFile(verifyFile);
                    throw new IOException("更新包解析失败或应用包名不匹配");
                }

                if (cancelRequested || Thread.currentThread().isInterrupted()) {
                    safeDeleteFile(verifyFile);
                    throw new CancelException();
                }

                if (!moveFileAtomically(verifyFile, finalFile)) {
                    safeDeleteFile(verifyFile);
                    throw new IOException("无法保存更新包文件");
                }
                return finalFile;
            } catch (CancelException ce) {
                throw ce;
            } catch (SecurityException se) {
                throw se;
            } catch (Throwable t) {
                if (cancelRequested || Thread.currentThread().isInterrupted()) {
                    throw new CancelException();
                }
                lastErr = (t.getMessage() != null && !t.getMessage().trim().isEmpty())
                        ? t.getMessage().trim()
                        : t.getClass().getSimpleName();
                boolean nonRetryable = (t instanceof IllegalArgumentException);
                if (nonRetryable || attempt >= HTTP_MAX_ATTEMPTS) {
                    if (t instanceof IOException) {
                        throw (IOException) t;
                    }
                    throw new IOException(lastErr, t);
                }
                // Preserve partFile across transient network retries for HTTP Range resume!
                sleepInterruptibly(attempt == 1 ? 800L : 1800L);
            } finally {
                activeConn = null;
                if (conn != null) {
                    try {
                        conn.disconnect();
                    } catch (Throwable ignored) {
                    }
                }
            }
        }
        throw new IOException(lastErr);
    }

    // -------------------------------------------------------------------------
    // Helpers
    // -------------------------------------------------------------------------

    private static final class DownloadCompleteReceiver extends BroadcastReceiver {
        private final long targetDownloadId;
        private final Object wakeLock;

        DownloadCompleteReceiver(long targetDownloadId, Object wakeLock) {
            this.targetDownloadId = targetDownloadId;
            this.wakeLock = wakeLock;
        }

        @Override
        public void onReceive(Context context, Intent intent) {
            if (intent != null
                    && DownloadManager.ACTION_DOWNLOAD_COMPLETE.equals(intent.getAction())) {
                long finishedId = intent.getLongExtra(DownloadManager.EXTRA_DOWNLOAD_ID, -1L);
                if (finishedId == targetDownloadId) {
                    synchronized (wakeLock) {
                        wakeLock.notifyAll();
                    }
                }
            }
        }
    }

    private static final class CancelException extends Exception {
    }

    private static final class DmUnavailableException extends Exception {
        DmUnavailableException(String msg) {
            super(msg);
        }
    }

    private static boolean isRedirectCode(int code) {
        return code == HttpURLConnection.HTTP_MOVED_PERM
                || code == HttpURLConnection.HTTP_MOVED_TEMP
                || code == HttpURLConnection.HTTP_SEE_OTHER
                || code == 307
                || code == 308;
    }

    private void sleepInterruptibly(long ms) throws CancelException {
        try {
            Thread.sleep(ms);
        } catch (InterruptedException ie) {
            Thread.currentThread().interrupt();
            throw new CancelException();
        }
        if (cancelRequested) {
            throw new CancelException();
        }
    }

    private void updateStateAndEmit(
            String newStage,
            long newBytes,
            long newTotal,
            int newPercent,
            long newSpeedBps,
            String newSource,
            String newSourceLabel,
            String newMessage) {
        synchronized (stateLock) {
            this.stage = newStage;
            this.bytes = Math.max(0L, newBytes);
            this.total = Math.max(0L, newTotal);
            this.percent = Math.max(0, Math.min(100, newPercent));
            this.speedBps = Math.max(0L, newSpeedBps);
            if (newSource != null) {
                this.source = newSource;
            }
            if (newSourceLabel != null) {
                this.sourceLabel = newSourceLabel;
            }
            this.message = newMessage != null ? newMessage : "";
        }
        emitCurrentSnapshot();
    }

    private void emitSimpleError(String msg) {
        synchronized (stateLock) {
            active = false;
            stage = "error";
            speedBps = 0L;
            message = msg != null ? msg : "更新失败";
        }
        emitCurrentSnapshot();
    }

    private JSONObject buildSnapshotJsonLocked() {
        JSONObject obj = new JSONObject();
        try {
            obj.put("active", active);
            obj.put("stage", stage != null ? stage : "idle");
            obj.put("bytes", Math.max(0L, bytes));
            obj.put("total", Math.max(0L, total));
            obj.put("percent", Math.max(0, Math.min(100, percent)));
            obj.put("speedBps", Math.max(0L, speedBps));
            obj.put("source", source != null ? source : "");
            obj.put("sourceLabel", sourceLabel != null ? sourceLabel : "");
            obj.put("message", message != null ? message : "");
            obj.put("apkFileName", apkFileName != null ? apkFileName : "");
            obj.put("expectedSha256", expectedSha256 != null ? expectedSha256 : "");
            obj.put("readyToInstall", readyToInstall);
        } catch (Throwable ignored) {
        }
        return obj;
    }

    private void emitCurrentSnapshot() {
        final JSONObject snapshot;
        synchronized (stateLock) {
            snapshot = buildSnapshotJsonLocked();
        }
        MainActivity act = activityRef.get();
        if (act != null && !act.isDestroyed()) {
            act.emitUpdateEvent(snapshot);
        }
    }

    private void disconnectActiveConnAsync() {
        final HttpURLConnection conn = activeConn;
        if (conn == null) {
            return;
        }
        Thread t = new Thread(() -> {
            try {
                conn.disconnect();
            } catch (Throwable ignored) {
            }
        }, "AgyApkCancelConn");
        t.setDaemon(true);
        t.start();
    }

    private void removeActiveDownloadManagerTaskAsync() {
        final long dmId = activeDownloadManagerId;
        final File tempFile = activeDmTempFile;
        if (dmId < 0L && tempFile == null) {
            return;
        }
        Thread t = new Thread(() -> {
            if (dmId >= 0L) {
                try {
                    DownloadManager dm = (DownloadManager) appContext.getSystemService(Context.DOWNLOAD_SERVICE);
                    if (dm != null) {
                        dm.remove(dmId);
                    }
                } catch (Throwable ignored) {
                }
            }
            safeDeleteFile(tempFile);
        }, "AgyApkCancelDm");
        t.setDaemon(true);
        t.start();
    }

    private static void removeDmEntryQuietly(DownloadManager dm, long dmId) {
        if (dm != null && dmId >= 0L) {
            try {
                dm.remove(dmId);
            } catch (Throwable ignored) {
            }
        }
    }

    private static void cleanupExternalDmTempDir(File extApkDir) {
        File[] files = extApkDir.listFiles();
        if (files == null) {
            return;
        }
        for (File f : files) {
            if (f != null && f.isFile() && f.getName().endsWith(".apk")) {
                safeDeleteFile(f);
            }
        }
    }

    private static void cleanupStaleFiles(File updatesDir, String keepApkName, String keepPartName) {
        File[] files = updatesDir.listFiles();
        if (files == null) {
            return;
        }
        for (File f : files) {
            if (f == null || !f.isFile()) {
                continue;
            }
            String n = f.getName();
            if (n.equals(keepApkName) || n.equals(keepPartName)) {
                continue;
            }
            if (n.endsWith(".apk") || n.endsWith(".part")) {
                safeDeleteFile(f);
            }
        }
    }

    private static String computeFileSha256(File file) throws IOException {
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            try (FileInputStream in = new FileInputStream(file)) {
                byte[] buf = new byte[32768];
                int n;
                while ((n = in.read(buf)) != -1) {
                    md.update(buf, 0, n);
                }
            }
            return toHexLower(md.digest());
        } catch (IOException ioe) {
            throw ioe;
        } catch (Throwable t) {
            throw new IOException("SHA-256 计算失败", t);
        }
    }

    @SuppressWarnings("deprecation")
    private PackageInfo parseApkArchiveInfo(String archivePath) {
        PackageManager pm = appContext.getPackageManager();
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            return pm.getPackageArchiveInfo(archivePath, PackageManager.PackageInfoFlags.of(0L));
        }
        return pm.getPackageArchiveInfo(archivePath, 0);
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
}
