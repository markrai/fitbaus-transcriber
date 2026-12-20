import AppKit
import Foundation
import ServiceManagement

struct LauncherConfig: Decodable {
    let python: String
    let checkout: String
    let work_dir: String
    let abs_url: String
    let port: Int
    let narrator_config: String?
    let ssh_host: String?
    let remote_dir: String?
    let server_url: String?
    let path: String
}

final class Launcher: NSObject, NSApplicationDelegate {
    private var statusItem: NSStatusItem!
    private var statusLine: NSMenuItem!
    private var openItem: NSMenuItem!
    private var startItem: NSMenuItem!
    private var loginItem: NSMenuItem!
    private var child: Process?
    private var config: LauncherConfig?
    private var stopping = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        statusItem.button?.title = "FitBaus"
        let menu = NSMenu()
        menu.autoenablesItems = false
        statusLine = NSMenuItem(title: "Starting Workbench…", action: nil, keyEquivalent: "")
        menu.addItem(statusLine)
        openItem = item("Open Workbench", #selector(openWorkbench))
        startItem = item("Start Workbench", #selector(startWorkbench))
        menu.addItem(openItem)
        menu.addItem(startItem)
        menu.addItem(.separator())
        loginItem = item("Start at Login", #selector(toggleLogin))
        menu.addItem(loginItem)
        menu.addItem(item("Login Item Settings", #selector(loginSettings)))
        menu.addItem(.separator())
        menu.addItem(item("Quit FitBaus", #selector(quit)))
        statusItem.menu = menu
        updateLogin()
        do {
            guard let url = Bundle.main.url(forResource: "launcher", withExtension: "json") else {
                throw CocoaError(.fileNoSuchFile)
            }
            config = try JSONDecoder().decode(LauncherConfig.self, from: Data(contentsOf: url))
            startWorkbench()
        } catch {
            setState("Launcher configuration unavailable", running: false)
        }
    }

    private func item(_ title: String, _ action: Selector) -> NSMenuItem {
        let entry = NSMenuItem(title: title, action: action, keyEquivalent: "")
        entry.target = self
        return entry
    }

    private func setState(_ text: String, running: Bool) {
        statusLine.title = text
        openItem.isEnabled = running && !stopping
        startItem.isEnabled = !running && !stopping && config != nil
    }

    @objc private func startWorkbench() {
        guard child == nil, !stopping, let cfg = config else { return }
        let process = Process()
        process.executableURL = URL(fileURLWithPath: cfg.python)
        process.currentDirectoryURL = URL(fileURLWithPath: cfg.checkout, isDirectory: true)
        var args = ["-B", cfg.checkout + "/scripts/launch-heavy.py", "--no-browser",
                    "--work-dir", cfg.work_dir, "--abs-url", cfg.abs_url, "--port", String(cfg.port)]
        if let value = cfg.ssh_host { args += ["--ssh-host", value] }
        if let value = cfg.remote_dir { args += ["--remote-dir", value] }
        if let value = cfg.server_url { args += ["--server-url", value] }
        process.arguments = args
        var env = ["HOME": NSHomeDirectory(), "PATH": cfg.path, "LANG": "en_US.UTF-8",
                   "PYTHONDONTWRITEBYTECODE": "1", "TMPDIR": NSTemporaryDirectory()]
        if let value = cfg.narrator_config { env["FITBAUS_NARRATOR_CONFIG"] = value }
        process.environment = env
        process.standardInput = FileHandle.nullDevice
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        process.terminationHandler = { [weak self] terminated in
            let code = terminated.terminationStatus
            DispatchQueue.main.async {
                guard let self = self, self.child === terminated else { return }
                self.child = nil
                if self.stopping {
                    NSApplication.shared.reply(toApplicationShouldTerminate: true)
                } else {
                    self.setState("Workbench stopped (exit \(code))", running: false)
                }
            }
        }
        do {
            try process.run()
            child = process
            setState("Workbench process started", running: true)
        } catch {
            setState("Cannot start configured Python runtime", running: false)
        }
    }

    @objc private func openWorkbench() {
        guard let cfg = config, child?.isRunning == true, !stopping else { return }
        if let url = URL(string: "http://127.0.0.1:\(cfg.port)") {
            NSWorkspace.shared.open(url)
        }
    }

    private func updateLogin() {
        let status = SMAppService.mainApp.status
        loginItem.state = status == .enabled || status == .requiresApproval ? .on : .off
        loginItem.title = status == .requiresApproval ? "Start at Login (approval required)" : "Start at Login"
    }

    @objc private func toggleLogin() {
        do {
            if SMAppService.mainApp.status == .enabled || SMAppService.mainApp.status == .requiresApproval {
                try SMAppService.mainApp.unregister()
            } else {
                try SMAppService.mainApp.register()
            }
        } catch {
            let alert = NSAlert()
            alert.messageText = "Could not change FitBaus login item"
            alert.informativeText = "Check System Settings > General > Login Items."
            alert.runModal()
        }
        updateLogin()
    }

    @objc private func loginSettings() {
        SMAppService.openSystemSettingsLoginItems()
    }

    @objc private func quit() {
        NSApplication.shared.terminate(nil)
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard let process = child, process.isRunning else { return .terminateNow }
        if !stopping {
            stopping = true
            setState("Stopping · waiting for active work", running: true)
            process.interrupt()
        }
        return .terminateLater
    }
}

let app = NSApplication.shared
let launcher = Launcher()
app.delegate = launcher
app.setActivationPolicy(.accessory)
app.run()
