/// Small value types shared by the app-update service and its UI.
///
/// Nothing here touches the network or a platform API, so the page can be
/// widget-tested with a fake controller and the web build can still compile.
class AppVersion {
  const AppVersion({required this.code, required this.name});

  /// Monotonic Android `versionCode` / Windows build number.
  final int code;
  final String name;

  String get label => name.isEmpty ? '$code' : '$name ($code)';
}

class AppArtifact {
  const AppArtifact({
    required this.url,
    required this.sha256,
    required this.kind,
    this.size,
  });

  final Uri url;

  /// Lowercase hex SHA-256 of the downloaded file.
  final String sha256;

  /// `apk`, `zip` or `installer`.
  final String kind;

  /// Expected byte length when the manifest declares it.
  final int? size;
}

class AppRelease {
  const AppRelease({
    required this.versionCode,
    required this.versionName,
    required this.notes,
    required this.artifact,
  });

  final int versionCode;
  final String versionName;
  final String notes;
  final AppArtifact artifact;
}

enum AppUpdateStatus {
  /// This build has no update URL compiled in.
  unconfigured,

  /// The current platform has no in-app installer.
  unsupported,

  /// The installed version is current.
  upToDate,

  /// A newer release exists.
  available,

  /// The check itself failed.
  error,
}

class AppUpdateCheck {
  const AppUpdateCheck({
    required this.status,
    this.release,
    this.message = '',
  });

  final AppUpdateStatus status;
  final AppRelease? release;
  final String message;

  bool get available => status == AppUpdateStatus.available;
}

class AppUpdateException implements Exception {
  const AppUpdateException(this.message);

  final String message;

  @override
  String toString() => message;
}

/// The user must grant "install unknown apps" before the system installer can
/// be opened. The UI turns this into a button that opens the exact settings
/// page instead of sending the user hunting through Android settings.
class AppUpdatePermissionException extends AppUpdateException {
  const AppUpdatePermissionException(super.message);
}
