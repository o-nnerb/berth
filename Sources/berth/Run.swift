import BerthCore
import Darwin
import Foundation

private nonisolated(unsafe) var childPID: pid_t = 0

struct RunOptions {
    var lane: Lane?
    var sim: String?
    var label: String?
    var waitTimeout: Double?
    var shutdown = false
    var command: [String] = []

    init(_ arguments: [String]) throws {
        var rest = arguments[...]
        func value(_ flag: String) throws -> String {
            guard let value = rest.popFirst() else { throw usage("\(flag) needs a value") }
            return value
        }
        while let argument = rest.popFirst() {
            switch argument {
            case "--":
                command = Array(rest)
                rest = []
            case "--lane":
                guard let lane = Lane(rawValue: try value(argument)) else {
                    throw usage("--lane must be build, test or sim")
                }
                self.lane = lane
            case "--sim": sim = try value(argument)
            case "--label": label = try value(argument)
            case "--wait-timeout":
                guard let seconds = Double(try value(argument)), seconds >= 0 else {
                    throw usage("--wait-timeout needs a number of seconds")
                }
                waitTimeout = seconds
            case "--shutdown": shutdown = true
            default: throw usage("unknown option \(argument); put the command after --")
            }
        }
        if command.isEmpty { throw usage("nothing to run; use: berth run -- <command>") }
    }
}

func run(_ options: RunOptions) throws -> Int32 {
    // A nested `berth run` would wait on the slot its parent holds.
    if ProcessInfo.processInfo.environment["BERTH_TICKET"] != nil {
        return try spawn(options.command)
    }

    var candidates: [String] = []
    if let query = options.sim {
        candidates = Simulator.candidates(query, in: try Simulator.available()).map(\.udid)
        if candidates.isEmpty { throw BerthError("no available simulator matches '\(query)'") }
    }

    let store = try Store.standard()
    let lane = options.lane ?? Lane.infer(options.command)
    if store.limits()[lane] < 1 || (!candidates.isEmpty && store.limits().sim < 1) {
        throw BerthError("that lane is closed (limit 0); see `berth limit`")
    }
    var (ticket, descriptor) = try store.enqueue(
        lane: lane,
        label: options.label ?? options.command.joined(separator: " "),
        directory: FileManager.default.currentDirectoryPath,
        candidates: candidates)
    defer { store.finish(id: ticket.id, descriptor: descriptor) }

    let started = Date()
    var announced = false
    while true {
        if let admitted = try store.tryStart(id: ticket.id, descriptor: descriptor) {
            ticket = admitted
            break
        }
        if let timeout = options.waitTimeout, Date().timeIntervalSince(started) >= timeout {
            throw BerthError("gave up after \(Int(timeout))s in the queue", code: EX_TEMPFAIL)
        }
        if !announced {
            log("#\(ticket.id) waiting in the \(lane.rawValue) lane (see `berth status`)")
            announced = true
        }
        usleep(500_000)
    }
    log("#\(ticket.id) started after \(Int(Date().timeIntervalSince(started)))s")

    var command = options.command
    setenv("BERTH_TICKET", String(ticket.id), 1)
    if let udid = ticket.udid {
        log("#\(ticket.id) booting simulator \(udid)")
        try Simulator.boot(udid)
        setenv("BERTH_SIM_UDID", udid, 1)
        command = command.map { $0.replacingOccurrences(of: "{udid}", with: udid) }
    }
    defer {
        if options.shutdown, let udid = ticket.udid { Simulator.shutdown(udid) }
    }
    let status = try spawn(command)
    log("#\(ticket.id) finished with status \(status)")
    return status
}

/// Runs the command in our process group, forwarding termination signals to it.
private func spawn(_ command: [String]) throws -> Int32 {
    var arguments: [UnsafeMutablePointer<CChar>?] = command.map { strdup($0) } + [nil]
    defer { arguments.forEach { free($0) } }

    var pid: pid_t = 0
    let error = posix_spawnp(&pid, command[0], nil, nil, &arguments, environ)
    guard error == 0 else {
        throw BerthError("cannot run \(command[0]): \(String(cString: strerror(error)))", code: 127)
    }
    childPID = pid
    for number in [SIGINT, SIGTERM, SIGHUP] {
        signal(number) { number in
            if childPID > 0 { kill(childPID, number) }
        }
    }

    var status: Int32 = 0
    while waitpid(pid, &status, 0) == -1 {
        if errno != EINTR { throw BerthError("lost track of \(command[0])") }
    }
    childPID = 0
    let terminating = status & 0x7f
    return terminating == 0 ? (status >> 8) & 0xff : 128 + terminating
}
