import BerthCore
import Darwin
import Foundation

let version = "0.1.0"
let help = """
    berth \(version): build, test and simulator queues for Claude Code on macOS

    usage:
      berth run [--lane build|test|sim] [--sim <name|udid>] [--label <text>]
                [--wait-timeout <seconds>] [--shutdown] -- <command>
      berth status [--json]           running and waiting jobs
      berth sims                      simulators and who holds them
      berth limit [<lane> <n>]        show or set how many jobs a lane runs
      berth cancel <id>               stop a queued or running job
      berth init [--project <dir>]    add the Claude Code hook and CLAUDE.md notes
      berth hook pre-tool-use         (called by Claude Code)
    """

func log(_ message: String) {
    FileHandle.standardError.write(Data("berth: \(message)\n".utf8))
}

func usage(_ message: String) -> BerthError {
    BerthError(message, code: EX_USAGE)
}

func main(_ arguments: [String]) throws -> Int32 {
    let rest = Array(arguments.dropFirst())
    switch arguments.first {
    case "run":
        return try run(RunOptions(rest))

    case "status":
        let tickets = try Store.standard().tickets()
        if rest.contains("--json") {
            let encoder = JSONEncoder()
            encoder.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
            print(String(decoding: try encoder.encode(tickets), as: UTF8.self))
        } else if tickets.isEmpty {
            print("queue is empty")
        } else {
            for ticket in tickets {
                let state = ticket.running ? "running" : "waiting"
                let device = ticket.udid.map { " sim=\($0)" } ?? ""
                print("#\(ticket.id) \(state) \(ticket.lane.rawValue)\(device)  \(ticket.label)")
                print("    \(ticket.directory)")
            }
        }

    case "sims":
        let tickets = try Store.standard().tickets()
        for device in try Simulator.available() {
            let holder = tickets.first { $0.udid == device.udid }
            let lease = holder.map { "  leased by #\($0.id)" } ?? ""
            print("\(device.udid)  \(device.name) (\(device.runtime), \(device.state))\(lease)")
        }

    case "limit":
        let store = try Store.standard()
        if rest.count == 2, let lane = Lane(rawValue: rest[0]), let count = Int(rest[1]), count >= 0 {
            try store.setLimit(lane, count)
        } else if !rest.isEmpty {
            throw usage("use: berth limit <build|test|sim> <n>")
        }
        let limits = store.limits()
        for lane in Lane.allCases { print("\(lane.rawValue) \(limits[lane])") }

    case "cancel":
        guard rest.count == 1, let id = Int(rest[0].trimmingPrefix("#")) else {
            throw usage("use: berth cancel <id>")
        }
        // Only live tickets are listed, so the pid cannot have been reused.
        guard let ticket = try Store.standard().tickets().first(where: { $0.id == id }) else {
            throw BerthError("no job #\(id)")
        }
        kill(ticket.pid, SIGTERM)

    case "init":
        var project = FileManager.default.currentDirectoryPath
        if rest.count == 2, rest[0] == "--project" {
            project = rest[1]
        } else if !rest.isEmpty {
            throw usage("use: berth init [--project <dir>]")
        }
        for file in try Setup.install(in: URL(fileURLWithPath: project)) { print("wrote \(file)") }

    case "hook":
        guard rest == ["pre-tool-use"] else { throw usage("use: berth hook pre-tool-use") }
        if let response = Hook.response(to: FileHandle.standardInput.readDataToEndOfFile()) {
            print(String(decoding: response, as: UTF8.self))
        }

    case "--version":
        print(version)

    case nil, "help", "--help", "-h":
        print(help)

    case .some(let command):
        throw usage("unknown command \(command); see `berth help`")
    }
    return 0
}

do {
    exit(try main(Array(CommandLine.arguments.dropFirst())))
} catch let error as BerthError {
    log(error.description)
    exit(error.code)
} catch {
    log("\(error)")
    exit(1)
}
