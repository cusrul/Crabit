# Battery history sidecar integration

This sidecar intentionally does not own the app shell, BLE connection, radio
power, or Hive initialization. The current host wiring is in `HomePage`,
`DashboardPage`, `BleBatteryGateway`, and `StorageManager`.

## Host responsibilities

1. `StorageManager.init` opens `battery_history`; `HomePage` injects that box
   into `HiveBatteryHistoryStore`.
2. `BleBatteryGateway` adapts the existing `BleManager`, forwarding readiness,
   `connectedDeviceId`, and its relevant listenable changes. Its
   `requestBattery()` uses the checked `diag/battery` request path and validates
   the correlated reply. It never opens a BLE session.
3. `HomePage` owns the gateway/controller lifetime, pauses sampling when the
   app is backgrounded, and passes the controller to `DashboardPage`, which
   renders `BatteryHistoryPanel`. The host disposes both objects. The
   controller never connects, disconnects, or keeps BLE powered.
4. `canSample` maps to `BleManager.canReadBackground`; the manager remains the
   request serialization and connection/session guard owner. The device-center
   diagnostic-card allow-list remains separate from this checked battery path.
5. Optionally provide `onExportRequested` to receive the panel's CSV string.
   Otherwise the panel presents selectable text. It never writes the clipboard
   automatically.

The controller samples immediately when the gateway becomes ready and then
every 60 seconds while ready. A busy/unavailable read opportunity is skipped;
the next scheduled opportunity is the next attempt. Disconnect invalidates the
in-flight response and cancels the timer. Histories are device-keyed, pruned to
seven days and at most 10,080 persisted samples per device. Samples are not
collected while disconnected; a chart is not an all-day/offline battery log.
