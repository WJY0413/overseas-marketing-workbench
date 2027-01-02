import AppKit
import WebKit
import Darwin

// Only fixed entry points. No command parsing or shell expansion.
struct Installation {
    let python: URL
    let host: URL
    let profile: URL
    let version: String

    init?() {
        guard let resources = Bundle.main.resourceURL,
              let info = Bundle.main.infoDictionary,
              let version = info["CFBundleShortVersionString"] as? String,
              let identity = info["CFBundleIdentifier"] as? String,
              let runtime = info["WorkbenchInterpreter"] as? String else { return nil }
        self.version = version
        host = resources.appendingPathComponent("program/native_host.py")
        python = runtime == "embedded"
            ? resources.appendingPathComponent("runtime/bin/python3.12")
            : URL(fileURLWithPath: runtime)
        // The test identity can never select the installed candidate's profile.
        // Both GUI and stdio clients use this fixed mapping, never a CLI path.
        let directory: String
        switch identity {
        case "local.workbench.mail.native": directory = "Workbench-6.3"
        case "local.workbench.mail.native.n631check": directory = "Workbench-6.3.1-Check"
        default: return nil
        }
        profile = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support")
            .appendingPathComponent(directory)
        guard FileManager.default.isExecutableFile(atPath: python.path),
              FileManager.default.isReadableFile(atPath: host.path) else { return nil }
    }

    func arguments(_ role: String) -> [String] {
        ["-I", "-S", "-B", host.path, role, profile.path]
    }

    func runTool(_ role: String) -> Never {
        // No NSApplication, browser or second Workbench server for stdio clients.
        let strings = [python.path] + arguments(role)
        let argv: [UnsafeMutablePointer<CChar>?] = strings.map { strdup($0) } + [nil]
        _ = execv(python.path, argv)
        exit(1)
    }
}

struct Greeting: Decodable {
    let port: Int
    let version: String
    let grant: String
    let welcome: Bool
    let control: String?
    var initialPath: String { welcome ? "/welcome" : "/inbox" }

    func valid(for build: String) -> Bool {
        (1024...65535).contains(port) && version == build &&
        grant.utf8.count == 64 && grant.utf8.allSatisfy { (48...57).contains($0) || (97...102).contains($0) }
    }
}

