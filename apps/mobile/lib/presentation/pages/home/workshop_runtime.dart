import 'dart:typed_data';

/// The two binaries the A7 deployment step needs for one archived build.
typedef WorkshopFlashBundle = ({Uint8List artifact, Uint8List elf});

final _buildHex = RegExp(r'^[0-9a-f]{32}$');
final _buildSha = RegExp(r'^[0-9a-f]{64}$');
final _buildImage = RegExp(r'^sha256:[0-9a-f]{64}$');
final _buildApp = RegExp(r'^[a-z][a-z0-9_-]{0,47}$');

/// One successful, archived A7 build.
///
/// Parsing is deliberately strict: both the Windows runtime and the LAN
/// backend must return the same complete record before either may offer the
/// build for preview or flashing.
class WorkshopSavedBuild {
  const WorkshopSavedBuild({
    required this.id,
    required this.appId,
    required this.digest,
    required this.builtAt,
    this.sdkImageId = '',
    this.buildId = '',
    this.elfSha256 = '',
    this.artifactSha256 = '',
    this.receiptSha256 = '',
    this.payloadBytes = 0,
    this.capacityBytes = 0,
    this.spareRawBytes = 0,
  });

  final String id;
  final String appId;
  final String digest;
  final DateTime builtAt;
  final String sdkImageId;
  final String buildId;
  final String elfSha256;
  final String artifactSha256;
  final String receiptSha256;
  final int payloadBytes;
  final int capacityBytes;
  final int spareRawBytes;

  static WorkshopSavedBuild fromArchive(Map<String, dynamic> record) {
    String field(String key, RegExp pattern) {
      final value = record[key];
      if (value is! String || !pattern.hasMatch(value)) {
        throw const FormatException('Docker 构建记录格式无效。');
      }
      return value;
    }

    final date = record['built_at'];
    final time = date is String ? DateTime.tryParse(date) : null;
    final bytes = record['payload_bytes'];
    final capacity = record['capacity_bytes'];
    final spare = record['spare_raw_bytes'];
    if (time == null ||
        !time.isUtc ||
        bytes is! int ||
        capacity is! int ||
        spare is! int ||
        capacity != 221184 ||
        bytes <= 0 ||
        spare < 0 ||
        bytes + spare != capacity) {
      throw const FormatException('Docker 构建记录不完整。');
    }
    return WorkshopSavedBuild(
      id: field('id', _buildHex),
      appId: field('app_id', _buildApp),
      digest: field('app_sha256', _buildSha),
      builtAt: time,
      sdkImageId: field('sdk_image_id', _buildImage),
      buildId: field('build_id', _buildHex),
      elfSha256: field('elf_sha256', _buildSha),
      artifactSha256: field('artifact_sha256', _buildSha),
      receiptSha256: field('receipt_sha256', _buildSha),
      payloadBytes: bytes,
      capacityBytes: capacity,
      spareRawBytes: spare,
    );
  }

  bool matches(WorkshopSavedBuild other) =>
      id == other.id &&
      appId == other.appId &&
      digest == other.digest &&
      builtAt == other.builtAt &&
      sdkImageId == other.sdkImageId &&
      buildId == other.buildId &&
      elfSha256 == other.elfSha256 &&
      artifactSha256 == other.artifactSha256 &&
      receiptSha256 == other.receiptSha256 &&
      payloadBytes == other.payloadBytes &&
      capacityBytes == other.capacityBytes &&
      spareRawBytes == other.spareRawBytes;
}

/// A runtime-neutral handle to one frozen or restored draft.
///
/// [runtimeKey] identifies the handle inside its owning runtime. It is not a
/// filesystem path: the Windows runtime uses its version directory, while the
/// LAN runtime uses an opaque backend id. The A7 deployment API stays on the
/// Windows-only [WorkshopVersion], so a remote handle can never pretend to
/// have a local snapshot directory.
abstract interface class WorkshopVersionHandle {
  String get digest;

  /// Short digest used in UI labels.
  String get label;

  /// Stable identity inside the runtime that created this handle.
  String get runtimeKey;

  /// Non-null once the handle points at an archived successful build.
  WorkshopSavedBuild? get archivedBuild;

