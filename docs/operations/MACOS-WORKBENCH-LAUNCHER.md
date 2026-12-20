# ABS.6F macOS Workbench launcher

The native menu-bar application is a launcher for the existing local Python Workbench, not a new narration runtime or a privileged service. It starts the existing Python 3.12 virtual environment with an explicit checkout, Workbench data directory, ABS URL and loopback port. It does not open a browser at login. Use its FitBaus menu to open the portal, start a stopped backend, opt into Start at Login, or quit. Closing the browser does not stop the backend. Quit requests the existing graceful interrupt path; active work may take time to finish. An operating-system logout or forced shutdown can still interrupt work. There is no automatic restart loop or sleep prevention.

## Build and install locally

Use the logged-in desktop user on Apple Silicon macOS with Xcode Command Line Tools. Stop the existing Workbench normally first; use one backend per workspace. Inventory its actual Python, checkout, data directory, ABS URL, port and optional configuration flags. Preserve the same ABS URL, SSH host, remote directory and direct server URL used previously to retain the Keychain scope. The default narrator.json location remains unchanged. Pass --narrator-config if using a nondefault configuration. The builder uses the current checkout by default.

Example only (replace paths and URL with actual existing values):

    python3 scripts/build-macos-workbench.py \
      --python "$HOME/.venvs/breeze/bin/python" \
      --work-dir "$HOME/fitbaus-work" \
      --abs-url "http://YOUR-ABS-HOST:13378" \
      --identity -

The work directory must exist. The builder signs and verifies a new ~/Applications/FitBaus Workbench.app, and refuses to overwrite an existing bundle. Use --output for a different new location. The application contains only launcher code and non-secret configuration. The existing Python environment and repository are not bundled; keep them at their configured paths and update them only while stopped. The process uses a minimal environment with standard Homebrew and system paths; custom shell startup settings and filesystem-delivery environment variables are not imported. This launcher targets authenticated API delivery. Credentials remain in the existing Keychain scope, not in the app bundle, process arguments or a shell profile. Child stdout/stderr are discarded; diagnose failed launches with the existing Terminal command and inspect the portal for backend authentication/configuration status.

Ad-hoc signing (-) is for local testing. Apple recommends an Apple-issued signing identity for reliable Local Network identity across rebuilds; use --identity with the actual local signing identity if available. No certificate is provisioned by FitBaus, no notarization or distribution is performed, and stable TCC permissions with ad-hoc signing are not claimed. See Apple TN3179 and SMAppService.mainApp documentation.

## First launch and login item

1. Open the app from Finder in the unlocked desktop session.
2. Open Workbench from the FitBaus menu. Allow Local Network access if macOS asks. Check System Settings > Privacy & Security > Local Network if connection fails. Keychain prompts may also need explicit approval.
3. Verify the original remembered ABS session is restored. If the network was unavailable during startup, quit and reopen after network access is granted, or sign in through the portal. Startup authentication is attempted once per backend launch.
4. Select Start at Login from the FitBaus menu. Approve it in System Settings > General > Login Items if required. Registration is opt-in through SMAppService.mainApp, not a LaunchDaemon or root agent. To remove it, toggle it off before removing the app. Do not enable automatic macOS login or modify privacy databases.
5. Test an actual logout/login or reboot followed by desktop login, and check that the backend reconnects and delivers with no browser. A locked Keychain, delayed network, permission denial, missing dependencies, or OS sleep can still prevent unattended operation. Pre-login operation is not supported.

## Qualification

Build a separate disposable app using --bundle-id com.fitbaus.workbench.qualification, --output a new test app path, an isolated Workbench data directory, a separate narrator configuration/workspace, port and test ABS scope. Do not reuse production credentials or enable a test login item without recording and removing it. Verify Local Network permission attribution to the app, native Keychain access, actual login-item startup, browser-independent delivery, and graceful quit. If the app cannot obtain stable permissions or restore the session, report a partial result; use the existing Terminal-based launcher rather than circumventing OS policy. Do not claim physical success from compile or signing alone.
