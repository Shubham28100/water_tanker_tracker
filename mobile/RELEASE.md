# Mobile App Release Guide (Android & iOS via EAS)

This guide covers building and distributing **Water Tanker Tracker** (`com.watertanker.tracker`) using Expo Application Services (EAS).

## 1. Prerequisites
- **Node.js 22 LTS** (`>= 22.13.0`)
- An Expo account (`https://expo.dev`)
- EAS CLI installed globally:
  ```powershell
  npm install -g eas-cli
  eas login
  ```
- Set production API URL in EAS environment secrets (or `mobile/.env` for local builds):
  ```powershell
  cd mobile
  eas secret:create --scope project --name EXPO_PUBLIC_API_URL --value https://tracker.yourdomain.com
  ```
- Link EAS project ID (first time only):
  ```powershell
  eas init
  ```

## 2. Android Preview Build (`.apk` for Field Supervisors)
Shareable internal APK that installs directly on Android phones without Google Play:
```powershell
cd mobile
eas build --profile preview --platform android
```
Download the `.apk` from the EAS build URL (or QR code) and distribute to supervisors.

## 3. Android Production Build (`.aab` for Google Play)
```powershell
cd mobile
eas build --profile production --platform android
eas submit --platform android
```

## 4. iOS Production & TestFlight Submission
Requires an active Apple Developer Program membership (`$99/year`):
```powershell
cd mobile
eas build --profile production --platform ios
eas submit --platform ios
```
Once uploaded, open App Store Connect -> TestFlight to invite internal field managers.
