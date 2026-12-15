# Water Tanker Tracker Mobile (`mobile/`)

Android & iOS operator app built with **React Native**, **Expo SDK 58**, **Expo Router**, and **MapLibre React Native v11** (using OpenFreeMap vector tiles — zero Google Maps APIs).

## Prerequisites
- **Node.js 22 LTS** (`>= 22.13.0`)
- FastAPI backend running (Phase 4)
- **Expo Dev Client** (required for native `@maplibre/maplibre-react-native` — Expo Go does not include MapLibre native binaries)

## 1. Configure Local LAN API URL
1. Copy `mobile/.env.example` to `mobile/.env`:
   ```powershell
   Copy-Item mobile\.env.example mobile\.env
   ```
2. Find your PC's LAN IPv4 address via `ipconfig` (e.g., `192.168.1.42`) and update `mobile/.env`:
   ```dotenv
   EXPO_PUBLIC_API_URL=http://192.168.1.42:8000
   ```
3. Start the FastAPI backend bound to all interfaces (`0.0.0.0`):
   ```powershell
   .\.venv\Scripts\uvicorn.exe backend.app.main:app --host 0.0.0.0 --port 8000
   ```

## 2. Build & Run Expo Dev Client (EAS)
1. Install EAS CLI and log in:
   ```powershell
   npm install -g eas-cli
   eas login
   ```
2. Build a development client APK (Android) or iOS internal dev build:
   ```powershell
   cd mobile
   eas build --profile development --platform android
   # or for iOS:
   eas build --profile development --platform ios
   ```
3. Install the built dev client on your test phone, then start Metro:
   ```powershell
   npx expo start --dev-client
   ```

## 3. Verification Commands
Run from `mobile/`:
```powershell
npx tsc --noEmit
npx expo-doctor
npm test
```
