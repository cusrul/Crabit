import 'app_update_backend.dart';
import 'app_update_backend_stub.dart'
    if (dart.library.io) 'app_update_backend_io.dart' as implementation;

AppUpdateBackend createAppUpdateBackend() =>
    implementation.createAppUpdateBackend();
