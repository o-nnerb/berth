import Foundation
import Testing

@testable import BerthCore

private func ticket(
    _ id: Int, _ lane: Lane = .build, sims: [String] = [], udid: String? = nil,
    running: Bool = false
) -> Ticket {
    Ticket(
        id: id, pid: 0, lane: lane, label: "", directory: "", candidates: sims, udid: udid,
        running: running)
}

@Suite struct SchedulerTests {
    @Test func oldestWaitingJobGoesFirst() {
        let queue = [ticket(1), ticket(2)]
        #expect(Scheduler.admit(id: 1, tickets: queue, limits: Limits()) != nil)
        #expect(Scheduler.admit(id: 2, tickets: queue, limits: Limits()) == nil)
        #expect(Scheduler.admit(id: 2, tickets: queue, limits: Limits(build: 2)) != nil)
    }

    @Test func lanesAreIndependent() {
        let queue = [ticket(1, running: true), ticket(2, .test)]
        #expect(Scheduler.admit(id: 2, tickets: queue, limits: Limits()) != nil)
    }

    @Test func leasesAFreeSimulator() {
        let queue = [ticket(1, .build, sims: ["a"], udid: "a", running: true),
            ticket(2, .test, sims: ["a", "b"])]
        #expect(Scheduler.admit(id: 2, tickets: queue, limits: Limits())?.udid == "b")
    }

    @Test func blockedSimulatorJobDoesNotStallTheLane() {
        let queue = [ticket(1, .build, sims: ["a"], udid: "a", running: true),
            ticket(2, .test, sims: ["a"]), ticket(3, .test)]
        #expect(Scheduler.admit(id: 2, tickets: queue, limits: Limits()) == nil)
        #expect(Scheduler.admit(id: 3, tickets: queue, limits: Limits()) != nil)
    }

    @Test func simulatorLimitSpansLanes() {
        let queue = [ticket(1, .build, sims: ["a"], udid: "a", running: true),
            ticket(2, .test, sims: ["b"])]
        #expect(Scheduler.admit(id: 2, tickets: queue, limits: Limits(sim: 1)) == nil)
    }
}

@Suite struct StoreTests {
    @Test func queuesAndReclaimsDeadTickets() throws {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let store = try Store(root: root)

        let first = try store.enqueue(lane: .build, label: "a", directory: "/", candidates: [])
        let second = try store.enqueue(lane: .build, label: "b", directory: "/", candidates: [])
        #expect(try store.tryStart(id: first.ticket.id, descriptor: first.descriptor) != nil)
        #expect(try store.tryStart(id: second.ticket.id, descriptor: second.descriptor) == nil)

        // Closing the descriptor is what the kernel does when a process dies.
        close(first.descriptor)
        #expect(try store.tryStart(id: second.ticket.id, descriptor: second.descriptor) != nil)
        #expect(try store.tickets().map(\.label) == ["b"])
        store.finish(id: second.ticket.id, descriptor: second.descriptor)
        #expect(try store.tickets().isEmpty)
    }
}

@Suite struct HookTests {
    @Test(arguments: [
        "xcodebuild -scheme App build",
        "cd app && swift test",
        "DEVELOPER_DIR=/x xcrun xcodebuild test | tail -5",
        "xcrun simctl boot ABC",
        "berth status; swift build",
    ])
    func deniesUnqueued(command: String) {
        #expect(Hook.unqueued(in: command) != nil)
    }

    @Test(arguments: [
        "berth run -- xcodebuild test",
        "xcodebuild -list",
        "swift package resolve",
        "echo 'swift build && xcodebuild'",
        "git commit -m \"fix; swift test\"",
        "BERTH_SKIP=1 swift build",
    ])
    func allows(command: String) {
        #expect(Hook.unqueued(in: command) == nil)
    }

    @Test func answersOnlyForBash() throws {
        let bash = Data(#"{"tool_name":"Bash","tool_input":{"command":"swift build"}}"#.utf8)
        let output = try #require(Hook.response(to: bash))
        #expect(String(decoding: output, as: UTF8.self).contains(#""permissionDecision":"deny""#))
        let read = Data(#"{"tool_name":"Read","tool_input":{}}"#.utf8)
        #expect(Hook.response(to: read) == nil)
    }
}

@Suite struct SetupTests {
    @Test func installIsIdempotentAndKeepsSettings() throws {
        let original = Data(#"{"model":"opus"}"#.utf8)
        let once = try Setup.settings(merging: original)
        let twice = try Setup.settings(merging: once)
        #expect(once == twice)
        #expect(String(decoding: once, as: UTF8.self).contains(#""model" : "opus""#))

        let memory = Setup.memory(merging: "# App\n")
        #expect(memory.hasPrefix("# App\n\n"))
        #expect(Setup.memory(merging: memory) == memory)
    }

    @Test func refusesToOverwriteBrokenSettings() {
        #expect(throws: (any Error).self) { try Setup.settings(merging: Data("{".utf8)) }
        #expect(throws: (any Error).self) { try Setup.settings(merging: Data("[]".utf8)) }
    }
}

@Suite struct SimulatorTests {
    @Test func nameMatchesOnlyTheNewestRuntime() throws {
        let json = """
            {"devices":{
              "com.apple.CoreSimulator.SimRuntime.iOS-9-0":[{"udid":"old","name":"iPhone","state":"Shutdown"}],
              "com.apple.CoreSimulator.SimRuntime.iOS-27-3":[{"udid":"new","name":"iPhone","state":"Shutdown"}]}}
            """
        let devices = try Simulator.parse(Data(json.utf8))
        #expect(Simulator.candidates("iphone", in: devices).map(\.udid) == ["new"])
        #expect(Simulator.candidates("old", in: devices).map(\.udid) == ["old"])
    }
}
