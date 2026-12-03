import 'package:flutter/foundation.dart';

/// A failed top-level load in the embedded OpenCode page.
@immutable
class WorkshopOpenCodeLoadFailure {
  const WorkshopOpenCodeLoadFailure({
    required this.errorCode,
    required this.description,
  });

  final int errorCode;
  final String description;

  @override
  String toString() => 'WorkshopOpenCodeLoadFailure(errorCode: $errorCode, '
      'description: $description)';
}

/// The only origin the embedded OpenCode page may navigate to.
///
/// The initial URL must be an `http`/`https` URL on an exact loopback host:
/// `127.0.0.1`, `localhost`, or IPv6 `::1`. Every later top-level navigation
/// must keep the exact same scheme, host, port, and must not add URL
/// user-info. This deliberately treats `localhost` and `127.0.0.1` as
/// different origins.
@immutable
class WorkshopOpenCodeOriginPolicy {
  const WorkshopOpenCodeOriginPolicy._({
    required this.scheme,
    required this.host,
    required this.port,
  });

  /// Creates a policy for [initialUrl], or returns `null` when the URL is not
  /// a loopback HTTP(S) URL that can be loaded safely.
  ///
  /// This is the Windows default: the local OpenCode server is loopback-only.
  static WorkshopOpenCodeOriginPolicy? tryCreate(Uri initialUrl) {
    final WorkshopOpenCodeOriginPolicy? policy = _tryCreateOrigin(initialUrl);
    if (policy == null || !_isLoopbackHost(policy.host)) {
      return null;
    }
    return policy;
  }

  /// Creates a policy for a LAN backend explicitly configured by the user.
  ///
  /// [backendOrigin] is the one `http(s)://host:port` address typed into the
  /// phone form. [initialUrl] must stay on exactly that origin: this factory
  /// does not discover, scan, or trust a different host returned by the
  /// backend. Loopback URLs are *not* implicitly accepted here, so a phone
  /// cannot be redirected to a local service it did not ask for.
  static WorkshopOpenCodeOriginPolicy? tryCreateForBackend(
    Uri initialUrl,
    Uri backendOrigin,
  ) {
    final WorkshopOpenCodeOriginPolicy? configured =
        _tryCreateOrigin(backendOrigin);
    if (configured == null) {
      return null;
    }
    final WorkshopOpenCodeOriginPolicy? initial = _tryCreateOrigin(initialUrl);
    if (initial == null || initial != configured) {
      return null;
    }
    return configured;
  }

  static WorkshopOpenCodeOriginPolicy? _tryCreateOrigin(Uri? url) {
    if (url == null || url.userInfo.isNotEmpty) {
      return null;
    }
    final String scheme = url.scheme.toLowerCase();
    if (scheme != 'http' && scheme != 'https') {
      return null;
    }
    final String host = url.host.toLowerCase();
    if (host.isEmpty) {
      return null;
    }
    final int port = url.port;
    if (port == 0) {
      return null;
    }
    return WorkshopOpenCodeOriginPolicy._(
      scheme: scheme,
      host: host,
      port: port,
    );
  }

  final String scheme;
  final String host;
  final int port;

  /// Safe for display: never includes path, query, fragment, or user-info.
  String get originLabel => '$scheme://${_displayHost(host)}:$port';

  /// Whether [candidate] belongs to this exact origin.
  bool allows(Uri? candidate) {
    if (candidate == null) {
      return false;
    }
    if (candidate.scheme.toLowerCase() != scheme) {
      return false;
    }
    if (candidate.host.toLowerCase() != host) {
      return false;
    }
    if (candidate.port != port) {
      return false;
    }
    if (candidate.userInfo.isNotEmpty) {
      return false;
    }
    return true;
  }

  /// Convenience wrapper for native navigation callbacks that provide a string.
  bool allowsUrl(String rawUrl) => allows(Uri.tryParse(rawUrl));

  static bool _isLoopbackHost(String host) =>
      host == '127.0.0.1' || host == 'localhost' || host == '::1';

  static String _displayHost(String host) =>
      host.contains(':') ? '[$host]' : host;

  @override
  bool operator ==(Object other) =>
      identical(this, other) ||
      other is WorkshopOpenCodeOriginPolicy &&
          other.scheme == scheme &&
          other.host == host &&
          other.port == port;

  @override
  int get hashCode => Object.hash(scheme, host, port);
}

/// A navigation decision made before handing control back to WebView2.
enum WorkshopOpenCodeNavigationDecision { allow, external, block }

/// Applies [policy] to a navigation URL. [onBlocked] receives the blocked URL
/// only when it could be parsed.
WorkshopOpenCodeNavigationDecision decideWorkshopOpenCodeNavigation(
  WorkshopOpenCodeOriginPolicy policy,
  String rawUrl, {
  void Function(Uri blockedUrl)? onBlocked,
  void Function(Uri externalUrl)? onExternal,
}) {
  final Uri? uri = Uri.tryParse(rawUrl);
  if (policy.allows(uri)) {
    return WorkshopOpenCodeNavigationDecision.allow;
  }
  if (onExternal != null &&
      uri != null &&
      uri.scheme == 'https' &&
      uri.host.isNotEmpty &&
      !uri.authority.contains('@') &&
      uri.port != 0) {
    onExternal(uri);
    return WorkshopOpenCodeNavigationDecision.external;
  }
  if (uri != null) {
    onBlocked?.call(uri);
  }
  return WorkshopOpenCodeNavigationDecision.block;
}

/// A log-safe origin label. Never includes credentials, paths, queries, or
/// fragments, so pairing tokens cannot leak into UI or diagnostics.
String workshopOpenCodeSafeOriginLabel(Uri? uri) {
  if (uri == null || uri.scheme.isEmpty || uri.host.isEmpty) {
    return '无效地址';
  }
  final String host = uri.host.contains(':') ? '[${uri.host}]' : uri.host;
  return '${uri.scheme}://$host:${uri.port}';
}

/// A log-safe URI containing only scheme, host, and port.
///
/// Use this for callbacks instead of the original blocked URL: pairing tokens
/// and other secrets live in the query/fragment and must not be forwarded by
/// default.
Uri workshopOpenCodeSafeOriginUri(Uri? uri) {
  if (uri == null || uri.scheme.isEmpty || uri.host.isEmpty) {
    return Uri();
  }
  return Uri(scheme: uri.scheme, host: uri.host, port: uri.port);
}
