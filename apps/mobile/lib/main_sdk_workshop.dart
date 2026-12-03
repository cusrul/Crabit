// Local Windows acceptance entry point. It uses the production workshop page
// without opening the watch dashboard or acquiring the regular Hive boxes.
import 'dart:io';

import 'package:flutter/material.dart';

import 'core/theme/app_theme.dart';
import 'presentation/pages/home/local_sdk_workshop_page.dart';

void main() {
  if (!Platform.isWindows ||
      !const bool.fromEnvironment('CRABIT_LOCAL_SDK_WORKSHOP')) {
    throw UnsupportedError('The local SDK workshop requires Windows and opt-in.');
  }
  runApp(
    MaterialApp(
      title: 'Crabit SDK Workshop',
      theme: AppTheme.lightTheme,
      home: const LocalSdkWorkshopPage(),
    ),
  );
}
