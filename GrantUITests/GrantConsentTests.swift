#if targetEnvironment(simulator) && YUNDU_NAVIGATION_TEST
import Foundation
import XCTest

final class GrantConsentTests: XCTestCase {
    @MainActor
    func testConsentAndRetry() {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchEnvironment["YUNDU_GRANT_CHECK"] = "1"
        app.launchEnvironment["YUNDU_MANUAL_TAP"] = "1"
        app.launch()
        XCTAssertTrue(app.wait(for: .runningForeground, timeout: 15))

        // Warm up XCTest before the fixture opens the first grant panel.
        // Both real buttons must still be disabled before becoming tappable.
        let begin = app.buttons["workbench.grant.start"].firstMatch
        XCTAssertTrue(begin.waitForExistence(timeout: 30))
        XCTAssertTrue(begin.isHittable)
        begin.tap()

        // Resolve the accessibility query every time. The first sheet can
        // disappear and be replaced between two observations.
        let confirm = app.buttons["workbench.long.confirm"].firstMatch
        let header = app.descendants(matching: .any)["workbench.panel.title"].firstMatch
        for attempt in 1...2 {
            let cutoff = ProcessInfo.processInfo.systemUptime + 20
            var sawDisabled = false
            var tapped = false
            repeat {
                if app.state == .notRunning {
                    XCTFail("App exited before confirmation \(attempt)")
                    return
                }
                if confirm.exists {
                    if !confirm.isEnabled {
                        sawDisabled = true
                    } else if sawDisabled && confirm.isHittable {
                        // The 423 crash was in UINavigationBar layout during
                        // authentication. Check the stable, custom title on
                        // both the initial confirmation and the retry.
                        XCTAssertTrue(header.exists, "Missing panel title on attempt \(attempt)")
                        XCTAssertEqual(header.label, "风险确认")
                        XCTAssertFalse(header.frame.isEmpty)
                        XCTAssertFalse(app.navigationBars.firstMatch.exists,
                                       "Unexpected navigation bar on attempt \(attempt)")
                        confirm.tap()
                        tapped = true
                        break
                    }
                }
                RunLoop.current.run(until: Date().addingTimeInterval(0.15))
            } while ProcessInfo.processInfo.systemUptime < cutoff
            XCTAssertTrue(sawDisabled, "Countdown did not disable button \(attempt)")
            XCTAssertTrue(tapped, "Confirmation \(attempt) was never tappable")
        }

        // Only the current app process can show this marker, after rejection,
        // retry, a single server receipt, Keychain round-trip and revocation.
        let done = app.descendants(matching: .any)["workbench.grant.passed"].firstMatch
        XCTAssertTrue(done.waitForExistence(timeout: 25), "Missing final grant verification")
        XCTAssertEqual(app.state, .runningForeground)
        XCTAssertFalse(confirm.exists)
    }
}
#endif