  /// Downloads and verifies the A7 firmware pair for this version.
  Future<WorkshopFlashBundle> fetchFlashBundle();
}

/// A preview session. Frames are 1024-byte NanoUI snapshots.
abstract interface class WorkshopPreview {
  Stream<Uint8List> get frames;

  /// Human-readable diagnostics from the preview bridge, if any.
  String get diagnostics;

  /// Sends one discrete NanoUI event and waits for the bridge acknowledgement.
  Future<void> simulate(String event);

  /// Sends one event without waiting; used by the interactive controls.
  void send(String event);

  Future<void> close();
}

/// A paired OpenCode creation session.
///
/// The Windows runtime owns the local server process. The LAN runtime only
/// stores the backend-provided URLs: author tools run inside the backend's
/// OpenCode container and are never relayed through this client pipe.
abstract interface class WorkshopAuthor {
  Uri get url;
  Uri? get pairUrl;
  bool get usable;

  /// Rejects unsupported calls with a clear [StateError]; null means this
  /// session cannot drive client-side workshop tools.
  Future<List<Map<String, String>>> Function(String, Map<String, dynamic>)?
      get toolHandler;
  set toolHandler(
      Future<List<Map<String, String>>> Function(String, Map<String, dynamic>)?
          handler);

  Future<Uri> pair();

  Future<void> close();
}

/// One visible line of a backend-hosted, text-only OpenCode chat.
class WorkshopChatMessage {
  const WorkshopChatMessage({required this.role, required this.text});

  /// Either `user` or `assistant`.
  final String role;
  final String text;
}

/// A scoped OpenCode chat whose stock web UI never reaches the phone.
///
/// The backend owns the container on loopback and exposes only authenticated
/// text routes. Implementations must not return URLs, tool payloads, provider
/// data or arbitrary model output beyond the rendered text.
abstract interface class WorkshopScopedChat {
  bool get chatStarted;

  Future<bool> startChat();

  Future<void> stopChat();

  Future<List<WorkshopChatMessage>> chatMessages();

  Future<void> sendChat(String text);
}

/// One authenticated offer to open the phone's existing OTG write flow.
///
/// The proposal never carries a path, URL, credential or command. The host
/// resolved an exact tag to its own cached release and pinned the manifest.
class WorkshopChatProposal {
  const WorkshopChatProposal({
    required this.id,
    required this.tag,
    required this.manifestSha256,
  });

  final String id;
  final String tag;
  final String manifestSha256;
}

/// The already-verified local release bytes claimed by one proposal.
class WorkshopChatRelease {
  const WorkshopChatRelease({
    required this.tag,
    required this.manifestSha256,
    required this.zipBase64,
    required this.bytes,
  });

  final String tag;
  final String manifestSha256;
  final String zipBase64;
  final int bytes;
}

/// Optional proposal surface on a scoped chat.
///
/// Opening a proposal consumes it on the backend. Nothing here stages, plans
/// or writes a watch; the caller must still use the existing OTG writer and
/// its user confirmation.
abstract interface class WorkshopChatProposals {
  Future<WorkshopChatProposal?> pendingChatProposal();

  Future<WorkshopChatRelease> openChatProposal(String id);

  Future<void> rejectChatProposal(String id);
}

/// One artifact listed by a published firmware release.
class WorkshopFirmwareArtifact {
  const WorkshopFirmwareArtifact({
    required this.role,
    required this.target,
    required this.file,
    this.buildId,
  });

  final String role;
  final String target;
  final String file;
  final String? buildId;

  static WorkshopFirmwareArtifact fromJson(Object? value) {
    final data = value is Map ? value.cast<String, dynamic>() : null;
    String field(String key) {
      final text = data?[key];
      if (text is! String || text.isEmpty) {
        throw const FormatException('固件清单格式无效。');
      }
      return text;
    }

    final buildId = data?['build_id'];
    return WorkshopFirmwareArtifact(
      role: field('role'),
      target: field('target'),
      file: field('file'),
      buildId: buildId is String ? buildId : null,
    );
  }
}

/// One published firmware version from the workshop catalogue.
class WorkshopFirmwareRelease {
  const WorkshopFirmwareRelease({
    required this.tag,
    required this.version,
    required this.channel,
    required this.flashScheme,
    required this.layout,
    required this.layoutId,
    required this.prerelease,
    required this.publishedAt,
    required this.artifacts,
    this.legacy = false,
  });

