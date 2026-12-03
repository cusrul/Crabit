import 'dart:math';

class UsbScript {
  const UsbScript({
    required this.id,
    required this.title,
    required this.body,
    this.revision = 1,
    this.previousBody,
    this.previousTitle,
    this.updatedAt = 0,
  });

  final String id;
  final String title;
  final String body;
  final int revision;
  final String? previousBody;
  final String? previousTitle;
  final int updatedAt;

  @override
  bool operator ==(Object other) =>
      other is UsbScript &&
      other.id == id &&
      other.title == title &&
      other.body == body &&
      other.revision == revision &&
      other.previousBody == previousBody &&
      other.previousTitle == previousTitle &&
      other.updatedAt == updatedAt;

  @override
  int get hashCode => Object.hash(
        id,
        title,
        body,
        revision,
        previousBody,
        previousTitle,
        updatedAt,
      );

  Map<String, Object?> toMap() => {
        'id': id,
        'title': title,
        'body': body,
        'revision': revision,
        if (previousBody != null) 'previous_body': previousBody,
        if (previousTitle != null) 'previous_title': previousTitle,
        'updated_at': updatedAt,
      };

  static UsbScript? fromMap(Map<dynamic, dynamic> value) {
    final id = value['id'];
    final title = value['title'];
    final body = value['body'];
    if (id is! String || title is! String || body is! String) return null;
    final revision = value['revision'];
    final previousBody = value['previous_body'];
    final previousTitle = value['previous_title'];
    final updatedAt = value['updated_at'];
    return UsbScript(
      id: id,
      title: title,
      body: body,
      revision: revision is int && revision > 0 ? revision : 1,
      previousBody: previousBody is String ? previousBody : null,
      previousTitle: previousTitle is String ? previousTitle : null,
      updatedAt: updatedAt is int && updatedAt > 0 ? updatedAt : 0,
    );
  }
}

final _scriptIdRandom = Random.secure();

/// A stable 32-hex id shared with the workshop script-edit tools.
String createUsbScriptId([Random? random]) {
  final source = random ?? _scriptIdRandom;
  final buffer = StringBuffer();
  for (var index = 0; index < 16; index++) {
    buffer.write(source.nextInt(256).toRadixString(16).padLeft(2, '0'));
  }
  return buffer.toString();
}
