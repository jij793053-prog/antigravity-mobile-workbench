package com.antigravity.mobile;

import android.content.ContentProvider;
import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
import android.database.MatrixCursor;
import android.net.Uri;
import android.os.ParcelFileDescriptor;
import android.provider.OpenableColumns;

import java.io.File;
import java.io.FileNotFoundException;
import java.io.IOException;
import java.util.Arrays;
import java.util.List;
import java.util.regex.Pattern;

/**
 * Zero-dependency read-only ContentProvider that exposes downloaded self-update APK files
 * strictly from the app's private cache/updates directory to Android's PackageInstaller.
 */
public class ApkUpdateProvider extends ContentProvider {

    public static final String AUTHORITY = "com.antigravity.mobile.apkprovider";
    public static final String UPDATES_SUBDIR = "updates";
    public static final String APK_MIME_TYPE = "application/vnd.android.package-archive";

    private static final Pattern SAFE_APK_FILENAME = Pattern.compile("^[A-Za-z0-9._-]+\\.apk$");
    private static final String[] DEFAULT_PROJECTION = new String[]{
            OpenableColumns.DISPLAY_NAME,
            OpenableColumns.SIZE
    };

    public static File getUpdatesDir(Context context) {
        if (context == null) {
            throw new IllegalArgumentException("Context must not be null");
        }
        File base = context.getExternalCacheDir();
        if (base == null) {
            base = context.getCacheDir();
        }
        return new File(base, UPDATES_SUBDIR);
    }

    @Override
    public boolean onCreate() {
        return true;
    }

    @Override
    public Cursor query(
            Uri uri,
            String[] projection,
            String selection,
            String[] selectionArgs,
            String sortOrder) {
        File file = validateSafeApkFile(uri);
        String[] reqCols = (projection != null && projection.length > 0) ? projection : DEFAULT_PROJECTION;
        String[] outCols = new String[reqCols.length];
        Object[] values = new Object[reqCols.length];
        int count = 0;
        for (String col : reqCols) {
            if (OpenableColumns.DISPLAY_NAME.equals(col)) {
                outCols[count] = OpenableColumns.DISPLAY_NAME;
                values[count++] = file.getName();
            } else if (OpenableColumns.SIZE.equals(col)) {
                outCols[count] = OpenableColumns.SIZE;
                values[count++] = file.length();
            }
        }
        outCols = Arrays.copyOf(outCols, count);
        values = Arrays.copyOf(values, count);

        MatrixCursor cursor = new MatrixCursor(outCols, 1);
        if (file.exists() && file.isFile()) {
            cursor.addRow(values);
        }
        return cursor;
    }

    @Override
    public String getType(Uri uri) {
        validateSafeApkFile(uri);
        return APK_MIME_TYPE;
    }

    @Override
    public ParcelFileDescriptor openFile(Uri uri, String mode) throws FileNotFoundException {
        if (!"r".equals(mode)) {
            throw new SecurityException("ApkUpdateProvider is strictly read-only");
        }
        File file = validateSafeApkFile(uri);
        if (!file.exists() || !file.isFile()) {
            throw new FileNotFoundException("APK file not found: " + file.getName());
        }
        return ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY);
    }

    @Override
    public Uri insert(Uri uri, ContentValues values) {
        throw new UnsupportedOperationException("ApkUpdateProvider is read-only");
    }

    @Override
    public int delete(Uri uri, String selection, String[] selectionArgs) {
        throw new UnsupportedOperationException("ApkUpdateProvider is read-only");
    }

    @Override
    public int update(Uri uri, ContentValues values, String selection, String[] selectionArgs) {
        throw new UnsupportedOperationException("ApkUpdateProvider is read-only");
    }

    private File validateSafeApkFile(Uri uri) {
        if (uri == null) {
            throw new SecurityException("URI must not be null");
        }
        String scheme = uri.getScheme();
        if (scheme != null && !"content".equalsIgnoreCase(scheme)) {
            throw new SecurityException("Unsupported URI scheme");
        }
        if (!AUTHORITY.equals(uri.getAuthority())) {
            throw new SecurityException("Unauthorized provider authority");
        }
        String rawPath = uri.getPath();
        if (rawPath == null || rawPath.isEmpty()
                || rawPath.contains("..")
                || rawPath.indexOf('\\') >= 0
                || rawPath.indexOf('\0') >= 0) {
            throw new SecurityException("Invalid APK URI path");
        }
        List<String> segments = uri.getPathSegments();
        if (segments == null || segments.size() != 1) {
            throw new SecurityException("APK URI must reference a single filename");
        }
        String fileName = segments.get(0);
        if (fileName == null || fileName.isEmpty()
                || fileName.startsWith(".")
                || fileName.contains("..")
                || fileName.indexOf('/') >= 0
                || fileName.indexOf('\\') >= 0
                || fileName.indexOf('\0') >= 0
                || !SAFE_APK_FILENAME.matcher(fileName).matches()) {
            throw new SecurityException("Rejected unsafe APK filename");
        }

        Context ctx = getContext();
        if (ctx == null) {
            throw new SecurityException("Provider context unavailable");
        }
        try {
            File canonicalUpdatesDir = getUpdatesDir(ctx).getCanonicalFile();
            File candidate = new File(canonicalUpdatesDir, fileName);
            File canonicalFile = candidate.getCanonicalFile();
            File canonicalParent = canonicalFile.getParentFile();
            if (canonicalParent == null
                    || !canonicalParent.equals(canonicalUpdatesDir)
                    || !fileName.equals(canonicalFile.getName())) {
                throw new SecurityException("Path traversal blocked");
            }
            return canonicalFile;
        } catch (IOException e) {
            throw new SecurityException("Failed to verify canonical APK path", e);
        }
    }
}