@MainActor
final class Workbench: NSObject, NSApplicationDelegate, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate {
    private let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1180, height: 760),
                                  styleMask: [.titled, .closable, .miniaturizable, .resizable],
                                  backing: .buffered, defer: false)
    private var browser: WKWebView?
    private var titleObservation: NSKeyValueObservation?
    private var child: Process?
    private var control: FileHandle?
    private var port: Int?
    private var modeKey: String?
    private var live = false
    private var switching = false
    private var quitting = false
    private var ready = false
    private var failed = false
    private let routes = [("收件箱", "/inbox"), ("通讯录", "/address-book"), ("工作台", "/"),
                          ("客户", "/crm"), ("邮件模板", "/templates"), ("发送记录", "/send-records"),
                          ("使用引导", "/welcome")]

    func applicationDidFinishLaunching(_ notification: Notification) {
        menus()
        window.title = "Workbench"
        window.subtitle = "本机演练 · 对外发送已关闭"
        window.minSize = NSSize(width: 680, height: 480)
        window.isReleasedWhenClosed = false
        window.isRestorable = false
        window.delegate = self
        window.center()
        let message = NSTextField(labelWithString: "正在打开 Workbench…")
        message.textColor = .secondaryLabelColor
        message.alignment = .center
        message.frame = window.contentView!.bounds
        message.frame.size.height = 24
        message.frame.origin.y = window.contentView!.bounds.midY
        message.autoresizingMask = [.width, .minYMargin, .maxYMargin]
        window.contentView?.addSubview(message)
        if CommandLine.arguments.dropFirst().elementsEqual(["--background"]) {
            NSApp.dockTile.badgeLabel = "后台"
        } else {
            window.makeKeyAndOrderFront(nil)
        }

        guard let install = Installation() else {
            fail("找不到应用内程序或 Python 运行时。请核对安装包。")
            return
        }
        let old = install.profile.deletingLastPathComponent()
            .appendingPathComponent("Workbench-6.1.0-Native-RC/data/workbench.db")
        if install.profile.lastPathComponent == "Workbench-6.3",
           !FileManager.default.fileExists(atPath: install.profile.path),
           FileManager.default.fileExists(atPath: old.path) {
            guard !CommandLine.arguments.contains("--background") else {
                NSApp.terminate(nil)
                return
            }
            let prompt = NSAlert()
            prompt.messageText = "是否从 Mac 预览版导入本地业务库？"
            prompt.informativeText = "请先退出旧版并处理待发及结果未明的邮件。导入会保留原库和发送历史，停用发件邮箱与自动跟进，清除新库中的发件授权，暂停队列。收件账号和外部库需重新设置。选择全新开始会建立独立空库，此后不再提示。"
            prompt.addButton(withTitle: "导入业务库")
            prompt.addButton(withTitle: "全新开始")
            prompt.addButton(withTitle: "稍后再说并退出")
            switch prompt.runModal() {
            case .alertFirstButtonReturn:
                message.stringValue = "正在导入本地业务库并校验…"
                let task = Process()
                task.executableURL = install.python
                task.arguments = install.arguments("--import-preview")
                task.currentDirectoryURL = install.host.deletingLastPathComponent()
                task.environment = ["PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": install.profile.path]
                task.standardError = FileHandle.nullDevice
                task.terminationHandler = { [weak self] process in
                    DispatchQueue.main.async {
                        guard let self = self, !self.quitting else { return }
                        guard process.terminationStatus == 0 else {
                            self.fail("未完成导入。请检查旧版是否已退出、旧队列是否还有待发或结果未知的邮件，以及磁盘空间和资料目录。请保留旧库。")
                            return
                        }
                        message.stringValue = "正在打开 Workbench…"
                        self.startWorkspace(install)
                    }
                }
                do { try task.run() } catch { fail("无法启动本机导入。原库保留。") }
                return
            case .alertSecondButtonReturn: break
            default:
                NSApp.terminate(nil)
                return
            }
        }
        startWorkspace(install)
    }

    private func startWorkspace(_ install: Installation) {
        // Start WebKit and the service concurrently. No readiness polling.
        start(install)
        guard !failed else { return }
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        config.preferences.javaScriptCanOpenWindowsAutomatically = false
        let web = WKWebView(frame: window.contentView!.bounds, configuration: config)
        web.navigationDelegate = self
        web.uiDelegate = self
        web.allowsBackForwardNavigationGestures = true
        browser = web
        // WebKit can publish a page's title after didFinish. Read the current
        // view on the main queue so an older notification cannot restore a stale title.
        titleObservation = web.observe(\.title, options: [.new]) { [weak self] _, _ in
            DispatchQueue.main.async { self?.updateWindowTitle() }
        }
    }

    private func updateWindowTitle() {
        guard ready, !quitting, !failed, let web = browser, local(web.url) else { return }
        let title = web.title?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        window.title = title.isEmpty ? "Workbench" : title
    }

    private func start(_ installation: Installation) {
        let proc = Process()
        let input = Pipe(), output = Pipe()
        proc.standardInput = input
        proc.standardOutput = output
        proc.standardError = FileHandle.nullDevice
        proc.executableURL = installation.python
        proc.arguments = installation.arguments("--serve")
        proc.currentDirectoryURL = installation.host.deletingLastPathComponent()
        proc.environment = ["PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": installation.profile.path]
        proc.terminationHandler = { [weak self] _ in
            DispatchQueue.main.async { self?.stopped() }
        }
        do { try proc.run() }
        catch {
            fail("无法启动本地邮件服务。请检查应用内运行时。")
            return
        }
        child = proc
        control = input.fileHandleForWriting
        let handle = output.fileHandleForReading
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            var data = Data()
            while data.count <= 512 && !data.contains(10) {
                let part = handle.availableData
                if part.isEmpty { break }
                data.append(part)
            }
            let greeting = data.count <= 512 ? (try? JSONDecoder().decode(Greeting.self, from: data)) : nil
            DispatchQueue.main.async {
                self?.openWorkspace(greeting, version: installation.version)
            }
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 30) { [weak self] in
            guard let self = self, !self.ready else { return }
            self.fail("本地服务启动超时。请检查是否已有实例占用本次资料目录。")
        }
    }

    private func openWorkspace(_ greeting: Greeting?, version: String) {
        guard !quitting, !failed else { return }
        guard let greeting = greeting, greeting.valid(for: version), child?.isRunning == true,
              let url = URL(string: "http://127.0.0.1:\(greeting.port)" + greeting.initialPath) else {
            fail("本地服务未就绪。请核对构建版本及独立数据目录。")
            return
        }
        modeKey = greeting.control
        port = greeting.port
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData)
        request.setValue(greeting.grant, forHTTPHeaderField: "X-Workbench-Launch")
        browser?.load(request)
    }

    private func local(_ url: URL?) -> Bool {
        guard let url = url, let port = port, url.scheme == "http", url.host == "127.0.0.1",
              url.port == port, url.user == nil, url.password == nil else { return false }
        return true
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if !quitting, !failed, action.navigationType == .linkActivated,
           action.sourceFrame.isMainFrame, local(action.sourceFrame.request.url),
           let source = action.sourceFrame.request.url?.path,
           ["/linkedin-connections", "/linkedin-library"].contains(source),
           let dest = action.request.url, dest.scheme == "https",
           let host = dest.host?.lowercased(), host == "linkedin.com" || host.hasSuffix(".linkedin.com"),
           dest.user == nil, dest.password == nil, dest.port == nil {
            decisionHandler(.cancel)
            NSWorkspace.shared.open(dest)
            return
        }
        guard !quitting, !failed, let frame = action.targetFrame else {
            decisionHandler(.cancel)
            return
        }
        let url = action.request.url
        let preview = !frame.isMainFrame && ["about:blank", "about:srcdoc"].contains(url?.absoluteString ?? "")
        decisionHandler(local(url) || preview ? .allow : .cancel)
    }

    func webView(_ webView: WKWebView, decidePolicyFor response: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        guard let http = response.response as? HTTPURLResponse, local(http.url) else {
            let preview = ["about:blank", "about:srcdoc"].contains(response.response.url?.absoluteString ?? "")
            decisionHandler(!response.isForMainFrame && preview ? .allow : .cancel)
            return
        }
        if !ready && response.isForMainFrame && http.statusCode != 200 {
            decisionHandler(.cancel)
            fail("工作区无法打开。已停止加载，不会切换到其他本地服务。")
            return
        }
        let disposition = http.value(forHTTPHeaderField: "Content-Disposition") ?? ""
        if disposition.lowercased().hasPrefix("attachment") {
            decisionHandler(.download)
        } else {
            decisionHandler(response.canShowMIMEType ? .allow : .cancel)
        }
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        guard local(webView.url), !quitting, !failed else { return }
        if !ready {
            window.contentView = webView
            window.makeFirstResponder(webView)
            ready = true
        }
        updateWindowTitle()
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!,
                 withError error: Error) {
        if !ready && !quitting { fail("无法连接本次启动的邮件服务。") }
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        fail("页面进程已退出。为避免重复操作，请重新打开 Workbench。")
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        guard frame.isMainFrame, local(frame.request.url) else {
            completionHandler(false)
            return
        }
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle: "取消")
        alert.addButton(withTitle: "确认")
        alert.beginSheetModal(for: window) { response in completionHandler(response == .alertSecondButtonReturn) }
    }

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        guard frame.isMainFrame, local(frame.request.url) else { completionHandler(); return }
        let alert = NSAlert()
        alert.messageText = message
        alert.beginSheetModal(for: window) { _ in completionHandler() }
    }

    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        guard frame.isMainFrame, local(frame.request.url) else { completionHandler(nil); return }
        let panel = NSOpenPanel()
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.beginSheetModal(for: window) { reply in completionHandler(reply == .OK ? panel.urls : nil) }
    }

    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse,
                 didBecome download: WKDownload) {
        download.delegate = self
    }

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse,
                  suggestedFilename: String, completionHandler: @escaping (URL?) -> Void) {
        guard local(response.url) else { completionHandler(nil); return }
        let panel = NSSavePanel()
        panel.nameFieldStringValue = (suggestedFilename as NSString).lastPathComponent
        panel.beginSheetModal(for: window) { result in
            guard result == .OK, let url = panel.url, !FileManager.default.fileExists(atPath: url.path)
                else { completionHandler(nil); return }
            completionHandler(url)
        }
    }

    func download(_ download: WKDownload, willPerformHTTPRedirection response: HTTPURLResponse,
                  newRequest request: URLRequest, decisionHandler: @escaping (WKDownload.RedirectPolicy) -> Void) {
        decisionHandler(.cancel)
    }

    private func menus() {
        let bar = NSMenu()
        func menu(_ name: String) -> NSMenu {
            let entry = NSMenuItem()
            bar.addItem(entry)
            let sub = NSMenu(title: name)
            entry.submenu = sub
            return sub
        }
        let app = menu("Workbench")
        app.addItem(withTitle: "关于 Workbench", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        app.addItem(.separator())
        app.addItem(withTitle: "发送模式…", action: #selector(changeMode), keyEquivalent: "").target = self
        app.addItem(withTitle: "打开资料目录", action: #selector(showProfile), keyEquivalent: "").target = self
        app.addItem(withTitle: "检查更新…", action: #selector(updates), keyEquivalent: "").target = self
        app.addItem(.separator())
        app.addItem(withTitle: "隐藏 Workbench", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        app.addItem(withTitle: "退出 Workbench", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        let file = menu("文件")
        file.addItem(withTitle: "显示工作台", action: #selector(restoreWindow), keyEquivalent: "0").target = self
        file.addItem(withTitle: "关闭窗口…", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        let edit = menu("编辑")
        for (name, action, key) in [("撤销","undo:","z"), ("重做","redo:","Z"), ("剪切","cut:","x"),
                                    ("拷贝","copy:","c"), ("粘贴","paste:","v"), ("全选","selectAll:","a")] {
            edit.addItem(withTitle: name, action: NSSelectorFromString(action), keyEquivalent: key)
        }
        let view = menu("显示")
        for (name, tag, key) in [("放大",1,"+"), ("缩小",-1,"-"), ("实际大小",0,"0")] {
            let item = view.addItem(withTitle: name, action: #selector(zoomPage(_:)), keyEquivalent: key)
            item.tag = tag
            item.target = self
        }
        let go = menu("前往")
        for (index, route) in routes.enumerated() {
            let item = go.addItem(withTitle: route.0, action: #selector(showPage(_:)), keyEquivalent: String(index + 1))
            item.tag = index
            item.target = self
        }
        go.addItem(.separator())
        go.addItem(withTitle: "后退", action: #selector(back), keyEquivalent: "[").target = self
        go.addItem(withTitle: "前进", action: #selector(forward), keyEquivalent: "]").target = self
        NSApp.mainMenu = bar
    }

    @objc private func showProfile() {
        guard ready, let install = Installation() else { return }
        NSWorkspace.shared.open(install.profile)
    }

    @objc private func updates() {
        guard let url = URL(string: "https://github.com/WJY0413/overseas-marketing-workbench/releases/latest") else { return }
        NSWorkspace.shared.open(url)
    }

    @objc private func changeMode() {
        guard ready, !failed, !switching, !quitting, window.attachedSheet == nil,
              let port = port else { return }
        restoreWindow()
        let alert = NSAlert()
        guard let key = modeKey, key.utf8.count == 64 else {
            alert.messageText = "隔离验收版只允许演练"
            alert.beginSheetModal(for: window, completionHandler: nil)
            return
        }
        let enable = !live
        alert.messageText = enable ? "开启本次会话的真实发送？" : "切回演练模式？"
        alert.informativeText = enable
            ? "确认后，正式模式下新审批并排队的邮件将实际发给收件人。已有队列会暂停。请核对发件人、收件人和发信时段。退出应用后恢复演练。"
            : "正在提交的邮件会先完成。其余队列将暂停，真实审批不能作为演练审批使用。"
        alert.addButton(withTitle: "取消")
        alert.addButton(withTitle: enable ? "开启真实发送" : "切回演练")
        alert.beginSheetModal(for: window) { [weak self] choice in
            guard let self = self, !self.quitting, choice == .alertSecondButtonReturn else { return }
            self.browser?.isHidden = true
            let target = enable ? "live" : "practice"
            let origin = "http://127.0.0.1:\(port)"
            guard let url = URL(string: origin + "/native/mode/" + target) else { return }
            var request = URLRequest(url: url, timeoutInterval: 90)
            request.httpMethod = "POST"
            request.setValue(origin, forHTTPHeaderField: "Origin")
            request.setValue(key, forHTTPHeaderField: "X-Workbench-Control")
            self.switching = true
            self.window.subtitle = "正在确认发送模式…"
            let config = URLSessionConfiguration.ephemeral
            config.httpCookieStorage = nil
            config.connectionProxyDictionary = [:]
            let session = URLSession(configuration: config)
            session.dataTask(with: request) { [weak self] data, response, _ in
                let ok = (response as? HTTPURLResponse)?.statusCode == 200
                    && data == Data(target.utf8) && response?.url == url
                DispatchQueue.main.async {
                    guard let self = self, !self.quitting else { return }
                    self.switching = false
                    guard ok else {
                        self.fail("发送模式未确认。应用将退出，请检查同步状态和队列后重开。")
                        return
                    }
                    self.browser?.isHidden = false
                    self.live = enable
                    self.window.subtitle = enable ? "真实发送 · 已开启" : "本机演练 · 对外发送已关闭"
                    self.browser?.load(URLRequest(url: URL(string: origin + "/settings")!))
                }
            }.resume()
            session.finishTasksAndInvalidate()
        }
    }

    @objc private func showPage(_ item: NSMenuItem) {
        guard ready, !switching, let port = port, routes.indices.contains(item.tag),
              let url = URL(string: "http://127.0.0.1:\(port)" + routes[item.tag].1) else { return }
        restoreWindow()
        if live && url.path == "/welcome" {
            let alert = NSAlert()
            alert.messageText = "使用引导前，请先切回演练模式"
            alert.beginSheetModal(for: window, completionHandler: nil)
            return
        }
        browser?.load(URLRequest(url: url))
    }
    @objc private func zoomPage(_ item: NSMenuItem) {
        guard let browser = browser else { return }
        browser.pageZoom = item.tag == 0 ? 1 : min(2, max(0.75, browser.pageZoom + CGFloat(item.tag) * 0.1))
    }
    @objc private func back() { if browser?.canGoBack == true { browser?.goBack() } }
    @objc private func forward() { if browser?.canGoForward == true { browser?.goForward() } }

    private func fail(_ message: String) {
        guard !failed, !quitting else { return }
        failed = true
        browser?.stopLoading()
        let alert = NSAlert()
        alert.messageText = "Workbench"
        alert.informativeText = message
        alert.addButton(withTitle: "退出")
        alert.runModal()
        NSApp.terminate(nil)
    }

    // Only an explicit choice keeps this interactive owner alive. No helper,
    // login item, second scheduler, polling or persistent preference.
    func windowShouldClose(_ sender: NSWindow) -> Bool {
        guard !quitting, !failed else { return true }
        guard ready else {
            NSApp.terminate(nil)
            return false
        }
        guard !switching, sender.attachedSheet == nil else { return false }
        let alert = NSAlert()
        alert.messageText = "关闭工作台后，是否继续运行任务？"
        alert.informativeText = "在后台继续会保留当前窗口内容、队列和已开启的收件同步。点击 Dock 图标可返回。退出会停止调度和同步，待处理任务保留到下次启动。" + (live ? "当前是真实发送模式。" : "当前是演练模式。")
        alert.addButton(withTitle: "取消")
        alert.addButton(withTitle: "在后台继续")
        alert.addButton(withTitle: "退出 Workbench")
        alert.beginSheetModal(for: sender) { [weak self] response in
            guard let self = self, !self.quitting, !self.failed else { return }
            if response == .alertSecondButtonReturn {
                self.window.orderOut(nil)
                NSApp.dockTile.badgeLabel = "后台"
            } else if response == .alertThirdButtonReturn {
                NSApp.terminate(nil)
            }
        }
        return false
    }

    @objc private func restoreWindow() {
        guard !quitting, !failed else { return }
        NSApp.dockTile.badgeLabel = nil
        if window.isMiniaturized { window.deminiaturize(nil) }
        window.makeKeyAndOrderFront(nil)
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        restoreWindow()
        return false
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if child == nil { return .terminateNow }
        quitting = true
        NSApp.dockTile.badgeLabel = nil
        browser?.stopLoading()
        titleObservation = nil
        window.contentView = nil
        browser = nil
        try? control?.close()
        control = nil
        return .terminateLater
    }

    private func stopped() {
        child = nil
        if quitting { NSApp.reply(toApplicationShouldTerminate: true) }
        else { fail("本地服务已停止。请确认资料目录可用且未被其他实例占用。") }
    }
}

@main
struct Launch {
    @MainActor static func main() {
        let args = Array(CommandLine.arguments.dropFirst())
        if args == ["--mcp"] || args == ["--backup"] {
            guard let install = Installation() else { exit(1) }
            install.runTool(args[0])
        }
        // Never fall through to a GUI on a malformed automation invocation.
        guard args.isEmpty || args == ["--background"] || (args.count == 1 && args[0].hasPrefix("-psn_")) else { exit(64) }
        let application = NSApplication.shared
        let delegate = Workbench()
        application.setActivationPolicy(.regular)
        application.delegate = delegate
        withExtendedLifetime(delegate) { application.run() }
    }
}