  final String tag;
  final String version;
  final String channel;
  final String flashScheme;
  final String layout;
  final int layoutId;
  final bool prerelease;
  final DateTime? publishedAt;
  final List<WorkshopFirmwareArtifact> artifacts;

  /// A release that predates the manifest contract. It can be downloaded by
  /// hand but the workshop must not guess a target or a write range.
  final bool legacy;

  bool get hasApp => artifacts.any((artifact) => artifact.role == 'app');
  bool get hasFull => artifacts.any((artifact) => artifact.role == 'full');

  bool get hasBw16 =>
      artifacts.any((artifact) => artifact.role.startsWith('bw16-'));

  static List<WorkshopFirmwareRelease> listFromCatalog(
      Map<String, dynamic> data) {
    final releases = data['releases'];
    final legacy = data['legacy'];
    if (releases is! List || (legacy != null && legacy is! List)) {
      throw const FormatException('固件库返回格式无效。');
    }
    return [
      for (final value in releases) fromJson(value),
      for (final value in (legacy ?? const []))
        WorkshopFirmwareRelease.legacyFromJson(value),
    ];
  }

  static WorkshopFirmwareRelease legacyFromJson(Object? value) {
    final data = value is Map ? value.cast<String, dynamic>() : null;
    final tag = data?['tag'];
    if (tag is! String || tag.isEmpty) {
      throw const FormatException('旧固件版本记录不完整。');
    }
    return WorkshopFirmwareRelease(
      tag: tag,
      version: tag,
      channel: 'legacy',
      flashScheme: 'legacy',
      layout: '',
      layoutId: 0,
      prerelease: false,
      publishedAt: null,
      artifacts: const [],
      legacy: true,
    );
  }

  static WorkshopFirmwareRelease fromJson(Object? value) {
    final data = value is Map ? value.cast<String, dynamic>() : null;
    String field(String key) {
      final text = data?[key];
      if (text is! String || text.isEmpty) {
        throw const FormatException('固件版本记录不完整。');
      }
      return text;
    }

    final layoutId = data?['layout_id'];
    final artifacts = data?['artifacts'];
    if (layoutId is! int || layoutId <= 0 || artifacts is! List) {
      throw const FormatException('固件版本记录不完整。');
    }
    final published = data?['published_at'];
    return WorkshopFirmwareRelease(
      tag: field('tag'),
      version: field('version'),
      channel: field('channel'),
      flashScheme: field('flash_scheme'),
      layout: field('layout'),
      layoutId: layoutId,
      prerelease: data?['prerelease'] == true,
      publishedAt: published is String ? DateTime.tryParse(published) : null,
      artifacts: [
        for (final artifact in artifacts)
          WorkshopFirmwareArtifact.fromJson(artifact)
      ],
    );
  }
}

/// Optional capability advertised by a runtime that can say whether its
/// backend exposes the OpenCode authoring pane.
///
/// Older runtimes and backends do not implement this interface; callers must
/// keep their previous behaviour in that case.
abstract interface class WorkshopAuthoringCapability {
  /// False only when the backend explicitly reported `authoring: false`.
  bool get authoringAvailable;
}

/// Optional capability advertised by a runtime that can hand the official
/// OpenCode page to the same strictly configured backend origin.
///
/// Backends without this capability keep the older scoped text chat. The
/// browser entry URL is issued on demand and is short-lived; it is never
/// persisted or reused as a general credential.
abstract interface class WorkshopAuthorWebCapability {
  /// True only when health explicitly listed the `author-web` feature.
  bool get authorWebAvailable;
}

/// A shared-web author session backed by the one LAN container.
///
/// The web page is the official OpenCode UI on the configured backend origin.
/// Native proposal polling remains separate and is never routed through the
/// embedded page.
abstract interface class WorkshopAuthorWebSession {
  /// Requests a fresh, short-lived same-origin browser entry URL.
  Future<Uri> openAuthorWebPage();

  /// The AI-owned preview candidate id, or null when none is published.
  Future<String?> authorPreviewVersion();

