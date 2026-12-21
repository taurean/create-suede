import XCTest

/// What `suede sim drive` hands over, already checked: the app under test and the steps to run on it.
struct Plan: Decodable {
    let app: String
    let steps: [Step]
    let outcome: String
    let failureScreenshot: String
}

struct Step: Decodable {
    enum Verb: String, Decodable {
        case tap, type, swipe, wait, alert, home, reopen, screenshot, tree
    }

    let verb: Verb
    let value: String
    let app: String
    let timeout: TimeInterval
}

struct Outcome: Encodable {
    var done = 0
    var failure: String?
}

struct StepFailure: Error {
    let message: String
}

@MainActor
final class Driver: XCTestCase {
    private let springboard = XCUIApplication(bundleIdentifier: "com.apple.springboard")
    private var plan: Plan!
    private var outcome = Outcome()

    func testDrive() throws {
        continueAfterFailure = false
        let path = try XCTUnwrap(ProcessInfo.processInfo.environment["SUEDE_PLAN"], "run this with `suede sim drive`")
        plan = try JSONDecoder().decode(Plan.self, from: Data(contentsOf: URL(fileURLWithPath: path)))
        // Starting the test runner sends the app under test to the background.
        XCUIApplication(bundleIdentifier: plan.app).activate()
        for step in plan.steps {
            do {
                try run(step)
            } catch let failure as StepFailure {
                XCTFail(failure.message)
                return
            }
            outcome.done += 1
            try save(outcome)
        }
    }

    /// Every failure ends here, XCTest's own included, such as an element that cannot be tapped.
    nonisolated override func record(_ issue: XCTIssue) {
        MainActor.assumeIsolated {
            if plan != nil, outcome.failure == nil {
                outcome.failure = issue.compactDescription
                do {
                    try saveScreenshot(to: plan.failureScreenshot)
                } catch {
                    outcome.failure! += " (no screenshot: \(error.localizedDescription))"
                }
                try? save(outcome)
            }
        }
        super.record(issue)
    }

    private func run(_ step: Step) throws {
        let app = XCUIApplication(bundleIdentifier: step.app)
        switch step.verb {
        case .tap:
            let element = try find(step, in: app)
            try requireNoAlert(over: step.app)
            element.tap()
        case .type:
            try requireNoAlert(over: step.app)
            app.typeText(step.value)
        case .swipe:
            try requireNoAlert(over: step.app)
            swipe(app, step.value)
        case .wait:
            _ = try find(step, in: app)
        case .alert:
            try answerAlert(step)
        case .home:
            XCUIDevice.shared.press(.home)
        case .reopen:
            app.activate()
        case .screenshot:
            try saveScreenshot(to: step.value)
        case .tree:
            try app.debugDescription.write(toFile: step.value, atomically: true, encoding: .utf8)
        }
    }

    private func find(_ step: Step, in app: XCUIApplication) throws -> XCUIElement {
        let named = NSPredicate(format: "label == %@ OR identifier == %@", step.value, step.value)
        let element = app.descendants(matching: .any).matching(named).firstMatch
        guard element.waitForExistence(timeout: step.timeout) else {
            throw StepFailure(message: "nothing labelled or identified \"\(step.value)\" in \(step.app) "
                + "after \(step.timeout.formatted()) s")
        }
        // A tab and the title of its screen often share a label; the button is the one a person taps.
        let button = app.buttons.matching(named).firstMatch
        return button.exists ? button : element
    }

    /// XCTest dismisses a system alert that is in the way by itself, which would answer it unseen.
    private func requireNoAlert(over app: String) throws {
        let alert = springboard.alerts.firstMatch
        guard app == "com.apple.springboard" || alert.waitForNonExistence(timeout: 2) else {
            throw StepFailure(message: "the system alert \"\(alert.label)\" covers \(app); answer it with an alert step")
        }
    }

    private func answerAlert(_ step: Step) throws {
        let alert = springboard.alerts.firstMatch
        guard alert.waitForExistence(timeout: step.timeout) else {
            throw StepFailure(message: "no system alert after \(step.timeout.formatted()) s")
        }
        let answers = step.value == "allow"
            ? ["Allow", "Allow While Using App", "Allow Full Access", "OK"]
            : ["Don’t Allow", "Ask App Not to Track"]
        guard let button = answers.map({ alert.buttons[$0] }).first(where: { $0.exists }) else {
            let labels = alert.buttons.allElementsBoundByIndex.map(\.label).joined(separator: ", ")
            throw StepFailure(message: "the system alert \"\(alert.label)\" has no button that means \(step.value), "
                + "only: \(labels); tap one of them in com.apple.springboard")
        }
        button.tap()
    }

    private func swipe(_ app: XCUIApplication, _ direction: String) {
        switch direction {
        case "up": app.swipeUp()
        case "down": app.swipeDown()
        case "left": app.swipeLeft()
        default: app.swipeRight()
        }
    }

    private func saveScreenshot(to path: String) throws {
        try XCUIScreen.main.screenshot().pngRepresentation.write(to: URL(fileURLWithPath: path))
    }

    private func save(_ outcome: Outcome) throws {
        try JSONEncoder().encode(outcome).write(to: URL(fileURLWithPath: plan.outcome))
    }
}
