# HearthLedger Android Auto-Router Launcher

A tiny, open-source Kotlin/AndroidX WebView wrapper with zero third-party SDKs. On launch it probes both URLs in parallel (`/api/health`, 2s timeout):
1. **Home LAN:** `http://192.0.2.10:3005` (preferred when reachable)
2. **ZeroTier VPN:** `http://198.51.100.10:3005` (automatic fallback)

Cleartext HTTP is scoped strictly to those two private IPs via `network_security_config.xml`. Both URLs can be edited from the retry screen if your IPs ever change.

## Build & Sideload via ADB (Docker — no Android Studio required)
```bash
cd /mnt/hot_storage/softwares/home-ledger/android
docker run --rm -v "$PWD":/project -w /project mingc/android-build-box:latest bash -lc '
  set -e
  if ! command -v gradle >/dev/null 2>&1; then
    curl -fsSL https://services.gradle.org/distributions/gradle-8.11.1-bin.zip -o /tmp/gradle.zip
    unzip -q /tmp/gradle.zip -d /opt
    export PATH="/opt/gradle-8.11.1/bin:$PATH"
  fi
  gradle --no-daemon assembleDebug
'
adb install -r app/build/outputs/apk/debug/app-debug.apk
```
*(Or open `/mnt/hot_storage/softwares/home-ledger/android` in Android Studio and click **Run** on your ADB device.)*