  /// Connects the existing preview pane to an AI-owned candidate.
  ///
  /// The caller must never release this candidate; the backend owner replaces
  /// or clears it.
  Future<WorkshopPreview> previewAuthorCandidate(String versionId);
}

/// Everything the App Workshop page needs from a workshop backend.
///
/// This deliberately contains only page-facing operations. Windows keeps
/// [LocalSdkWorkshopRuntime] (WSL/Docker) while phones use the LAN backend.
abstract interface class WorkshopRuntime {
  /// Validates the runtime and caches any handshake.
  Future<void> initialize();

  /// Published firmware from GitHub Releases, newest first.
  ///
  /// Implementations that do not have a catalogue must throw
  /// [UnsupportedError] rather than returning an empty list.
  Future<List<WorkshopFirmwareRelease>> listFirmware({
    required String repo,
    required int limit,
    String? localPath,
  });

  /// Reads the installed identity; never writes Flash.
  Future<Map<String, dynamic>> probeFirmwareDevice();

  /// Describes what one release would write to the connected watch.
  Future<Map<String, dynamic>> planFirmware({
    required String repo,
    required String tag,
    String? localPath,
  });

  /// Downloads one release unit (`app`, `bw16` or `full`) into staging.
  Future<Map<String, dynamic>> stageFirmware({
    required String repo,
    required String tag,
    required String role,
    String? localPath,
    String? expectedManifestSha256,
  });

  /// Writes one staged A7 app update through the guarded protocol path.
  Future<Map<String, dynamic>> flashFirmwareA7({
    required String stage,
    String? expectedSerial,
  });

  /// Writes one staged BW16 main/extension/report triple.
  Future<Map<String, dynamic>> flashFirmwareBw16({
    required String stage,
    String? expectedSerial,
  });

  /// Describes the whole-chip image a legacy (non-A7) full flash would write.
  ///
  /// Never opens a device or writes Flash. Runtimes without USB access throw
  /// [UnsupportedError].
  Future<Map<String, dynamic>> fullFlashImage({
    required String repo,
    String? tag,
    String? localPath,
    String? serial,
  });

  /// Manual ROM DFU: erase the whole STM32 Flash, then write one image.
  ///
  /// The caller must already have told the user to enter DFU by hand. The
  /// runtime waits for exactly one matching ROM DFU and never auto-retries.
  Future<Map<String, dynamic>> flashFirmwareFullDfu({
    required String repo,
    required String serial,
    required String sha256,
    String? tag,
    String? localPath,
  });

  /// Successful archived builds, newest first.
  Future<List<WorkshopSavedBuild>> listBuilds();

  /// Restores an archived build into a temporary handle.
  Future<WorkshopVersionHandle> openBuild(WorkshopSavedBuild build);

  /// Releases a temporary handle and any backend staging it owns.
  ///
  /// Runtimes may narrow the parameter to their own handle type.
  Future<void> releaseVersion(covariant WorkshopVersionHandle version);

  /// Starts (or attaches to) the OpenCode creation session.
  Future<WorkshopAuthor> startAuthor();

  /// Freezes the current draft for a normal play/build cycle.
  Future<WorkshopVersionHandle> freeze(WorkshopAuthor? author);

  /// Freezes the current draft on behalf of an OpenCode tool call.
  Future<WorkshopVersionHandle> freezeForTool(WorkshopAuthor author);

  Future<WorkshopPreview> preview(covariant WorkshopVersionHandle version);

  /// Trial build followed by publish.
  Future<void> build(covariant WorkshopVersionHandle version);

  /// Builds the A7 firmware without publishing it.
  Future<Map<String, dynamic>> trialBuild(
      covariant WorkshopVersionHandle version);

  /// Publishes the last successful trial build.
  Future<void> publishTrial(covariant WorkshopVersionHandle version);

  /// Builds one local release (A7 App + BW16 pair) from the frozen draft.
  ///
  /// Both products come from the pinned builder image; the result is the same
  /// flat folder a GitHub release carries, written under
  /// `<repo>/build/releases/<version>`. Nothing is published or written to a
  /// device.
  Future<Map<String, dynamic>> buildLocalRelease(
      covariant WorkshopVersionHandle version);
}
