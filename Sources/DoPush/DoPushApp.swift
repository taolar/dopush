import AppKit
import SwiftUI

@main
struct DoPushApp: App {
    @State private var runner = EngineRunner()

    var body: some Scene {
        WindowGroup("dopush · 归仓") {
            MainView(runner: runner)
                .onOpenURL { url in
                    runner.addSelectedFolders([url])
                    runner.navigateLocal(to: url.deletingLastPathComponent())
                }
        }
        .defaultSize(width: 960, height: 680)
        .windowResizability(.contentMinSize)
    }
}
