import Darwin
import Foundation

public struct BerthError: Error, CustomStringConvertible {
    public let description: String
    public let code: Int32

    public init(_ description: String, code: Int32 = 1) {
        self.description = description
        self.code = code
    }
}

/// Queue state on disk. There is no daemon: every `berth run` holds an `flock` on its
/// own ticket file, so the kernel frees its slot if the process dies for any reason.
public struct Store: Sendable {
    public let root: URL
    private var ticketsDirectory: URL { root.appendingPathComponent("tickets") }
    private var configFile: URL { root.appendingPathComponent("config.json") }

    public init(root: URL) throws {
        self.root = root
        try FileManager.default.createDirectory(
            at: ticketsDirectory, withIntermediateDirectories: true)
    }

    public static func standard() throws -> Store {
        if let home = ProcessInfo.processInfo.environment["BERTH_HOME"], !home.isEmpty {
            return try Store(root: URL(fileURLWithPath: home))
        }
        let support = FileManager.default.urls(
            for: .applicationSupportDirectory, in: .userDomainMask)[0]
        return try Store(root: support.appendingPathComponent("berth"))
    }

    public func limits() -> Limits {
        guard let data = try? Data(contentsOf: configFile),
            let limits = try? JSONDecoder().decode(Limits.self, from: data)
        else { return Limits() }
        return limits
    }

    public func setLimit(_ lane: Lane, _ value: Int) throws {
        try locked {
            var limits = limits()
            limits[lane] = value
            try JSONEncoder().encode(limits).write(to: configFile, options: .atomic)
        }
    }

    /// Adds a ticket and returns it with the descriptor that keeps it alive.
    public func enqueue(
        lane: Lane, label: String, directory: String, candidates: [String]
    ) throws -> (ticket: Ticket, descriptor: Int32) {
        try locked {
            let counter = root.appendingPathComponent("next-id")
            let id = (try? String(contentsOf: counter, encoding: .utf8)).flatMap { Int($0) } ?? 1
            try String(id + 1).write(to: counter, atomically: true, encoding: .utf8)

            let ticket = Ticket(
                id: id, pid: getpid(), lane: lane, label: label, directory: directory,
                candidates: candidates)
            let path = file(id).path
            let descriptor = open(path, O_RDWR | O_CREAT | O_CLOEXEC, 0o644)
            guard descriptor >= 0, flock(descriptor, LOCK_EX | LOCK_NB) == 0 else {
                throw BerthError("cannot create ticket at \(path)")
            }
            try write(ticket, to: descriptor)
            return (ticket, descriptor)
        }
    }

    /// Marks the ticket as running if the scheduler allows it.
    public func tryStart(id: Int, descriptor: Int32) throws -> Ticket? {
        try locked {
            guard
                let admitted = Scheduler.admit(id: id, tickets: liveTickets(), limits: limits())
            else { return nil }
            try write(admitted, to: descriptor)
            return admitted
        }
    }

    public func finish(id: Int, descriptor: Int32) {
        try? locked { try? FileManager.default.removeItem(at: file(id)) }
        close(descriptor)
    }

    public func tickets() throws -> [Ticket] {
        try locked { liveTickets() }
    }

    private func file(_ id: Int) -> URL {
        ticketsDirectory.appendingPathComponent("\(id).json")
    }

    // Rewrites in place: replacing the file would drop the lock with the old inode.
    private func write(_ ticket: Ticket, to descriptor: Int32) throws {
        let data = try JSONEncoder().encode(ticket)
        let written = data.withUnsafeBytes { pwrite(descriptor, $0.baseAddress, $0.count, 0) }
        guard written == data.count, ftruncate(descriptor, off_t(data.count)) == 0 else {
            throw BerthError("cannot write ticket \(ticket.id)")
        }
    }

    // Must be called while holding the global lock.
    private func liveTickets() -> [Ticket] {
        let files =
            (try? FileManager.default.contentsOfDirectory(
                at: ticketsDirectory, includingPropertiesForKeys: nil)) ?? []
        return files.compactMap { url -> Ticket? in
            let descriptor = open(url.path, O_RDONLY | O_CLOEXEC)
            guard descriptor >= 0 else { return nil }
            defer { close(descriptor) }
            if flock(descriptor, LOCK_SH | LOCK_NB) == 0 {
                // Nobody holds it, so the owner is gone.
                try? FileManager.default.removeItem(at: url)
                return nil
            }
            guard let data = try? Data(contentsOf: url) else { return nil }
            return try? JSONDecoder().decode(Ticket.self, from: data)
        }
        .sorted { $0.id < $1.id }
    }

    private func locked<T>(_ body: () throws -> T) throws -> T {
        let path = root.appendingPathComponent("queue.lock").path
        let descriptor = open(path, O_RDWR | O_CREAT | O_CLOEXEC, 0o644)
        guard descriptor >= 0 else { throw BerthError("cannot open \(path)") }
        defer { close(descriptor) }
        guard flock(descriptor, LOCK_EX) == 0 else { throw BerthError("cannot lock \(path)") }
        return try body()
    }
}
