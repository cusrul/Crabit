# Mobile Component Contract

## Scope

`apps/mobile` is the product-owned Flutter application for the Crabit watch.
It consumes the BW16 BLE GATT service and must not directly assume STM32
transport details.

## Ownership

- Flutter client and local app persistence: `apps/mobile`
- BLE GATT implementation and pairing policy: `firmware/rtl8720dn`
- STM32/BW16 wire protocol: `firmware/shared`

## Verification

Run `flutter analyze` and `flutter test` locally before proposing a change.
Build an Android debug APK locally when Gradle dependencies are available.
There is intentionally no direct Flutter APK build job in GitLab CI.
