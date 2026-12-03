import 'app_update_models.dart';

/// Platform boundary for the updater.
///
/// The shared service validates the release manifest and decides whether an
/// update exists; this interface only moves bytes and talks to the platform
/// installer. `createAppUpdateBackend()` selects the IO implementation or a
/// stub so a web build still compiles.
abstract interface class AppUpdateBackend {
  /// `android`, `windows` or `other`.
  String get platform;

  bool get supported;

  Future<AppVersion> version();

  Future<Map<String, dynamic>> fetchJson(Uri uri);

  /// Downloads [uri] into a platform-readable temporary file, verifies
  /// [sha256] (and [size] when given), and returns the file path.
  Future<String> download(
    Uri uri, {
    required String sha256,
    required String kind,
    int? size,
    void Function(int received, int total)? onProgress,
  });

  Future<void> install(String path, {required String kind});

  Future<void> openInstallSettings();
}
