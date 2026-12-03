// Standalone smoke helpers. Production Flutter does not edit source.
import 'dart:convert';
import 'dart:io';

Future<String> smokeWsl(
  String program,
  List<String> args, {
  String? input,
}) async {
  final process = await Process.start('wsl.exe', [
    '-d',
    'Ubuntu-22.04',
    '--',
    'python3',
    '-B',
    '-c',
    program,
    ...args,
  ]);
  if (input != null) process.stdin.add(utf8.encode(input));
  final (status, output, errors, _) =
      await (
        process.exitCode,
        process.stdout.transform(utf8.decoder).join(),
        process.stderr.transform(utf8.decoder).join(),
        process.stdin.close(),
      ).wait.timeout(
        const Duration(seconds: 15),
        onTimeout: () {
          process.kill();
          throw StateError('WSL smoke helper timed out');
        },
      );
  if (status != 0) throw StateError('WSL smoke helper: $errors');
  return output;
}

Future<Map<String, String>> readSmokeDraft(String path) async {
  const program = '''
import base64, json, pathlib, sys
files = {}
for entry in pathlib.Path(sys.argv[1]).iterdir():
    if entry.is_symlink() or not entry.is_file() or len(files) >= 32 or entry.stat().st_size > 262144:
        raise ValueError("Unexpected file type, count, or size")
    files[entry.name] = base64.b64encode(entry.read_bytes()).decode("ascii")
print(json.dumps(files))
''';
  return (jsonDecode(await smokeWsl(program, [path])) as Map)
      .cast<String, String>();
}

Future<void> writeSmokeDraft(String path, String text) async {
  await smokeWsl(
    'import pathlib, sys; pathlib.Path(sys.argv[1]).write_bytes(sys.stdin.buffer.read())',
    [path],
    input: text,
  );
}

Future<void> deleteSmokeDraftFile(String path) async {
  await smokeWsl('import pathlib, sys; pathlib.Path(sys.argv[1]).unlink()', [
    path,
  ]);
}
